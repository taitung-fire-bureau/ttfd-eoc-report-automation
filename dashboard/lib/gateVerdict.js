// lib/gateVerdict.js — 機器 gate 判決枚舉（DEVLOG-003）
//
// 這是 backend/services/gate_verdict.py 的 JS 鏡像（mirror）。
// 兩者邏輯必須一致：Python 端供 LangGraph 節點(Agent B / Format Gate)蓋判決；
// JS 端供 dashboard API 在 resume 前判斷「核准未通過報告」是否需要 override 理由。
// 判決規則簡單且穩定，刻意各維護一份以避免 Node↔Python 跨語言呼叫。

export const PASS = 'PASS';
export const PASS_WITH_CONDITIONS = 'PASS_WITH_CONDITIONS';
export const FAIL = 'FAIL';
// DEVLOG-060：AI judge 不可用 → 判決「未評分」，與 FAIL 明確分開。
// 沒算過的分數不可以冒充「算過而且不合格」。
export const NOT_ASSESSED = 'NOT_ASSESSED';
export const AI_QUALITY_UNAVAILABLE = 'AI_QUALITY_UNAVAILABLE';

const DEFAULT_THRESHOLD = 0.85;

/**
 * 把 Agent B scorecard 轉成判決。
 * - AI judge 不可用（無 scorecard，或 ai_quality_status 為 AI_QUALITY_UNAVAILABLE）
 *   → NOT_ASSESSED（DEVLOG-060；此前一律回 FAIL）
 * - overall < 門檻 或 有單項門檻未過 → FAIL
 * - 整體達標但有規則庫命中 → PASS_WITH_CONDITIONS
 * - 其餘 → PASS
 */
export function classifyAgentB(scorecard) {
    if (!scorecard || typeof scorecard !== 'object') return NOT_ASSESSED;
    if (scorecard.ai_quality_status === AI_QUALITY_UNAVAILABLE) return NOT_ASSESSED;
    // ⚠ 必須在 Number() 之前擋掉 null/undefined：`Number(null)` 是 0（且 isFinite），
    // 會讓「沒有分數」被當成「0 分」而判 FAIL。Python 版 classify_agent_b 是
    // `if overall is None: return NOT_ASSESSED`，兩邊行為必須一致。
    if (scorecard.overall_weighted_score == null) return NOT_ASSESSED;

    const overall = Number(scorecard.overall_weighted_score);
    const threshold = Number(
        scorecard.passing_threshold ?? DEFAULT_THRESHOLD,
    );
    const dimFailures = scorecard.per_dim_failures || {};
    const ruleViolations = scorecard.rule_violations || [];

    // 沒有可用的總分＝沒評成，不是評了不及格
    if (!Number.isFinite(overall)) return NOT_ASSESSED;
    if (!Number.isFinite(threshold)) return FAIL;
    if (overall < threshold || Object.keys(dimFailures).length > 0) return FAIL;
    if (ruleViolations.length > 0) return PASS_WITH_CONDITIONS;
    return PASS;
}

/**
 * 是否屬「推翻機器判決 / 在無機器判決下放行」而需附理由。
 * 僅針對 human_review（Agent B 評分）路徑；hard_gate 不在此規則內。
 *
 * DEVLOG-060：NOT_ASSESSED（AI 停擺、根本沒評分）同樣要求理由——安全性不下降；
 * 差別在畫面說法應為「AI 評分未執行，請人工確認」而非「AI 判定不合格」。
 */
export function requiresOverrideReason(scorecard, decision, reviewType = 'human_review') {
    if (reviewType === 'hard_gate') return false;
    if (decision !== 'approved') return false;
    const verdict = classifyAgentB(scorecard);
    return verdict === FAIL || verdict === NOT_ASSESSED;
}
