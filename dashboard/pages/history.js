import RecordBadge from '../components/RecordBadge';
import RecordDisclosure from '../components/RecordDisclosure';
import RecordWorkspaceStyles from '../components/RecordWorkspaceStyles';
/**
 * 歷史紀錄頁 — 資料快照 + A6 人工審核雙 tab（master-detail 佈局）。
 *
 * audit polish A.3（2026-05-22）：套用 components/ui 共用元件 —
 *   - 決策徽章 → StatusPill（palette="session"，label 保留原文）
 *   - 摘要數字卡 → KpiGrid + KpiCard
 *   - detail 區塊框架 → Panel
 * 移除頁內重複的 decision badge CSS / getReviewDecisionClass helper。
 * master-detail 佈局與資料抓取 / tab / 選取邏輯維持不變。
 */
import { useEffect, useMemo, useState } from 'react';
import Head from 'next/head';
import Link from 'next/link';
import { KpiCard, KpiGrid, Panel, StatusPill } from '../components/ui';
import ReportDiffView from '../components/ReportDiffView';
import ReportSourcesPanel from '../components/ReportSourcesPanel';
import { extractReportSources } from '../lib/reportSources';
import { a2SourceLabel } from '../lib/a2Merge';
import { useAuth } from '../contexts/AuthContext';

const HISTORY_TABS = {
    audit: 'audit',
    review: 'review',
};

function formatDate(isoString) {
    if (!isoString) return '-';
    return new Date(isoString).toLocaleString('zh-TW');
}

function displayValue(value) {
    return value === null || value === undefined || value === '' ? '—' : value;
}

function formatStationValue(value, unit) {
    if (!Number.isFinite(value)) return '—';
    return `${Number(value.toFixed(1))} ${unit}`;
}

function renderStationList(rows, unit) {
    if (!Array.isArray(rows) || rows.length === 0) return '—';
    return rows.map((row, index) => (
        <div key={`${row?.name || 'station'}-${index}`}>
            {index + 1}. {displayValue(row?.name)}：{formatStationValue(row?.value, unit)}
        </div>
    ));
}

function getReviewDecisionLabel(decision) {
    const labels = {
        approved: '核准',
        rejected: '退回／不採用（舊決策）',
        changes_requested: '退回修正',
        modified: '人工修改',
        pending: '待人工審核',
    };
    return labels[decision] || decision || '未指定';
}

function getContentLength(report, modifiedReport) {
    if (typeof modifiedReport === 'string') return modifiedReport.length;
    if (typeof report === 'string') return report.length;
    if (report && typeof report === 'object') return String(report.body || '').length;
    return 0;
}

// 報告正規化成純文字（字串 / { body } 物件皆可），供修改前後對比使用。
function getReportText(report) {
    if (report === null || report === undefined) return '';
    if (typeof report === 'string') return report;
    if (typeof report === 'object') return String(report.body ?? '');
    return String(report);
}

function getRuntimeStatusLabel(runtime = {}) {
    return runtime.status || 'not_started';
}

function getWorkflowSource(runtime = {}) {
    if (runtime?.threadId) return 'runtime';
    return 'not_started';
}

function getLastResumeAt(session, runtime = {}) {
    if (runtime?.threadId) return runtime?.lastResumedAt || null;
    return session?.review?.reviewedAt || session?.updatedAt || null;
}

