import RecordDisclosure from '../RecordDisclosure';
/**
 * KpiTab — 穩定度 KPI 面板（audit §3.1）。
 *
 * section：
 *  0. 稽核帳本完整性（DEVLOG-005 / 008，spawn Python 驗章）
 *  1. 人工審核流程
 *  2. 系統判斷準確度
 *  3. 治理 / 防護（DEVLOG-003 判決 / 004 反諂媚 / 006 回歸）
 *  4. Workflow Runtime / 第二路徑
 *  5. 批次與耗時
 *  6. 異常 Ticket（B6 §9.3，可選）
 *
 * Props:
 *   snapshot  KPI 完整資料（loadKpiSnapshot 回傳）
 *   loading   bool
 *   onRefresh () => void
 */
import { formatRate, formatScore, formatDate } from './helpers';
import { ledgerStatusMeta } from '../../lib/auditLedger';
import QaKbCard from './QaKbCard';
import QaFeedbackCard from './QaFeedbackCard';

function AuditLedgerSection({ ledger, ledgerLoading, onVerifyLedger }) {
    const meta = ledger && !ledger.error ? ledgerStatusMeta(ledger.status) : null;
    return (
        <>
            <h3 className="kpi-section-title">稽核帳本完整性（DEVLOG-005 防竄改）</h3>
            <div className="kpi-grid">
                <div className="kpi-card">
                    <div className="kpi-label">帳本狀態</div>
                    <div className="kpi-value" style={meta ? { color: meta.color } : undefined}>
                        {ledgerLoading && !ledger ? '驗章中…' : ledger?.error ? '驗章失敗' : meta ? meta.label : '—'}
                    </div>
                    <div className="kpi-hint">{ledger?.error ? ledger.error : '逐筆走 hash chain，任何竄改/刪除/重排都對不上'}</div>
                </div>
                <div className="kpi-card">
                    <div className="kpi-label">紀錄筆數</div>
                    <div className="kpi-value">{ledger && !ledger.error ? (ledger.length ?? 0) : '—'}</div>
                </div>
                {ledger && ledger.status === 'BROKEN' && (
                    <div className="kpi-card">
                        <div className="kpi-label">首個異常 seq</div>
                        <div className="kpi-value" style={{ color: '#f87171' }}>{ledger.broken_at ?? '—'}</div>
                        <div className="kpi-hint">{ledger.reason || ''}</div>
                    </div>
                )}
                <div className="kpi-card" style={{ justifyContent: 'center' }}>
                    <button className="primary-btn" onClick={onVerifyLedger} disabled={ledgerLoading}>
                        {ledgerLoading ? '驗章中…' : '重新驗章'}
                    </button>
                    {ledger?.verifiedAt && <div className="kpi-hint">驗證時間：{formatDate(ledger.verifiedAt)}</div>}
                </div>
            </div>
        </>
    );
}

