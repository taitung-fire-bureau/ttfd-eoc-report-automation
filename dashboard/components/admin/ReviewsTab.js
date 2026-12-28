import RecordDisclosure from '../RecordDisclosure';
/**
 * ReviewsTab — A6 人工審核列表 + 詳情面板（audit §3.1）。
 *
 * Props:
 *   logs       Array — review logs（已 mapSessionToReviewLog）
 *   stats      { total, approved, rejected, modified, changes_requested, pending }
 *   loading    bool
 *   onRefresh  () => void
 */
import { useState, useEffect } from 'react';
import { formatDate, getDecisionLabel, getDecisionClassName } from './helpers';
import ReportDiffView from '../ReportDiffView';
import ReportSourcesPanel from '../ReportSourcesPanel';
import ScoreTrajectoryView from '../ScoreTrajectoryView';

export default function ReviewsTab({ logs = [], stats, loading = false, onRefresh }) {
    const [selectedReview, setSelectedReview] = useState(null);

    // 首次載入或 logs 變更時，自動選第一筆
    useEffect(() => {
        if (logs.length > 0 && (!selectedReview || !logs.find((l) => l.id === selectedReview.id))) {
            setSelectedReview(logs[0]);
        }
    }, [logs, selectedReview]);

    return (
        <div className="review-layout">
            <div className="review-panel">
                <div className="panel-header">
                    <h2>A6 人工審核 {logs.length}</h2>
                    <button className="secondary-btn" onClick={onRefresh}>重新整理</button>
                </div>

                <div className="stat-grid">
                    <div className="stat-card"><span className="stat-label">總數</span><span className="stat-value">{stats?.total ?? 0}</span></div>
                    <div className="stat-card"><span className="stat-label">核准</span><span className="stat-value approved-text">{stats?.approved ?? 0}</span></div>
                    <div className="stat-card"><span className="stat-label">退回／不採用（舊決策）</span><span className="stat-value rejected-text">{stats?.rejected ?? 0}</span></div>
                    <div className="stat-card"><span className="stat-label">退回修正</span><span className="stat-value modified-text">{stats?.changes_requested ?? 0}</span></div>
                    <div className="stat-card"><span className="stat-label">人工修改</span><span className="stat-value modified-text">{stats?.modified ?? 0}</span></div>
                </div>

                {loading ? (
                    <div className="loading">載入中...</div>
                ) : logs.length === 0 ? (
                    <div className="empty-state">目前沒有 A6 人工審核紀錄。</div>
                ) : (
                    <div className="review-list">
                        {logs.map((log) => {
                            const result = log.details?.result || {};
                            return (
                                <button
                                    key={log.id}
                                    className={`review-item ${selectedReview?.id === log.id ? 'active' : ''}`}
                                    onClick={() => setSelectedReview(log)}
                                >
                                    <div className="review-item-top">
                                        <span>{log.displayName || log.username || '未提供名稱'}</span>
                                        <span className={`decision-badge ${getDecisionClassName(result.decision)}`}>{getDecisionLabel(result.decision)}</span>
                                    </div>
                                    <div className="review-item-time">{formatDate(log.timestamp)}</div>
                                    <div className="review-item-target mono">{result.workflowSource || 'not_started'} / {result.runtimeStatus || 'not_started'} / {result.nextNode || '-'}</div>
                                </button>
                            );
                        })}
                    </div>
                )}
            </div>

            <ReviewDetailPanel key={selectedReview?.id} review={selectedReview} />
        </div>
    );
}

