import fs from 'fs';
import path from 'path';

import { NOT_ASSESSED, classifyAgentB } from './gateVerdict';
import { resolveConfiguredPath } from './safePath';

const TERMINAL_DECISIONS = new Set(['approved', 'rejected', 'modified', 'changes_requested']);

function readJsonSafe(filePath, fallback) {
    try {
        if (!fs.existsSync(filePath)) return fallback;
        return JSON.parse(fs.readFileSync(filePath, 'utf-8'));
    } catch {
        return fallback;
    }
}

// 三個 store 路徑都可由環境變數覆寫（測試隔離用），值須通過 safePath 的字元白名單。
// 每次呼叫都重讀 env（測試會逐案切換路徑）。
function getSessionsPath() {
    return resolveConfiguredPath('HITL_SESSION_PATH', path.join(process.cwd(), 'data', 'hitl-sessions.json'));
}

function getRuntimeRunsPath() {
    return resolveConfiguredPath('WORKFLOW_RUNTIME_STORE_PATH', path.join(process.cwd(), '..', 'data', 'workflow-runs.json'));
}

function getTicketsPath() {
    return resolveConfiguredPath('TICKET_STORE_PATH', path.join(process.cwd(), 'data', 'tickets.json'));
}

// B6 §9.6 — 與 backend/services/ticket_store.py SLA_HOURS 同步
const TICKET_SLA_HOURS = { P1: 2, P2: 8, P3: 48, P4: 168 };

function ticketIsOverdue(ticket, now) {
    if (!ticket || ticket.status === 'closed' || !ticket.created_at) return false;
    const hours = TICKET_SLA_HOURS[ticket.severity];
    if (hours === undefined) return false;
    const created = new Date(ticket.created_at).getTime();
    if (Number.isNaN(created)) return false;
    return now.getTime() > created + hours * 3600_000;
}

function ratio(numerator, denominator) {
    if (!denominator) return null;
    return Number((numerator / denominator).toFixed(4));
}

