// gateVerdict 單元測試 — 須與 backend/services/gate_verdict.py 行為一致（DEVLOG-003）
import {
    FAIL,
    NOT_ASSESSED,
    PASS,
    PASS_WITH_CONDITIONS,
    classifyAgentB,
    requiresOverrideReason,
} from '../lib/gateVerdict';

const sc = ({ overall = 0.9, threshold = 0.85, dimFailures = {}, ruleViolations = [] } = {}) => ({
    overall_weighted_score: overall,
    passing_threshold: threshold,
    per_dim_failures: dimFailures,
    rule_violations: ruleViolations,
});

describe('classifyAgentB', () => {
    // DEVLOG-060 行為變更（原斷言為 FAIL）：無 scorecard＝AI 沒評成，
    // 判 NOT_ASSESSED。沒算過的分數不可以冒充「算過而且不合格」。
    test('null → NOT_ASSESSED（AI 沒評成，不是評了不及格）', () => {
        expect(classifyAgentB(null)).toBe(NOT_ASSESSED);
    });
    test('ai_quality_status 為不可用 → NOT_ASSESSED', () => {
        expect(
            classifyAgentB({ ...sc(), ai_quality_status: 'AI_QUALITY_UNAVAILABLE' }),
        ).toBe(NOT_ASSESSED);
    });
    test('乾淨通過 → PASS', () => {
        expect(classifyAgentB(sc())).toBe(PASS);
    });
    test('低於門檻 → FAIL', () => {
        expect(classifyAgentB(sc({ overall: 0.7 }))).toBe(FAIL);
    });
    test('單項門檻未過 → FAIL（即使整體達標）', () => {
        expect(classifyAgentB(sc({ dimFailures: { faithfulness: { score: 0.5, threshold: 0.7 } } }))).toBe(FAIL);
    });
    test('有規則命中但達標 → PASS_WITH_CONDITIONS', () => {
        expect(classifyAgentB(sc({ ruleViolations: [{ term: 'x' }] }))).toBe(PASS_WITH_CONDITIONS);
    });
});

describe('requiresOverrideReason', () => {
    test('核准 FAIL 報告 → 需理由', () => {
        expect(requiresOverrideReason(null, 'approved')).toBe(true);
        expect(requiresOverrideReason(sc({ overall: 0.5 }), 'approved')).toBe(true);
    });
    test('核准 PASS 報告 → 不需理由', () => {
        expect(requiresOverrideReason(sc(), 'approved')).toBe(false);
    });
    test('退回不需理由', () => {
        expect(requiresOverrideReason(null, 'rejected')).toBe(false);
    });
    test('hard_gate 不在此規則內', () => {
        expect(requiresOverrideReason(null, 'approved', 'hard_gate')).toBe(false);
    });
});

// DEVLOG-060：Number(null) 是 0 且 isFinite —— 若不先擋掉，
// 「沒有分數」會被當成「0 分」判 FAIL，與 Python 版行為分歧。
describe('分數為 null 時必須與 Python 版一致（DEVLOG-060）', () => {
    test('overall_weighted_score 為 null → NOT_ASSESSED（不是 FAIL）', () => {
        expect(classifyAgentB({ overall_weighted_score: null, passing_threshold: 0.85 }))
            .toBe(NOT_ASSESSED);
    });
    test('overall_weighted_score 缺欄位 → NOT_ASSESSED', () => {
        expect(classifyAgentB({ passing_threshold: 0.85 })).toBe(NOT_ASSESSED);
    });
    test('真的 0 分（有評過）仍然是 FAIL', () => {
        expect(classifyAgentB({ overall_weighted_score: 0, passing_threshold: 0.85 }))
            .toBe(FAIL);
    });
});
