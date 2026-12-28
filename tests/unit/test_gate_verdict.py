"""
test_gate_verdict — 機器 gate 判決枚舉 + override 理由判斷（DEVLOG-003）
"""

from backend.services.gate_verdict import (
    FAIL,
    PASS,
    PASS_WITH_CONDITIONS,
    classify_agent_b,
    classify_format_gate,
    requires_override_reason,
)


def _sc(overall=0.90, threshold=0.85, dim_failures=None, rule_violations=None):
    return {
        "overall_weighted_score": overall,
        "passing_threshold": threshold,
        "per_dim_failures": dim_failures or {},
        "rule_violations": rule_violations or [],
    }


class TestClassifyAgentB:
    def test_none_is_not_assessed(self):
        """scorecard 為 None＝AI 沒評成 → NOT_ASSESSED，不是 FAIL。

        DEVLOG-060 行為變更（原斷言為 FAIL）：沒算過的分數不可以冒充
        「算過而且不合格」，否則 AI 停擺會被記成品質不良，稽核與 A6 都被誤導。
        """
        from backend.services.gate_verdict import NOT_ASSESSED
        assert classify_agent_b(None) == NOT_ASSESSED

    def test_clean_pass(self):
        assert classify_agent_b(_sc()) == PASS

    def test_below_threshold_is_fail(self):
        assert classify_agent_b(_sc(overall=0.70)) == FAIL

    def test_dim_failure_is_fail_even_if_overall_ok(self):
        assert classify_agent_b(_sc(overall=0.90, dim_failures={"faithfulness": {"score": 0.5, "threshold": 0.7}})) == FAIL

    def test_rule_violation_but_passing_is_conditional(self):
        sc = _sc(overall=0.90, rule_violations=[{"term": "x", "reason": "r"}])
        assert classify_agent_b(sc) == PASS_WITH_CONDITIONS

    def test_bad_types_is_fail(self):
        assert classify_agent_b({"overall_weighted_score": "n/a"}) == FAIL


class TestClassifyFormatGate:
    def test_passed(self):
        assert classify_format_gate(True, []) == PASS

    def test_failed(self):
        assert classify_format_gate(False, ["x"]) == FAIL

    def test_none_is_fail(self):
        assert classify_format_gate(None) == FAIL


class TestRequiresOverrideReason:
    def test_approve_fail_requires_reason(self):
        assert requires_override_reason(None, "approved") is True
        assert requires_override_reason(_sc(overall=0.5), "approved") is True

    def test_approve_pass_no_reason(self):
        assert requires_override_reason(_sc(), "approved") is False

    def test_reject_never_requires(self):
        assert requires_override_reason(None, "rejected") is False

    def test_hard_gate_excluded(self):
        assert requires_override_reason(None, "approved", review_type="hard_gate") is False
