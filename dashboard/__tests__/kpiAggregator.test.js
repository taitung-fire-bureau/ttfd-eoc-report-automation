/**
 * KPI 聚合器測試 — 聚焦治理 / 防護指標（DEVLOG-003 判決 / 004 反諂媚 / 006 回歸）。
 * 重點：舊 scorecard 缺欄位時必須優雅降級（不計入分母，不爆錯）。
 */
import fs from 'fs';
import os from 'os';
import path from 'path';
import { computeSessionKpis, loadKpiSnapshot } from '../lib/kpiAggregator';

test('configured Unicode store paths remain readable by KPI', () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'kpi-'));
    const file = path.join(root, 'café_陳𠮷.json');
    const names = ['HITL_SESSION_PATH', 'WORKFLOW_RUNTIME_STORE_PATH', 'TICKET_STORE_PATH'];
    const saved = names.map(name => process.env[name]);
    try {
        fs.writeFileSync(file, JSON.stringify([{ id: 'session-1', review: { decision: 'approved' } }]));
        for (const name of names) process.env[name] = file;
        expect(loadKpiSnapshot().session.sessionCounts.total).toBe(1);
    } finally {
        names.forEach((name, index) => { if (saved[index] === undefined) delete process.env[name]; else process.env[name] = saved[index]; });
        fs.unlinkSync(file); fs.rmdirSync(root);
    }
});

function sessionWith(scorecard, decision = 'pending') {
    return { id: 's', scorecard, review: { decision } };
}

describe('computeSessionKpis — 治理 / 防護聚合', () => {
    test('彙總 rubric 一致性分佈與漂移率', () => {
        const sessions = [
            sessionWith({ rubric_consistency: 'CONSISTENT' }),
            sessionWith({ rubric_consistency: 'CONSISTENT' }),
            sessionWith({ rubric_consistency: 'DRIFTED' }),
            sessionWith({ rubric_consistency: 'UNVERIFIED' }),
        ];
        const k = computeSessionKpis(sessions);
        expect(k.rubricConsistencyCounts).toEqual({ CONSISTENT: 2, DRIFTED: 1, UNVERIFIED: 1 });
        expect(k.withRubricConsistency).toBe(4);
        expect(k.rubricDriftRate).toBeCloseTo(0.25, 4);
        expect(k.rubricConsistentRate).toBeCloseTo(0.5, 4);
    });

    test('彙總分數軌跡狀態與回歸率', () => {
        const sessions = [
            sessionWith({ trajectory_status: 'NO_REGRESSION' }),
            sessionWith({ trajectory_status: 'REGRESSED' }),
            sessionWith({ trajectory_status: 'INSUFFICIENT' }),
            sessionWith({ trajectory_status: 'INSUFFICIENT' }),
        ];
        const k = computeSessionKpis(sessions);
        expect(k.trajectoryStatusCounts).toEqual({ NO_REGRESSION: 1, REGRESSED: 1, INSUFFICIENT: 2 });
        expect(k.withTrajectoryStatus).toBe(4);
        expect(k.scoreRegressionRate).toBeCloseTo(0.25, 4);
    });

    test('彙總判決枚舉分佈', () => {
        const sessions = [
            sessionWith({ verdict: 'PASS' }),
            sessionWith({ verdict: 'PASS' }),
            sessionWith({ verdict: 'PASS_WITH_CONDITIONS' }),
            sessionWith({ verdict: 'FAIL' }),
        ];
        const k = computeSessionKpis(sessions);
        // DEVLOG-060 起枚舉多一個 NOT_ASSESSED（AI 未評分），此處無此類 session 故為 0
        expect(k.verdictCounts).toEqual({
            PASS: 2, PASS_WITH_CONDITIONS: 1, FAIL: 1, NOT_ASSESSED: 0,
        });
        expect(k.withVerdict).toBe(4);
    });

    test('舊 scorecard 缺欄位 → 優雅降級（分母為 0、率為 null、不計入）', () => {
        const sessions = [
            sessionWith({ overall_weighted_score: 0.9 }),  // 上線前的舊 scorecard，無治理欄位
            sessionWith(null),                              // 無 scorecard
        ];
        const k = computeSessionKpis(sessions);
        expect(k.withRubricConsistency).toBe(0);
        expect(k.withTrajectoryStatus).toBe(0);
        expect(k.withVerdict).toBe(0);
        expect(k.rubricDriftRate).toBeNull();
        expect(k.scoreRegressionRate).toBeNull();
        expect(k.rubricConsistencyCounts).toEqual({ CONSISTENT: 0, DRIFTED: 0, UNVERIFIED: 0 });
    });

    test('未知 / 非法枚舉值不被計入（防髒資料）', () => {
        const sessions = [
            sessionWith({ rubric_consistency: 'BOGUS', trajectory_status: 'WAT', verdict: 'NOPE' }),
        ];
        const k = computeSessionKpis(sessions);
        expect(k.withRubricConsistency).toBe(0);
        expect(k.withTrajectoryStatus).toBe(0);
        expect(k.withVerdict).toBe(0);
    });
});