function mapSessionToReviewLog(session) {
    const review = session.review || {};
    const actor = review.reviewedBy || session.createdBy || {};
    // D5：優先讀新名 lastResumeSummary，退回舊名 workflowBridge（過渡期未遷移的 session JSON）
    const workflowBridge = session.lastResumeSummary || session.workflowBridge || {};
    const workflowRuntime = session.workflowRuntime || {};
    const lastResumeResult = workflowRuntime.lastResumeResult || {};
    const workflowSource = getWorkflowSource(workflowRuntime);
    const lastResumeAt = getLastResumeAt(session, workflowRuntime);

    return {
        id: session.id,
        timestamp: session.updatedAt || session.createdAt,
        displayName: actor.displayName || actor.username || '未提供名稱',
        username: actor.username || 'unknown',
        role: actor.role || 'unknown',
        target: session.reviewType || 'human_review',
        status: session.status || 'pending',
        decision: review.decision || workflowBridge.humanDecision || 'pending',
        notes: review.notes || '',
        originalDraft: getReportText(review.originalDraft),
        modifiedReport: getReportText(review.modifiedReport),
        // DEVLOG #3：A6「資料從哪來」—— 從 draftReport.sources 還原逐證據來源（空則 []）。
        sources: extractReportSources(session.draftReport),
        contentLength: getContentLength(session.draftReport, review.modifiedReport),
        requiresHumanReview: Boolean(session.logicCheck?.requiresHumanReview),
        runId: session.runId || '-',
        nextNode: workflowBridge.nextNode || '-',
        humanDecision: workflowBridge.humanDecision || review.decision || '-',
        humanReviewRequired: workflowBridge.humanReviewRequired ?? session.status === 'pending',
        ipAddress: review.ipAddress || '-',
        bridgeSummary: workflowBridge,
        runtimeSummary: workflowRuntime,
        runtimeStatus: getRuntimeStatusLabel(workflowRuntime),
        runtimeMode: workflowRuntime.runtimeMode || '-',
        threadId: workflowRuntime.threadId || '-',
        checkpointId: workflowRuntime.checkpointId || '-',
        resumeCount: workflowRuntime.resumeCount ?? 0,
        lastRuntimeError: workflowRuntime.lastRuntimeError || '-',
        completedAt: workflowRuntime.completedAt || null,
        lastResumeNode: lastResumeResult.nextNode || '-',
        lastResumeDecision: lastResumeResult.humanDecision || '-',
        workflowSource,
        lastResumeAt,
    };
}