export function computeSessionKpis(sessions) {
    const counts = { total: 0, approved: 0, rejected: 0, modified: 0, changes_requested: 0, pending: 0 };
    let withScorecard = 0;
    // DEVLOG-060：平均分的分母必須是「真的有分數的那些」。
    // 階段 4 起 AI 掛掉時 scorecard 仍存在（未評分卡，分數為 null），
    // 若沿用 withScorecard 當分母，等於把未評分當成 0 分拉低平均——
    // 那正是「AI 停擺被記成品質不良」的 KPI 版本。
    let withNumericScore = 0;
    let ruleViolationHits = 0;
    let perDimFailures = 0;
    let weightedScoreSum = 0;
    let retryCountSum = 0;

    // D6：偽陽性 / 偽陰性反推。
    // - 偽陽性（system 過嚴）：scorecard.redo_flag=true 但 reviewer 仍 approved
    // - 偽陰性（system 過寬）：scorecard.redo_flag=false 但 reviewer 退回 / 修改
    let suspectedFalsePositive = 0;
    let suspectedFalseNegative = 0;
    let scoredAndDecided = 0;
    // 「AI 根本沒評分」不是一種判決，不能拿它反推系統過嚴／過寬。
    // 單獨計數而不是靜靜丟掉——這個專案的原則是三態分開、不以 0 呈現。
    let notAssessedAndDecided = 0;

    // 治理 / 防護指標（DEVLOG-003 判決枚舉 / 004 反諂媚 rubric 漂移 / 006 分數回歸）。
    // 都從 scorecard 蓋上的欄位反推；舊 scorecard 缺欄位 → 不計入對應分母（優雅降級）。
    const rubricConsistencyCounts = { CONSISTENT: 0, DRIFTED: 0, UNVERIFIED: 0 };
    const trajectoryStatusCounts = { NO_REGRESSION: 0, REGRESSED: 0, INSUFFICIENT: 0 };
    // DEVLOG-060：NOT_ASSESSED 必須獨立計數。少了它，AI 停擺的那些報告會從
    // 判決統計裡整批消失（withVerdict 分母也不含它），管理者看不出「有幾報是 AI 沒評成」。
    const verdictCounts = { PASS: 0, PASS_WITH_CONDITIONS: 0, FAIL: 0, NOT_ASSESSED: 0 };
    let withRubricConsistency = 0;
    let withTrajectoryStatus = 0;
    let withVerdict = 0;

    for (const session of sessions || []) {
        counts.total += 1;
        const decision = session?.review?.decision || 'pending';
        counts[decision] = (counts[decision] || 0) + 1;

        const sc = session?.scorecard;
        if (sc && typeof sc === 'object') {
            withScorecard += 1;
            const violations = Array.isArray(sc.rule_violations) ? sc.rule_violations : [];
            if (violations.length > 0) ruleViolationHits += 1;
            const dimFails = sc.per_dim_failures && Object.keys(sc.per_dim_failures).length > 0;
            if (dimFails) perDimFailures += 1;
            if (typeof sc.overall_weighted_score === 'number') {
                weightedScoreSum += sc.overall_weighted_score;
                withNumericScore += 1;
            }

            // D6 反推（需同時有 scorecard + terminal decision）
            if (TERMINAL_DECISIONS.has(decision)) {
                // ⚠ 偽陽性／偽陰性是在反推「機器判斷 vs 人工判斷誰錯了」，
                // 前提是**機器真的判過**。AI 停擺時 Agent B 產的是「未評分卡」
                // （redo_flag=false、overall_weighted_score=null），照舊算式會被
                // 當成「機器說不用重做、人卻退回」→ 計成偽陰性、UI 說「系統過寬」。
                // 但 AI 根本沒評分——這正是階段 4（DEVLOG-060）明訂不得發生的
                // 「AI 停擺冒充品質不合格」。判定沿用 gateVerdict 的同一支函式，
                // 不在這裡另寫一套 NOT_ASSESSED 的認定。
                if (classifyAgentB(sc) === NOT_ASSESSED) {
                    notAssessedAndDecided += 1;
                } else {
                    scoredAndDecided += 1;
                    const redoFlag = sc.redo_flag === true;
                    if (decision === 'approved' && redoFlag) {
                        suspectedFalsePositive += 1;
                    } else if ((decision === 'rejected' || decision === 'modified' || decision === 'changes_requested') && !redoFlag) {
                        suspectedFalseNegative += 1;
                    }
                }
            }

            // 治理 / 防護（只計有蓋對應欄位且為已知枚舉值的 scorecard）
            if (rubricConsistencyCounts[sc.rubric_consistency] !== undefined) {
                rubricConsistencyCounts[sc.rubric_consistency] += 1;
                withRubricConsistency += 1;
            }
            if (trajectoryStatusCounts[sc.trajectory_status] !== undefined) {
                trajectoryStatusCounts[sc.trajectory_status] += 1;
                withTrajectoryStatus += 1;
            }
            if (verdictCounts[sc.verdict] !== undefined) {
                verdictCounts[sc.verdict] += 1;
                withVerdict += 1;
            }
        }

        const retryCount = session?.metadata?.retryCount;
        if (typeof retryCount === 'number') retryCountSum += retryCount;
    }

    const terminalTotal =
        counts.approved + counts.rejected + counts.modified + counts.changes_requested;

    return {
        sessionCounts: counts,
        autoApprovalRate: ratio(counts.approved, terminalTotal),
        humanInterventionRate: ratio(counts.modified + counts.rejected + counts.changes_requested, terminalTotal),
        ruleViolationHitRate: ratio(ruleViolationHits, withScorecard),
        perDimFailureRate: ratio(perDimFailures, withScorecard),
        avgWeightedScore: withNumericScore
            ? Number((weightedScoreSum / withNumericScore).toFixed(4))
            : null,
        avgRetryCount: counts.total
            ? Number((retryCountSum / counts.total).toFixed(2))
            : null,
        scorecardCoverage: ratio(withScorecard, counts.total),
        // D6 新增：分母為「有 scorecard + 已做出 terminal decision」的 session
        falsePositiveRate: ratio(suspectedFalsePositive, scoredAndDecided),
        falseNegativeRate: ratio(suspectedFalseNegative, scoredAndDecided),
        falsePositiveCount: suspectedFalsePositive,
        falseNegativeCount: suspectedFalseNegative,
        labeledSessionCount: scoredAndDecided,
        // AI 未評分而已做出終態決策的 session 數。不併進 labeledSessionCount，
        // 兩者相加才是「有 scorecard 且已決策」的總數。
        notAssessedDecidedCount: notAssessedAndDecided,
        // 治理 / 防護（DEVLOG-003 / 004 / 006）
        rubricConsistencyCounts,
        rubricDriftRate: ratio(rubricConsistencyCounts.DRIFTED, withRubricConsistency),
        rubricConsistentRate: ratio(rubricConsistencyCounts.CONSISTENT, withRubricConsistency),
        withRubricConsistency,
        trajectoryStatusCounts,
        scoreRegressionRate: ratio(trajectoryStatusCounts.REGRESSED, withTrajectoryStatus),
        withTrajectoryStatus,
        verdictCounts,
        withVerdict,
        // DEVLOG-060：AI 品質提示未執行的比率（與「品質不合格率」分開看）
        notAssessedRate: ratio(verdictCounts.NOT_ASSESSED, withVerdict),
    };
}

