/**
 * Admin tab 共用 helpers（audit §3.1 從 admin.js 抽出）。
 */
import { extractReportSources } from '../../lib/reportSources';

export function formatRate(value) {
    if (value === null || value === undefined) return '—';
    return `${(value * 100).toFixed(1)}%`;
}

export function formatScore(value) {
    if (value === null || value === undefined) return '—';
    return Number(value).toFixed(3);
}

export function formatDate(iso) {
    if (!iso) return '-';
    return new Date(iso).toLocaleString('zh-TW');
}

export function getDecisionLabel(decision) {
    const labels = {
        approved: '核准',
        rejected: '退回／不採用（舊決策）',
        changes_requested: '退回修正',
        modified: '人工修改',
        pending: '待人工審核',
    };
    return labels[decision] || decision || '未指定';
}

export function getDecisionClassName(decision) {
    return decision || 'pending';
}

export function getReportTextLength(report, modifiedReport) {
    if (typeof modifiedReport === 'string') return modifiedReport.length;
    if (typeof report === 'string') return report.length;
    if (report && typeof report === 'object') return String(report.body || '').length;
    return 0;
}

// 報告正規化成純文字（字串 / { body } 物件皆可），供 diff 對比使用。
export function getReportText(report) {
    if (report === null || report === undefined) return '';
    if (typeof report === 'string') return report;
    if (typeof report === 'object') return String(report.body ?? '');
    return String(report);
}

export function getRuntimeStatusLabel(runtime = {}) {
    return runtime.status || 'not_started';
}

export function getLastResumeResult(runtime = {}) {
    return runtime.lastResumeResult || {};
}

export function getWorkflowSource(runtime = {}) {
    if (runtime?.threadId) return 'runtime';
    return 'not_started';
}

export function getLastResumeAt(session, runtime = {}) {
    if (runtime?.threadId) return runtime?.lastResumedAt || null;
    return session?.review?.reviewedAt || session?.updatedAt || null;
}

export function mapSessionToReviewLog(session) {
    const review = session.review || {};
    const actor = review.reviewedBy || session.createdBy || {};
    const bridge = session.lastResumeSummary || session.workflowBridge || {};
    const runtime = session.workflowRuntime || {};
    const lastResumeResult = getLastResumeResult(runtime);
    const workflowSource = getWorkflowSource(runtime);
    const lastResumeAt = getLastResumeAt(session, runtime);

    // DEVLOG-009: 帶出 scorecard 的分數軌跡與治理欄位（供 ReviewsTab 逐 session 呈現）。
    const scorecard = (session.scorecard && typeof session.scorecard === 'object') ? session.scorecard : {};

    return {
        id: session.id,
        // DEVLOG-009: 分數軌跡 + 治理摘要（缺欄位以安全預設降級）
        scoreTrajectory: Array.isArray(scorecard.score_trajectory) ? scorecard.score_trajectory : [],
        trajectoryStatus: scorecard.trajectory_status || null,
        trajectorySummary: scorecard.trajectory_summary || null,
        passingThreshold: typeof scorecard.passing_threshold === 'number' ? scorecard.passing_threshold : null,
        overallScore: typeof scorecard.overall_weighted_score === 'number' ? scorecard.overall_weighted_score : null,
        verdict: scorecard.verdict || null,
        rubricConsistency: scorecard.rubric_consistency || null,
        timestamp: session.updatedAt || session.createdAt,
        displayName: actor.displayName || actor.username || '未提供名稱',
        username: actor.username || 'unknown',
        role: actor.role || 'unknown',
        target: session.reviewType || 'human_review',
        ipAddress: '-',
        status: session.status || 'pending',
        runId: session.runId || '-',
        // 修改前後對比用：改前原稿 + 改後版本（純文字）。
        originalDraft: getReportText(review.originalDraft),
        modifiedReport: getReportText(review.modifiedReport),
        // DEVLOG #3：A6「資料從哪來」—— 從 draftReport.sources 還原逐證據來源（空則 []）。
        sources: extractReportSources(session.draftReport),
        bridge,
        runtime,
        details: {
            result: {
                decision: review.decision || bridge.humanDecision || 'pending',
                notes: review.notes || '',
                contentLength: getReportTextLength(session.draftReport, review.modifiedReport),
                requiresHumanReview: Boolean(session.logicCheck?.requiresHumanReview),
                nextNode: bridge.nextNode || '-',
                humanReviewRequired: bridge.humanReviewRequired ?? session.status === 'pending',
                runtimeStatus: getRuntimeStatusLabel(runtime),
                runtimeMode: runtime.runtimeMode || '-',
                threadId: runtime.threadId || '-',
                checkpointId: runtime.checkpointId || '-',
                resumeCount: runtime.resumeCount ?? 0,
                lastRuntimeError: runtime.lastRuntimeError || '-',
                completedAt: runtime.completedAt || null,
                lastResumeNode: lastResumeResult.nextNode || '-',
                lastResumeDecision: lastResumeResult.humanDecision || '-',
                workflowSource,
                lastResumeAt,
            },
        },
    };
}

export function getRoleBadgeStyle(role) {
    const colors = {
        admin: '#ef4444',
        editor: '#3b82f6',
        reviewer: '#10b981',
    };
    return { background: colors[role] || '#64748b' };
}

export function getActionBadgeStyle(action) {
    const colors = {
        LOGIN: '#10b981',
        LOGOUT: '#64748b',
        FETCH: '#3b82f6',
        EDIT: '#f59e0b',
        REVIEW: '#8b5cf6',
        PUBLISH: '#ef4444',
        CREATE_USER: '#06b6d4',
        UPDATE_USER: '#f97316',
    };
    return { background: colors[action] || '#64748b' };
}
