"""AI 品質提示狀態（第四道關卡）單元測試 — 階段 4 / DEVLOG-060。

對應本階段需求 D：AI 只負責語意品質提示、失敗時記錄 AI_QUALITY_UNAVAILABLE、
AI 失敗不得停止前三道固定規則、AI 失敗後仍可進人工審核、
**AI 評分不得冒充固定規則結果**。

執行：
    python -m pytest tests/unit/test_ai_quality.py -q
"""

import pytest

from backend.isa.primitives import ERROR_CLASS_MAP, should_trigger_hard_gate
from backend.services import ai_quality as aq
from backend.services.gate_verdict import (
    FAIL,
    NOT_ASSESSED,
    PASS,
    PASS_WITH_CONDITIONS,
    classify_agent_b,
    requires_override_reason,
)


# ═══════════════════════════════════════════════════════════════
# D-1 三態常數
# ═══════════════════════════════════════════════════════════════

class TestStatusConstants:
    def test_three_distinct_states(self):
        assert len(set(aq.ALL_AI_QUALITY_STATUSES)) == 3

    def test_status_values_are_self_describing(self):
        assert aq.AI_QUALITY_UNAVAILABLE == "AI_QUALITY_UNAVAILABLE"
        assert aq.AI_QUALITY_SCORED == "AI_QUALITY_SCORED"
        assert aq.AI_QUALITY_PARTIAL == "AI_QUALITY_PARTIAL"

    def test_classify_scored(self):
        assert aq.classify_ai_quality(scored=True) == aq.AI_QUALITY_SCORED

    def test_classify_partial_when_fallback_used(self):
        assert aq.classify_ai_quality(scored=True, fallback_used=True) == aq.AI_QUALITY_PARTIAL

    def test_classify_unavailable(self):
        assert aq.classify_ai_quality(scored=False) == aq.AI_QUALITY_UNAVAILABLE

    def test_fallback_flag_irrelevant_when_not_scored(self):
        assert aq.classify_ai_quality(scored=False, fallback_used=True) == aq.AI_QUALITY_UNAVAILABLE

    @pytest.mark.parametrize("status", aq.ALL_AI_QUALITY_STATUSES)
    def test_every_status_has_plain_language_description(self, status):
        assert aq.describe(status)
        assert "未知" not in aq.describe(status)


# ═══════════════════════════════════════════════════════════════
# D-2 is_unavailable：舊 None 與新未評分卡都算不可用
# ═══════════════════════════════════════════════════════════════

class TestIsUnavailable:
    def test_none_is_unavailable(self):
        assert aq.is_unavailable(None) is True

    def test_unavailable_card_is_unavailable(self):
        assert aq.is_unavailable({"ai_quality_status": aq.AI_QUALITY_UNAVAILABLE}) is True

    def test_scored_card_is_available(self):
        assert aq.is_unavailable({"ai_quality_status": aq.AI_QUALITY_SCORED}) is False

    def test_partial_card_is_available(self):
        assert aq.is_unavailable({"ai_quality_status": aq.AI_QUALITY_PARTIAL}) is False

    def test_legacy_card_without_status_is_available(self):
        """階段 4 之前的 scorecard 沒有這個欄位，不得被誤判為不可用。"""
        assert aq.is_unavailable({"overall_weighted_score": 0.9}) is False

    def test_non_dict_is_unavailable(self):
        assert aq.is_unavailable("不是 dict") is True


# ═══════════════════════════════════════════════════════════════
# D-3 E015：AI 失敗必須記錄，且不得阻擋
# ═══════════════════════════════════════════════════════════════

class TestUnavailableError:
    def test_code_and_severity(self):
        err = aq.build_unavailable_error("judge 無回應")
        assert err["code"] == "E015"
        assert err["severity"] == "P3"

    def test_registered_in_error_class_map(self):
        assert ERROR_CLASS_MAP["E015"] == "C"

    def test_class_is_process(self):
        assert aq.build_unavailable_error("x")["class_"] == "C"

    def test_detail_is_quoted(self):
        assert "judge 無回應" in aq.build_unavailable_error("judge 無回應")["description"]

    def test_message_says_fixed_rules_unaffected(self):
        """訊息必須講清楚「前三道固定檢查不受影響」，避免被誤解成報告不合格。"""
        desc = aq.build_unavailable_error("x")["description"]
        assert "前三道固定檢查" in desc

    def test_does_not_trigger_hard_gate(self):
        """AI 停擺不得把流程卡死——P3 標記繼續。"""
        assert should_trigger_hard_gate([aq.build_unavailable_error("x")]) is False

    def test_not_resolved_on_creation(self):
        assert aq.build_unavailable_error("x")["resolved"] is False


# ═══════════════════════════════════════════════════════════════
# D-4 AI 評分不得冒充固定規則結果（本階段的核心修正）
# ═══════════════════════════════════════════════════════════════

def _scored(overall=0.9, threshold=0.85, dim_failures=None, rule_violations=None):
    return {
        "overall_weighted_score": overall,
        "passing_threshold": threshold,
        "per_dim_failures": dim_failures or {},
        "rule_violations": rule_violations or [],
        "ai_quality_status": aq.AI_QUALITY_SCORED,
    }


class TestVerdictSeparation:
    def test_ai_unavailable_is_not_assessed_not_fail(self):
        """核心斷言：AI 掛了 ≠ 品質不合格。"""
        card = {"ai_quality_status": aq.AI_QUALITY_UNAVAILABLE,
                "overall_weighted_score": None}
        assert classify_agent_b(card) == NOT_ASSESSED
        assert classify_agent_b(card) != FAIL

    def test_none_scorecard_is_not_assessed(self):
        assert classify_agent_b(None) == NOT_ASSESSED

    def test_missing_overall_is_not_assessed(self):
        assert classify_agent_b({"passing_threshold": 0.85}) == NOT_ASSESSED

    def test_genuine_low_score_is_still_fail(self):
        """真的評過而且不及格 → 仍然 FAIL，不可被新狀態稀釋。"""
        assert classify_agent_b(_scored(overall=0.40)) == FAIL

    def test_dim_failure_is_still_fail(self):
        assert classify_agent_b(
            _scored(dim_failures={"faithfulness": {"score": 0.1, "threshold": 0.7}})) == FAIL

    def test_clean_pass_unchanged(self):
        assert classify_agent_b(_scored()) == PASS

    def test_rule_violation_still_pass_with_conditions(self):
        assert classify_agent_b(
            _scored(rule_violations=[{"term": "據說"}])) == PASS_WITH_CONDITIONS

    def test_partial_status_still_scored_normally(self):
        card = _scored()
        card["ai_quality_status"] = aq.AI_QUALITY_PARTIAL
        assert classify_agent_b(card) == PASS


class TestOverrideReason:
    def test_not_assessed_still_requires_reason(self):
        """安全性不因本次改動下降：沒有機器判決就放行，仍要留理由。"""
        card = {"ai_quality_status": aq.AI_QUALITY_UNAVAILABLE,
                "overall_weighted_score": None}
        assert requires_override_reason(card, "approved") is True

    def test_fail_still_requires_reason(self):
        assert requires_override_reason(_scored(overall=0.4), "approved") is True

    def test_pass_needs_no_reason(self):
        assert requires_override_reason(_scored(), "approved") is False

    def test_rejection_needs_no_reason(self):
        assert requires_override_reason(None, "rejected") is False

    def test_hard_gate_path_excluded(self):
        assert requires_override_reason(None, "approved", "hard_gate") is False