// D6：把 startedAt 切成 3hr buckets（00-03 / 03-06 / ... / 21-24）。
// 對應 E3 應變等級一級開設 3hr 一報的批次節奏。
function bucketKey3hr(isoStartedAt) {
    const dt = new Date(isoStartedAt);
    if (Number.isNaN(dt.getTime())) return null;
    const date = dt.toISOString().slice(0, 10);
    const bucketHour = Math.floor(dt.getUTCHours() / 3) * 3;
    return `${date}T${String(bucketHour).padStart(2, '0')}-${String(bucketHour + 3).padStart(2, '0')}`;
}

export function computeRuntimeKpis(runtimeRuns) {
    let total = 0;
    let withDegradationReport = 0;
    let fallbackUsed = 0;
    let fallbackCompleted = 0;
    let hardGateActive = 0;
    let completed = 0;
    let error = 0;

    // D6 缺項 #3 + #4：批次成功率 + 平均流程耗時
    const durationsMs = [];
    const buckets = new Map(); // bucketKey → { total, completed }

    for (const run of runtimeRuns || []) {
        total += 1;
        if (run.status === 'completed') completed += 1;
        if (run.status === 'error') error += 1;

        const snapshot = run.stateSnapshot || {};
        const report = snapshot.degradation_report;
        if (report) {
            withDegradationReport += 1;
            if (report.fallback_used) {
                fallbackUsed += 1;
                if (run.status === 'completed') fallbackCompleted += 1;
            }
        }

        const activeErrors = snapshot.active_errors || [];
        const hardGateHit = activeErrors.some(
            (e) => (e.severity === 'P1' || e.severity === 'P2') && !e.resolved,
        );
        if (hardGateHit) hardGateActive += 1;

        // D6 #4：流程耗時（毫秒）
        const startedAt = run.startedAt;
        const completedAt = run.completedAt;
        if (startedAt && completedAt) {
            const ms = new Date(completedAt).getTime() - new Date(startedAt).getTime();
            if (Number.isFinite(ms) && ms >= 0) durationsMs.push(ms);
        }

        // D6 #3：依 startedAt 3hr 分桶
        if (startedAt) {
            const key = bucketKey3hr(startedAt);
            if (key) {
                if (!buckets.has(key)) buckets.set(key, { total: 0, completed: 0 });
                const b = buckets.get(key);
                b.total += 1;
                if (run.status === 'completed') b.completed += 1;
            }
        }
    }

    // 各 bucket 成功率取平均（macro avg）— 確保少量但完整的 bucket 不被大 bucket 稀釋
    let batchSuccessRate3hr = null;
    const bucketRates = [];
    if (buckets.size > 0) {
        let sum = 0;
        let count = 0;
        for (const b of buckets.values()) {
            if (b.total > 0) {
                const rate = b.completed / b.total;
                sum += rate;
                count += 1;
                bucketRates.push(rate);
            }
        }
        if (count > 0) batchSuccessRate3hr = Number((sum / count).toFixed(4));
    }

    const avgWorkflowDurationMs = durationsMs.length
        ? Math.round(durationsMs.reduce((a, b) => a + b, 0) / durationsMs.length)
        : null;

    return {
        runtimeCounts: {
            total,
            completed,
            error,
            withDegradationReport,
        },
        degradationActivationRate: ratio(fallbackUsed, withDegradationReport),
        secondPathSuccessRate: ratio(fallbackCompleted, fallbackUsed),
        hardGateInterceptionRate: ratio(hardGateActive, total),
        degradationCoverage: ratio(withDegradationReport, total),
        // D6 新增
        batchSuccessRate3hr,
        bucketCount3hr: buckets.size,
        avgWorkflowDurationMs,
        avgWorkflowDurationSec: avgWorkflowDurationMs !== null
            ? Number((avgWorkflowDurationMs / 1000).toFixed(2))
            : null,
        durationSampleCount: durationsMs.length,
    };
}