// DEVLOG-060：AI 停擺不得被 KPI 記成「品質很差」
describe('未評分卡不得拉低平均分（DEVLOG-060）', () => {
    const scored = (v) => sessionWith({
        overall_weighted_score: v, ai_quality_status: 'AI_QUALITY_SCORED',
    });
    const unscored = () => sessionWith({
        overall_weighted_score: null, ai_quality_status: 'AI_QUALITY_UNAVAILABLE',
    });

    test('平均分的分母只算真的有分數的那些', () => {
        const k = computeSessionKpis([scored(0.9), scored(0.8), unscored()]);
        // 若把未評分當 0 分計入，平均會變成 (0.9+0.8)/3 = 0.5667
        expect(k.avgWeightedScore).toBeCloseTo(0.85, 4);
    });

    test('全部未評分時平均為 null 而非 0', () => {
        const k = computeSessionKpis([unscored(), unscored()]);
        expect(k.avgWeightedScore).not.toBe(0);
    });

    test('未評分卡仍計入 scorecard 覆蓋率（它確實有卡片，只是沒有分數）', () => {
        const k = computeSessionKpis([scored(0.9), unscored()]);
        expect(k.scorecardCoverage).toBeCloseTo(1, 4);
    });
});

// DEVLOG-060：NOT_ASSESSED 必須獨立計數，否則 AI 停擺的報告會從判決統計裡整批消失
describe('判決統計要看得見 NOT_ASSESSED（DEVLOG-060）', () => {
    test('未評分卡計入 NOT_ASSESSED 而非 FAIL', () => {
        const k = computeSessionKpis([
            sessionWith({ verdict: 'PASS' }),
            sessionWith({ verdict: 'FAIL' }),
            sessionWith({ verdict: 'NOT_ASSESSED' }),
        ]);
        expect(k.verdictCounts.NOT_ASSESSED).toBe(1);
        expect(k.verdictCounts.FAIL).toBe(1);
        expect(k.withVerdict).toBe(3);
    });

    test('提供未評分比率，與品質不合格率分開看', () => {
        const k = computeSessionKpis([
            sessionWith({ verdict: 'PASS' }),
            sessionWith({ verdict: 'NOT_ASSESSED' }),
        ]);
        expect(k.notAssessedRate).toBeCloseTo(0.5, 4);
    });
});

// ── 外部程式審查 2026-09-16 H-01 ─────────────────────────────────────
// 需求 1 把 changes_requested 加進共用終態集合時，連偽陰性統計也一起吃到了：
// AI 停擺產的「未評分卡」（redo_flag=false、overall_weighted_score=null）
// 只要承辦人按退回修正，就會被算成「機器說不用重做、人卻退回」＝系統過寬。
// 但 AI 根本沒有評分過——這正是階段 4（DEVLOG-060）明訂不得發生的
// 「AI 停擺冒充品質不合格」。
describe('偽陽性／偽陰性的分母要求「機器真的評過」（外部審查 H-01）', () => {
    const notAssessedCard = {
        ai_quality_status: 'AI_QUALITY_UNAVAILABLE',
        overall_weighted_score: null,
        redo_flag: false,
        verdict: 'NOT_ASSESSED',
    };
    const scoredPassCard = {
        ai_quality_status: 'AI_QUALITY_SCORED',
        overall_weighted_score: 0.9,
        redo_flag: false,
        verdict: 'PASS',
    };

    test('AI 未評分 + 退回修正，不得算成偽陰性', () => {
        const k = computeSessionKpis([sessionWith(notAssessedCard, 'changes_requested')]);
        expect(k.falseNegativeCount).toBe(0);
        expect(k.labeledSessionCount).toBe(0);
        // 不是靜靜丟掉：另外記一筆，三態要分得出來
        expect(k.notAssessedDecidedCount).toBe(1);
        expect(k.falseNegativeRate).toBeNull();
    });

    test('AI 未評分 + 核准，也不得算成偽陽性', () => {
        const k = computeSessionKpis([
            sessionWith({ ...notAssessedCard, redo_flag: true }, 'approved'),
        ]);
        expect(k.falsePositiveCount).toBe(0);
        expect(k.notAssessedDecidedCount).toBe(1);
    });

    test('正向：真的評過分的才進分母，偽陰性照常算得出來', () => {
        const k = computeSessionKpis([
            sessionWith(scoredPassCard, 'changes_requested'),   // 機器說 OK、人退回 → 偽陰性
            sessionWith(scoredPassCard, 'approved'),            // 兩邊一致
        ]);
        expect(k.labeledSessionCount).toBe(2);
        expect(k.falseNegativeCount).toBe(1);
        expect(k.falseNegativeRate).toBeCloseTo(0.5, 4);
        expect(k.notAssessedDecidedCount).toBe(0);
    });

    test('未評分不影響終態分母與人工介入率（那兩個本來就該含它）', () => {
        const k = computeSessionKpis([
            sessionWith(notAssessedCard, 'approved'),
            sessionWith(notAssessedCard, 'changes_requested'),
        ]);
        expect(k.humanInterventionRate).toBeCloseTo(0.5, 4);
        expect(k.autoApprovalRate).toBeCloseTo(0.5, 4);
    });
});