export default function HistoryPage() {
    const { isAdmin } = useAuth();
    const [activeTab, setActiveTab] = useState(HISTORY_TABS.audit);
    const [auditLogs, setAuditLogs] = useState([]);
    const [reviewLogs, setReviewLogs] = useState([]);
    const [loading, setLoading] = useState(true);
    const [selectedItem, setSelectedItem] = useState(null);

    const activeLogs = useMemo(() => (
        activeTab === HISTORY_TABS.audit ? auditLogs : reviewLogs
    ), [activeTab, auditLogs, reviewLogs]);

    useEffect(() => {
        fetchHistory();
        // eslint-disable-next-line react-hooks/exhaustive-deps -- 僅 mount 載入一次；fetchHistory 不入 deps 以免重抓
    }, []);

    useEffect(() => {
        if (activeLogs.length === 0) {
            setSelectedItem(null);
            return;
        }

        const stillExists = activeLogs.some((item) => item.id === selectedItem?.id);
        if (!stillExists) {
            setSelectedItem(activeLogs[0]);
        }
    }, [activeLogs, selectedItem]);

    const fetchHistory = async () => {
        setLoading(true);
        try {
            const [auditRes, reviewRes] = await Promise.all([
                fetch('/api/audit-log'),
                fetch('/api/hitl/sessions?limit=100'),
            ]);

            const auditData = await auditRes.json();
            const reviewData = await reviewRes.json();

            const nextAuditLogs = auditData.logs || [];
            const nextReviewLogs = (reviewData.sessions || []).map(mapSessionToReviewLog);

            setAuditLogs(nextAuditLogs);
            setReviewLogs(nextReviewLogs);

            if (activeTab === HISTORY_TABS.review) {
                setSelectedItem(nextReviewLogs[0] || null);
            } else {
                setSelectedItem(nextAuditLogs[0] || null);
            }
        } catch (error) {
            console.error('Error fetching history:', error);
        } finally {
            setLoading(false);
        }
    };

    const clearAuditLogs = async () => {
        if (!confirm('確定要清除所有資料快照紀錄嗎？此操作無法復原。')) return;
        try {
            await fetch('/api/audit-log', { method: 'DELETE' });
            setAuditLogs([]);
            if (activeTab === HISTORY_TABS.audit) {
                setSelectedItem(null);
            }
        } catch (error) {
            console.error('Error clearing audit logs:', error);
        }
    };

    const switchTab = (tab) => {
        setActiveTab(tab);
        const nextLogs = tab === HISTORY_TABS.audit ? auditLogs : reviewLogs;
        setSelectedItem(nextLogs[0] || null);
    };

    const renderAuditDetail = (log) => {
        const hasCollectionQuality = log.reportSeq !== undefined || log.a3 !== undefined || log.a2 !== undefined;
        const hasExtremes = (Array.isArray(log.topRainfall) && log.topRainfall.length > 0)
            || (Array.isArray(log.topWind) && log.topWind.length > 0);
        const a3Audit = log.a3?.requiresHumanReview === true
            ? '需人工審核'
            : log.a3?.requiresHumanReview === false ? '通過' : '—';
        const a2Degraded = log.a2?.degraded === true
            ? `降級：${displayValue(log.a2?.reason)}`
            : log.a2?.degraded === false ? '正常' : '—';

        return (
            <>
                <div className="detail-header">
                    <h2><RecordBadge tone="blue" plain icon={null}>資料快照詳情</RecordBadge></h2>
                    <span className="detail-id">ID: {log.id}</span>
                </div>

                <div className="detail-panels">
                    <Panel title={<RecordBadge tone="blue" icon="🔵">快照資訊</RecordBadge>}>
                        <div className="detail-grid">
                            <div className="detail-item"><span className="label">時間</span><span className="value">{formatDate(log.timestamp)}</span></div>
                            <div className="detail-item"><span className="label">來源</span><span className="value">{log.source === 'mock' ? 'Mock 資料' : '真實資料'}</span></div>
                        </div>
                    </Panel>

                    <Panel title={<RecordBadge tone="orange" icon="🟠">摘要</RecordBadge>}>
                        <KpiGrid>
                            <KpiCard label={<RecordBadge tone="blue" plain icon={null}>雨量欄位</RecordBadge>} value={log.summary?.rainfallCount || 0} />
                            <KpiCard label={<RecordBadge tone="green" plain icon={null}>風力欄位</RecordBadge>} value={log.summary?.windCount || 0} />
                            <KpiCard label={<RecordBadge tone="red" plain icon={null}>災情筆數</RecordBadge>} value={log.summary?.disasterCount || 0} />
                        </KpiGrid>
                    </Panel>

                    {hasCollectionQuality && (
                        <Panel title={<RecordBadge tone="green" icon="🟢">採集品質</RecordBadge>}>
                            <div className="detail-grid">
                                <div className="detail-item"><span className="label">報次</span><span className="value">{displayValue(log.reportSeq)}</span></div>
                                <div className="detail-item"><span className="label">A3 稽核</span><span className="value">{a3Audit}</span></div>
                                <div className="detail-item"><span className="label">警示數</span><span className="value">{displayValue(log.a3?.warningCount)}</span></div>
                                <div className="detail-item"><span className="label">風險等級</span><span className="value">{displayValue(log.a3?.riskLevel)}</span></div>
                                <div className="detail-item"><span className="label">A2 來源</span><span className="value">{a2SourceLabel(log.a2?.source) || displayValue(log.a2?.source)}</span></div>
                                <div className="detail-item"><span className="label">A2 降級</span><span className="value">{a2Degraded}</span></div>
                            </div>
                        </Panel>
                    )}

                    {hasExtremes && (
                        <Panel title={<RecordBadge tone="yellow" icon="🟡">當下極值（前3大）</RecordBadge>}>
                            <div className="detail-grid">
                                <div className="detail-item"><span className="label">雨量</span><div className="value">{renderStationList(log.topRainfall, 'mm')}</div></div>
                                <div className="detail-item"><span className="label">風力</span><div className="value">{renderStationList(log.topWind, 'm/s')}</div></div>
                            </div>
                        </Panel>
                    )}
                </div>
            </>
        );
    };

    const renderReviewDetail = (log) => (
        <>
            <div className="detail-header">
                <h2><RecordBadge tone="purple" plain icon={null}>A6 人工審核詳情</RecordBadge></h2>
                <span className="detail-id">ID: {log.id}</span>
            </div>

            <div className="detail-panels">
                <Panel title={<RecordBadge tone="purple" icon="🟣">審核資訊</RecordBadge>}>
                    <div className="detail-grid">
                        <div className="detail-item"><span className="label">時間</span><span className="value">{formatDate(log.timestamp)}</span></div>
                        <div className="detail-item"><span className="label">審核人</span><span className="value">{log.displayName || log.username || '-'}</span></div>
                        <div className="detail-item"><span className="label">角色</span><span className="value">{log.role || '-'}</span></div>
                        <div className="detail-item"><span className="label">案件狀態</span><span className="value">{log.status}</span></div>
                        <div className="detail-item"><span className="label">人工決策</span><StatusPill status={log.decision} palette="session" label={getReviewDecisionLabel(log.decision)} /></div>
                        <div className="detail-item"><span className="label">run_id</span><span className="value mono">{log.runId}</span></div>
                        <div className="detail-item"><span className="label">下一節點</span><span className="value mono">{log.nextNode}</span></div>
                        <div className="detail-item"><span className="label">仍需人工審核</span><span className="value">{log.humanReviewRequired ? '是' : '否'}</span></div>
                        <div className="detail-item"><span className="label">內容長度</span><span className="value">{log.contentLength} 字</span></div>
                    </div>
                </Panel>

                <Panel title={<RecordBadge tone="orange" icon="🟠">審核備註</RecordBadge>}>
                    <div className="note-card">{log.notes?.trim() ? log.notes : '未填寫備註。'}</div>
                </Panel>

                {log.decision === 'modified' && (
                    <RecordDisclosure title="修改前後對比" tone="yellow" icon="🟡">
                        <ReportDiffView before={log.originalDraft} after={log.modifiedReport} />
                    </RecordDisclosure>
                )}

                <RecordDisclosure title="資料來源" tone="green" icon="🟢">
                    <ReportSourcesPanel sources={log.sources} />
                </RecordDisclosure>

                <RecordDisclosure title="最近恢復執行結果" tone="blue" icon="🔵">
                    <div className="note-card mono">{JSON.stringify(log.bridgeSummary || {}, null, 2)}</div>
                </RecordDisclosure>

                <RecordDisclosure title="流程執行明細" tone="orange" icon="🟠">
                    <div className="detail-grid">
                        <div className="detail-item"><span className="label">workflow source</span><span className="value">{log.workflowSource || 'not_started'}</span></div>
                        <div className="detail-item"><span className="label">threadId</span><span className="value mono">{log.threadId || '-'}</span></div>
                        <div className="detail-item"><span className="label">checkpointId</span><span className="value mono">{log.checkpointId || '-'}</span></div>
                        <div className="detail-item"><span className="label">runtime status</span><span className="value">{log.runtimeStatus || 'not_started'}</span></div>
                        <div className="detail-item"><span className="label">runtime mode</span><span className="value">{log.runtimeMode || '-'}</span></div>
                        <div className="detail-item"><span className="label">resume count</span><span className="value">{log.resumeCount ?? 0}</span></div>
                        <div className="detail-item"><span className="label">completed at</span><span className="value">{formatDate(log.completedAt)}</span></div>
                        <div className="detail-item"><span className="label">last resume decision</span><span className="value">{log.lastResumeDecision || '-'}</span></div>
                        <div className="detail-item"><span className="label">last resume at</span><span className="value">{formatDate(log.lastResumeAt)}</span></div>
                        <div className="detail-item"><span className="label">last runtime error</span><span className="value">{log.lastRuntimeError || '-'}</span></div>
                    </div>
                </RecordDisclosure>

                <RecordDisclosure title="原始流程資料" tone="purple" icon="🟣">
                    <div className="note-card mono">{JSON.stringify(log.runtimeSummary || {}, null, 2)}</div>
                </RecordDisclosure>
            </div>
        </>
    );

    return (
        <>
            <Head>
                <title>歷史紀錄 - EOC Dashboard</title>
            </Head>

            <div className="history-container">
                <header className="history-header">
                    <div className="header-content">
                        <Link href="/" className="back-link">回到首頁</Link>
                        <h1>歷史紀錄</h1><RecordBadge tone="green" plain icon={null}>EOC 紀錄查詢</RecordBadge>
                        <p>查看資料快照與 A6 人工審核的完整歷史。</p>
                    </div>
                </header>

                <div className="history-content">
                    <div className="history-sidebar">
                        <div className="tab-row">
                            <button className={`history-tab ${activeTab === HISTORY_TABS.audit ? 'active' : ''}`} onClick={() => switchTab(HISTORY_TABS.audit)}><RecordBadge tone="blue" plain icon={null}>資料快照</RecordBadge></button>
                            <button className={`history-tab ${activeTab === HISTORY_TABS.review ? 'active' : ''}`} onClick={() => switchTab(HISTORY_TABS.review)}><RecordBadge tone="purple" plain icon={null}>人工審核</RecordBadge></button>
                        </div>

                        <div className="sidebar-header">
                            <h2>{activeTab === HISTORY_TABS.audit ? `資料快照 (${auditLogs.length})` : `人工審核 (${reviewLogs.length})`}</h2>
                            <button onClick={fetchHistory} className="refresh-btn">重新整理</button>
                        </div>

                        {loading ? (
                            <div className="loading">載入中...</div>
                        ) : activeLogs.length === 0 ? (
                            <div className="empty-state">
                                <p>{activeTab === HISTORY_TABS.audit ? '目前沒有資料快照。' : '目前沒有人工審核紀錄。'}</p>
                            </div>
                        ) : (
                            <div className="log-list">
                                {activeTab === HISTORY_TABS.audit ? auditLogs.map((log) => (
                                    <div key={log.id} className={`log-item ${selectedItem?.id === log.id ? 'active' : ''}`} onClick={() => setSelectedItem(log)}>
                                        <div className="log-time">{formatDate(log.timestamp)}</div>
                                        <div className="log-summary">
                                            <span>雨量 {log.summary?.rainfallCount || 0}</span>
                                            <span>風力 {log.summary?.windCount || 0}</span>
                                            <span>災情 {log.summary?.disasterCount || 0}</span>
                                        </div>
                                    </div>
                                )) : reviewLogs.map((log) => (
                                    <div key={log.id} className={`log-item ${selectedItem?.id === log.id ? 'active' : ''}`} onClick={() => setSelectedItem(log)}>
                                        <div className="log-time">{formatDate(log.timestamp)}</div>
                                        <div className="log-summary">
                                            <span>{log.displayName || log.username}</span>
                                            <StatusPill status={log.decision} palette="session" label={getReviewDecisionLabel(log.decision)} />
                                        </div>
                                        <div className="log-meta mono">{log.workflowSource} / {log.runtimeStatus} / {log.nextNode}</div>
                                    </div>
                                ))}
                            </div>
                        )}

                        {activeTab === HISTORY_TABS.audit && auditLogs.length > 0 && isAdmin && (
                            <button className="clear-btn" onClick={clearAuditLogs}>清除資料快照</button>
                        )}
                    </div>

                    <div className="history-detail" key={selectedItem?.id}>
                        {!selectedItem ? (
                            <div className="no-selection">
                                <div className="no-selection-icon">⌘</div>
                                <p>請從左側選擇一筆紀錄。</p>
                            </div>
                        ) : activeTab === HISTORY_TABS.audit ? renderAuditDetail(selectedItem) : renderReviewDetail(selectedItem)}
                    </div>
                </div>
            </div>

            <style jsx>{`
                .history-container {
                    min-height: 100vh;
                    background: linear-gradient(135deg, #0f172a 0%, #111827 100%);
                    color: #e2e8f0;
                }
                .history-header {
                    padding: 2rem 2rem 1rem;
                }
                .header-content h1 {
                    margin: 0.6rem 0 0.4rem;
                }
                .back-link {
                    color: #93c5fd;
                    text-decoration: none;
                }
                .history-content {
                    display: grid;
                    grid-template-columns: 360px 1fr;
                    gap: 1rem;
                    padding: 0 2rem 2rem;
                }
                .history-sidebar,
                .history-detail {
                    background: rgba(15, 23, 42, 0.72);
                    border: 1px solid #334155;
                    border-radius: 16px;
                }
                .history-sidebar {
                    padding: 1rem;
                }
                .history-detail {
                    padding: 1.5rem;
                    max-height: calc(100vh - 180px);
                    overflow-y: auto;
                }
                .tab-row,
                .sidebar-header,
                .detail-header,
                .log-summary,
                .detail-item {
                    display: flex;
                }
                .tab-row {
                    gap: 0.5rem;
                    margin-bottom: 1rem;
                }
                .history-tab,
                .refresh-btn,
                .clear-btn {
                    border: 1px solid #334155;
                    background: rgba(255,255,255,0.03);
                    color: #e2e8f0;
                    border-radius: 999px;
                    padding: 0.55rem 0.9rem;
                    cursor: pointer;
                }
                .history-tab.active {
                    background: rgba(59,130,246,0.16);
                    border-color: #60a5fa;
                }
                .sidebar-header,
                .detail-header {
                    justify-content: space-between;
                    align-items: center;
                    gap: 1rem;
                }
                .sidebar-header h2,
                .detail-header h2 {
                    margin: 0;
                    font-size: 1rem;
                }
                .log-list {
                    display: flex;
                    flex-direction: column;
                    gap: 0.75rem;
                }
                .log-item {
                    border: 1px solid #334155;
                    background: rgba(255,255,255,0.03);
                    border-radius: 12px;
                    padding: 0.85rem;
                    cursor: pointer;
                }
                .log-item.active {
                    border-color: #60a5fa;
                    background: rgba(59,130,246,0.12);
                }
                .log-time,
                .log-meta,
                .detail-id,
                .mono {
                    font-family: Consolas, Monaco, monospace;
                }
                .log-time,
                .log-meta,
                .detail-id,
                .label {
                    color: #94a3b8;
                    font-size: 0.78rem;
                }
                .log-summary {
                    justify-content: space-between;
                    gap: 0.75rem;
                    margin-top: 0.35rem;
                    align-items: center;
                }
                .log-meta {
                    margin-top: 0.35rem;
                }
                .detail-panels {
                    display: flex;
                    flex-direction: column;
                    gap: 1rem;
                    margin-top: 1.25rem;
                }
                .detail-grid {
                    display: grid;
                    gap: 0.7rem;
                }
                .detail-item {
                    gap: 0.5rem;
                    align-items: center;
                    flex-wrap: wrap;
                }
                .label {
                    min-width: 6rem;
                }
                .value {
                    color: #f8fafc;
                }
                .note-card {
                    background: rgba(255,255,255,0.03);
                    border: 1px solid #334155;
                    border-radius: 12px;
                    padding: 1rem;
                    white-space: pre-wrap;
                    line-height: 1.6;
                }
                .loading,
                .empty-state,
                .no-selection {
                    text-align: center;
                    padding: 2rem;
                    color: #94a3b8;
                }
                .clear-btn {
                    width: 100%;
                    margin-top: 1rem;
                    border-radius: 12px;
                }
                @media (max-width: 960px) {
                    .history-content {
                        grid-template-columns: 1fr;
                    }
                }
            `}</style>
            <RecordWorkspaceStyles />
        </>
    );
}