export default function KpiTab({ snapshot, loading = false, onRefresh, ledger = null, ledgerLoading = false, onVerifyLedger }) {
    return (
        <div className="panel">
            <div className="panel-header">
                <h2>穩定度 KPI</h2>
                <button className="primary-btn" onClick={onRefresh}>重新整理</button>
            </div>

            <AuditLedgerSection ledger={ledger} ledgerLoading={ledgerLoading} onVerifyLedger={onVerifyLedger} />

            <RecordDisclosure title="教育訓練 QA 知識庫" tone="green" icon="📚"><QaKbCard /></RecordDisclosure>

            <RecordDisclosure title="教育訓練 QA 回饋" tone="purple" icon="💬"><QaFeedbackCard /></RecordDisclosure>

            {loading && !snapshot ? (
                <div className="empty-state">載入中…</div>
            ) : !snapshot ? (
                <div className="empty-state">尚未取得 KPI 資料。</div>
            ) : (
                <>
                    <div className="kpi-meta">產生時間：{formatDate(snapshot.generatedAt)}</div>

                    <h3 className="kpi-section-title">人工審核流程</h3>
                    <div className="kpi-grid">
                        <div className="kpi-card"><div className="kpi-label">總審核 session</div><div className="kpi-value">{snapshot.session.sessionCounts.total}</div></div>
                        <div className="kpi-card"><div className="kpi-label">自動放行率</div><div className="kpi-value">{formatRate(snapshot.session.autoApprovalRate)}</div><div className="kpi-hint">approved / (approved + rejected + modified + changes_requested)</div></div>
                        <div className="kpi-card"><div className="kpi-label">人工介入率</div><div className="kpi-value">{formatRate(snapshot.session.humanInterventionRate)}</div><div className="kpi-hint">(modified + rejected + changes_requested) / 同上分母</div></div>
                        <div className="kpi-card"><div className="kpi-label">scorecard 覆蓋率</div><div className="kpi-value">{formatRate(snapshot.session.scorecardCoverage)}</div></div>
                        <div className="kpi-card"><div className="kpi-label">規則命中率</div><div className="kpi-value">{formatRate(snapshot.session.ruleViolationHitRate)}</div><div className="kpi-hint">scorecard.rule_violations 非空</div></div>
                        <div className="kpi-card"><div className="kpi-label">單項門檻失敗率</div><div className="kpi-value">{formatRate(snapshot.session.perDimFailureRate)}</div></div>
                        <div className="kpi-card"><div className="kpi-label">平均加權分數</div><div className="kpi-value">{formatScore(snapshot.session.avgWeightedScore)}</div><div className="kpi-hint">門檻 0.85</div></div>
                        <div className="kpi-card"><div className="kpi-label">平均重試次數</div><div className="kpi-value">{formatScore(snapshot.session.avgRetryCount)}</div></div>
                    </div>

                    <div className="kpi-counts">
                        <span>核准 {snapshot.session.sessionCounts.approved}</span>
                        <span>退回／不採用（舊決策） {snapshot.session.sessionCounts.rejected}</span>
                        <span>退回修正 {snapshot.session.sessionCounts.changes_requested ?? 0}</span>
                        <span>修改 {snapshot.session.sessionCounts.modified}</span>
                        <span>待處理 {snapshot.session.sessionCounts.pending}</span>
                    </div>

                    <h3 className="kpi-section-title">系統判斷準確度</h3>
                    <div className="kpi-grid">
                        <div className="kpi-card"><div className="kpi-label">偽陽性率</div><div className="kpi-value">{formatRate(snapshot.session.falsePositiveRate)}</div><div className="kpi-hint">系統建議退回但 reviewer 仍 approved（系統過嚴）</div></div>
                        <div className="kpi-card"><div className="kpi-label">偽陰性率</div><div className="kpi-value">{formatRate(snapshot.session.falseNegativeRate)}</div><div className="kpi-hint">系統未建議退回但 reviewer 退回 / 修改（系統過寬）</div></div>
                        <div className="kpi-card"><div className="kpi-label">已標記 session</div><div className="kpi-value">{snapshot.session.labeledSessionCount ?? 0}</div><div className="kpi-hint">scorecard + terminal decision 數（FP/FN 分母）</div></div>
                        <div className="kpi-card"><div className="kpi-label">偽陽 / 偽陰絕對數</div><div className="kpi-value">{snapshot.session.falsePositiveCount ?? 0} / {snapshot.session.falseNegativeCount ?? 0}</div></div>
                    </div>

                    <h3 className="kpi-section-title">治理 / 防護（反諂媚・回歸・判決）</h3>
                    <div className="kpi-grid">
                        <div className="kpi-card"><div className="kpi-label">rubric 漂移率</div><div className="kpi-value">{formatRate(snapshot.session.rubricDriftRate)}</div><div className="kpi-hint">DEVLOG-004：評分標準在週期內被改動（DRIFTED）</div></div>
                        <div className="kpi-card"><div className="kpi-label">分數回歸率</div><div className="kpi-value">{formatRate(snapshot.session.scoreRegressionRate)}</div><div className="kpi-hint">DEVLOG-006：重寫反而比先前最佳更差（REGRESSED）</div></div>
                        <div className="kpi-card"><div className="kpi-label">已蓋 rubric 一致性</div><div className="kpi-value">{snapshot.session.withRubricConsistency ?? 0}</div><div className="kpi-hint">漂移率分母（缺欄位的舊 scorecard 不計）</div></div>
                        <div className="kpi-card"><div className="kpi-label">已蓋分數軌跡</div><div className="kpi-value">{snapshot.session.withTrajectoryStatus ?? 0}</div><div className="kpi-hint">回歸率分母</div></div>
                    </div>
                    <div className="kpi-counts">
                        <span>標準一致 {snapshot.session.rubricConsistencyCounts?.CONSISTENT ?? 0}</span>
                        <span>標準漂移 {snapshot.session.rubricConsistencyCounts?.DRIFTED ?? 0}</span>
                        <span>未驗證 {snapshot.session.rubricConsistencyCounts?.UNVERIFIED ?? 0}</span>
                        <span>無回歸 {snapshot.session.trajectoryStatusCounts?.NO_REGRESSION ?? 0}</span>
                        <span>回歸 {snapshot.session.trajectoryStatusCounts?.REGRESSED ?? 0}</span>
                        <span>樣本不足 {snapshot.session.trajectoryStatusCounts?.INSUFFICIENT ?? 0}</span>
                    </div>
                    <div className="kpi-counts">
                        <span>判決 PASS {snapshot.session.verdictCounts?.PASS ?? 0}</span>
                        <span>附條件通過 {snapshot.session.verdictCounts?.PASS_WITH_CONDITIONS ?? 0}</span>
                        <span>FAIL {snapshot.session.verdictCounts?.FAIL ?? 0}</span>
                        <span>已蓋判決 {snapshot.session.withVerdict ?? 0}</span>
                    </div>

                    <h3 className="kpi-section-title">Workflow Runtime / 第二路徑</h3>
                    <div className="kpi-grid">
                        <div className="kpi-card"><div className="kpi-label">執行緒總數</div><div className="kpi-value">{snapshot.runtime.runtimeCounts.total}</div></div>
                        <div className="kpi-card"><div className="kpi-label">完成 / 錯誤</div><div className="kpi-value">{snapshot.runtime.runtimeCounts.completed} / {snapshot.runtime.runtimeCounts.error}</div></div>
                        <div className="kpi-card"><div className="kpi-label">degradation 覆蓋率</div><div className="kpi-value">{formatRate(snapshot.runtime.degradationCoverage)}</div><div className="kpi-hint">stateSnapshot 有 degradation_report 的比例</div></div>
                        <div className="kpi-card"><div className="kpi-label">降級啟動率</div><div className="kpi-value">{formatRate(snapshot.runtime.degradationActivationRate)}</div><div className="kpi-hint">fallback_used / 有 report 的執行緒</div></div>
                        <div className="kpi-card"><div className="kpi-label">第二路徑成功率</div><div className="kpi-value">{formatRate(snapshot.runtime.secondPathSuccessRate)}</div><div className="kpi-hint">降級後仍 completed</div></div>
                        <div className="kpi-card"><div className="kpi-label">Hard Gate 攔截率</div><div className="kpi-value">{formatRate(snapshot.runtime.hardGateInterceptionRate)}</div><div className="kpi-hint">P1/P2 未排除 / 全部執行緒</div></div>
                    </div>

                    <h3 className="kpi-section-title">批次與耗時</h3>
                    <div className="kpi-grid">
                        <div className="kpi-card"><div className="kpi-label">每 3hr 批次成功率</div><div className="kpi-value">{formatRate(snapshot.runtime.batchSuccessRate3hr)}</div><div className="kpi-hint">依 startedAt 切 3hr buckets 後 macro 平均</div></div>
                        <div className="kpi-card"><div className="kpi-label">3hr buckets 數</div><div className="kpi-value">{snapshot.runtime.bucketCount3hr ?? 0}</div></div>
                        <div className="kpi-card"><div className="kpi-label">單次流程平均耗時</div><div className="kpi-value">{snapshot.runtime.avgWorkflowDurationSec !== null && snapshot.runtime.avgWorkflowDurationSec !== undefined ? `${snapshot.runtime.avgWorkflowDurationSec} 秒` : '—'}</div><div className="kpi-hint">startedAt → completedAt 平均</div></div>
                        <div className="kpi-card"><div className="kpi-label">耗時樣本數</div><div className="kpi-value">{snapshot.runtime.durationSampleCount ?? 0}</div></div>
                    </div>

                    {snapshot.tickets && (
                        <>
                            <h3 className="kpi-section-title">異常 Ticket（B6 §9.3）</h3>
                            <div className="kpi-grid">
                                <div className="kpi-card"><div className="kpi-label">Ticket 總數</div><div className="kpi-value">{snapshot.tickets.total}</div></div>
                                <div className="kpi-card"><div className="kpi-label">處理中 ticket 數</div><div className="kpi-value">{snapshot.tickets.openCount}</div><div className="kpi-hint">open + in_progress</div></div>
                                <div className="kpi-card"><div className="kpi-label">已結案</div><div className="kpi-value">{snapshot.tickets.closedCount}</div></div>
                                <div className="kpi-card"><div className="kpi-label">逾期 ticket 數</div><div className="kpi-value">{snapshot.tickets.overdueCount}</div><div className="kpi-hint">未結案且 created_at + SLA &lt; now</div></div>
                                <div className="kpi-card"><div className="kpi-label">處理中比率</div><div className="kpi-value">{formatRate(snapshot.tickets.ticketOpenRate)}</div><div className="kpi-hint">(open + in_progress) / total</div></div>
                                <div className="kpi-card"><div className="kpi-label">逾期率</div><div className="kpi-value">{formatRate(snapshot.tickets.ticketOverdueRate)}</div></div>
                                <div className="kpi-card"><div className="kpi-label">MTTR（平均修復時數）</div><div className="kpi-value">{snapshot.tickets.ticketMTTRHours !== null && snapshot.tickets.ticketMTTRHours !== undefined ? `${snapshot.tickets.ticketMTTRHours} 小時` : '—'}</div><div className="kpi-hint">closed ticket mean(closed_at - created_at)</div></div>
                                <div className="kpi-card"><div className="kpi-label">MTTR 樣本數</div><div className="kpi-value">{snapshot.tickets.mttrSampleCount ?? 0}</div></div>
                            </div>
                            <div className="kpi-row" style={{ display: 'flex', gap: 12, fontSize: '0.9em', flexWrap: 'wrap', marginTop: 8 }}>
                                <span>分類：A {snapshot.tickets.byClass?.A ?? 0} / B {snapshot.tickets.byClass?.B ?? 0} / C {snapshot.tickets.byClass?.C ?? 0} / D {snapshot.tickets.byClass?.D ?? 0}</span>
                                <span>嚴重度：P1 {snapshot.tickets.bySeverity?.P1 ?? 0} / P2 {snapshot.tickets.bySeverity?.P2 ?? 0} / P3 {snapshot.tickets.bySeverity?.P3 ?? 0} / P4 {snapshot.tickets.bySeverity?.P4 ?? 0}</span>
                            </div>
                        </>
                    )}

                    {snapshot.notes && snapshot.notes.length > 0 && (
                        <div className="kpi-notes">
                            <h4>備註</h4>
                            <ul>
                                {snapshot.notes.map((note, idx) => (
                                    <li key={idx}>{note}</li>
                                ))}
                            </ul>
                        </div>
                    )}
                </>
            )}
        </div>
    );
}