function ReviewDetailPanel({ review }) {
    if (!review) {
        return (
            <div className="review-detail">
                <div className="empty-state large">請從左側選擇一筆審核紀錄。</div>
            </div>
        );
    }

    const r = review.details?.result || {};

    return (
        <div className="review-detail">
            <div className="detail-header">
                <h2>審核詳情</h2>
                <span className="detail-id">ID: {review.id}</span>
            </div>

            <div className="detail-card review-facts">
                <div className="detail-row"><span className="detail-label">審核人</span><span>{review.displayName || review.username || '-'}</span></div>
                <div className="detail-row"><span className="detail-label">角色</span><span>{review.role || '-'}</span></div>
                <div className="detail-row"><span className="detail-label">審核時間</span><span>{formatDate(review.timestamp)}</span></div>
                <div className="detail-row"><span className="detail-label">產報編號</span><span className="mono">{review.runId}</span></div>
                <div className="detail-row"><span className="detail-label">決策</span><span className={`decision-badge ${getDecisionClassName(r.decision || 'pending')}`}>{getDecisionLabel(r.decision)}</span></div>
                <div className="detail-row"><span className="detail-label">審核狀態</span><span>{review.status}</span></div>
                <div className="detail-row"><span className="detail-label">下一節點</span><span className="mono">{r.nextNode || '-'}</span></div>
                <div className="detail-row"><span className="detail-label">仍需人工審核</span><span>{r.humanReviewRequired ? '是' : '否'}</span></div>
                <div className="detail-row"><span className="detail-label">內容長度</span><span>{r.contentLength || 0} 字</span></div>
                <div className="detail-row"><span className="detail-label">IP</span><span className="mono">{review.ipAddress || '-'}</span></div>
            </div>

            <div className="detail-card">
                <h3>審核備註</h3>
                <div className="note-box">{r.notes?.trim() ? r.notes : '未填寫備註。'}</div>
            </div>

            {r.decision === 'modified' && (
                <RecordDisclosure title="修改前後對比" tone="blue" icon="⇄">
                    <ReportDiffView before={review.originalDraft} after={review.modifiedReport} />
                </RecordDisclosure>
            )}

            <RecordDisclosure title="資料來源" tone="green" icon="🌐">
                <ReportSourcesPanel sources={review.sources} />
            </RecordDisclosure>

            <RecordDisclosure title="品質評分與歷次分數" tone="purple" icon="📊">
                {(typeof review.overallScore === 'number' || review.verdict || review.rubricConsistency) && (
                    <div className="detail-row" style={{ borderBottom: 'none', paddingBottom: 0 }}>
                        <span className="detail-label">評分摘要</span>
                        <span style={{ fontSize: '0.82rem' }}>
                            加權 {typeof review.overallScore === 'number' ? review.overallScore.toFixed(3) : '—'}
                            {review.verdict ? ` · 判決 ${review.verdict}` : ''}
                            {review.rubricConsistency ? ` · rubric ${review.rubricConsistency}` : ''}
                        </span>
                    </div>
                )}
                <ScoreTrajectoryView
                    trajectory={review.scoreTrajectory}
                    status={review.trajectoryStatus}
                    summary={review.trajectorySummary}
                    passingThreshold={review.passingThreshold ?? 0.85}
                />
            </RecordDisclosure>

            <RecordDisclosure title="流程執行明細" tone="cyan" icon="⚙"><div className="review-facts">
                <div className="detail-row"><span className="detail-label">workflow source</span><span>{r.workflowSource || 'not_started'}</span></div>
                <div className="detail-row"><span className="detail-label">threadId</span><span className="mono">{r.threadId || '-'}</span></div>
                <div className="detail-row"><span className="detail-label">checkpointId</span><span className="mono">{r.checkpointId || '-'}</span></div>
                <div className="detail-row"><span className="detail-label">runtime status</span><span>{r.runtimeStatus || 'not_started'}</span></div>
                <div className="detail-row"><span className="detail-label">runtime mode</span><span>{r.runtimeMode || '-'}</span></div>
                <div className="detail-row"><span className="detail-label">resume count</span><span>{r.resumeCount ?? 0}</span></div>
                <div className="detail-row"><span className="detail-label">completed at</span><span>{formatDate(r.completedAt)}</span></div>
                <div className="detail-row"><span className="detail-label">last resume nextNode</span><span className="mono">{r.lastResumeNode || '-'}</span></div>
                <div className="detail-row"><span className="detail-label">last resume decision</span><span>{r.lastResumeDecision || '-'}</span></div>
                <div className="detail-row"><span className="detail-label">last resume at</span><span>{formatDate(r.lastResumeAt)}</span></div>
                <div className="detail-row"><span className="detail-label">last runtime error</span><span>{r.lastRuntimeError || '-'}</span></div>
            </div></RecordDisclosure>

            <RecordDisclosure title="最近恢復執行結果" tone="blue" icon="↻">
                <pre className="note-box mono">{JSON.stringify(review.bridge || {}, null, 2)}</pre>
            </RecordDisclosure>

            <RecordDisclosure title="原始流程資料" tone="purple" icon="▤">
                <pre className="note-box mono">{JSON.stringify(review.runtime || {}, null, 2)}</pre>
            </RecordDisclosure>
        </div>
    );
}