// B6 §9.3 — ticket KPI（mttr / by class / by status / overdue / open rate）
export function computeTicketKpis(tickets) {
    const all = Array.isArray(tickets) ? tickets : [];
    const total = all.length;

    const byStatus = {};
    const byClass = {};
    const bySource = {};
    const bySeverity = {};
    let openCount = 0;        // open + in_progress
    let closedCount = 0;
    let overdueCount = 0;
    const now = new Date();
    const mttrSamplesMs = [];

    for (const t of all) {
        byStatus[t.status] = (byStatus[t.status] || 0) + 1;
        byClass[t.class_] = (byClass[t.class_] || 0) + 1;
        bySource[t.source] = (bySource[t.source] || 0) + 1;
        bySeverity[t.severity] = (bySeverity[t.severity] || 0) + 1;

        if (t.status === 'open' || t.status === 'in_progress') openCount += 1;
        if (t.status === 'closed') {
            closedCount += 1;
            // MTTR：只計 closed 且帶 created_at + closed_at 之 ticket
            if (t.created_at && t.closed_at) {
                const created = new Date(t.created_at).getTime();
                const closed = new Date(t.closed_at).getTime();
                if (!Number.isNaN(created) && !Number.isNaN(closed) && closed >= created) {
                    mttrSamplesMs.push(closed - created);
                }
            }
        }
        if (ticketIsOverdue(t, now)) overdueCount += 1;
    }

    const mttrMs = mttrSamplesMs.length
        ? Math.round(mttrSamplesMs.reduce((a, b) => a + b, 0) / mttrSamplesMs.length)
        : null;

    return {
        total,
        openCount,
        closedCount,
        overdueCount,
        ticketOpenRate: ratio(openCount, total),
        ticketOverdueRate: ratio(overdueCount, total),
        ticketMTTRMs: mttrMs,
        ticketMTTRHours: mttrMs !== null ? Number((mttrMs / 3600_000).toFixed(2)) : null,
        mttrSampleCount: mttrSamplesMs.length,
        byStatus,
        byClass,
        bySource,
        bySeverity,
    };
}

export function loadKpiSnapshot() {
    const sessions = readJsonSafe(getSessionsPath(), []);
    const runtimeRuns = readJsonSafe(getRuntimeRunsPath(), []);
    const tickets = readJsonSafe(getTicketsPath(), []);

    return {
        generatedAt: new Date().toISOString(),
        session: computeSessionKpis(sessions),
        runtime: computeRuntimeKpis(runtimeRuns),
        tickets: computeTicketKpis(tickets),
        notes: [
            'autoApprovalRate / humanInterventionRate 分母為 approved+rejected+modified+changes_requested（不含 pending）',
            'ruleViolationHitRate / perDimFailureRate 分母為有 scorecard 的 session 數',
            'degradationActivationRate / secondPathSuccessRate 需 full pipeline 寫入 stateSnapshot.degradation_report；A6-only runtime 不會產生此欄位',
            'falsePositiveRate / falseNegativeRate（D6）分母為有**有效機器評估**且已做終態決策的 session（AI 未評分者不計入，另記於 notAssessedDecidedCount）；偽陽性 = system redo_flag=true 但 reviewer approved（系統過嚴），偽陰性 = redo_flag=false 但 reviewer 退回 / 修改（系統過寬）',
            'batchSuccessRate3hr（D6）依 startedAt 切 3hr buckets 後取 macro 平均；bucketCount3hr=0 時為 null',
            'avgWorkflowDurationMs / Sec（D6）統計有 startedAt + completedAt 的 run；durationSampleCount 顯示樣本數',
            'tickets.ticketMTTRMs（B6 §9.3）只計 closed ticket（mean）；mttrSampleCount 顯示樣本數',
            'tickets.ticketOverdueRate（B6 §9.6）分母為 total（含 closed，其永不 overdue）',
            'rubricDriftRate（DEVLOG-004 反諂媚）= scorecard.rubric_consistency=DRIFTED 的比例（評分標準在週期內被改動）；分母為有 rubric_consistency 欄位的 scorecard',
            'scoreRegressionRate（DEVLOG-006 回歸偵測）= trajectory_status=REGRESSED 的比例（重寫反而比先前最佳輪次更差）；分母為有 trajectory_status 欄位的 scorecard',
            'verdictCounts（DEVLOG-003 判決枚舉）依 scorecard.verdict 統計 PASS / PASS_WITH_CONDITIONS / FAIL；舊 scorecard 缺這些欄位時不計入對應分母（優雅降級）',
        ],
    };
}
