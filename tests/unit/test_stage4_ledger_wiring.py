"""階段 4 固定規則的帳本落地與接線測試 — DEVLOG-060。

為什麼要有這一檔：階段 3 驗收的教訓是「抽出 helper 讓它可測，只完成了一半」——
呼叫端沒測的話，把整行呼叫刪掉測試仍然全綠。本檔專門鎖**呼叫端**：

1. `report_store._extract_alarms` 認得本階段新增的四種 alarm。
2. `run_pipeline` 真的有把固定規則的結果送去落帳（不是只定義了函式）。
3. Format Gate 真的有把結構化違規寫進 state。

執行：
    python -m pytest tests/unit/test_stage4_ledger_wiring.py -q
"""

import inspect

import pytest

from backend.services.report_store import _extract_alarms


def _types(alarms):
    return {a["alarm_type"] for a in alarms}


# ═══════════════════════════════════════════════════════════════
# 1. 新增的 alarm 類型
# ═══════════════════════════════════════════════════════════════

class TestNewAlarmTypes:

    def test_cross_report_skip_is_recorded(self):
        alarms = _extract_alarms("A3", {"cross_report_skips": [
            {"check": "X1", "reason": "event_switched", "field": None,
             "detail": "上一報事件為「山陀兒」，本報為「巴威」"},
        ]})
        assert "cross_report_skip" in _types(alarms)
        rec = [a for a in alarms if a["alarm_type"] == "cross_report_skip"][0]
        assert rec["code"] == "event_switched"
        assert rec["severity"] == "P4"   # 僅記錄，不是異常

    def test_logic_check_skip_is_recorded_with_reason(self):
        alarms = _extract_alarms("A3", {"logic_check_results": [
            {"rule_id": "LC002", "status": "skip",
             "skip_reason": "需要行政區總人口基準表，系統目前未匯入"},
        ]})
        rec = [a for a in alarms if a["alarm_type"] == "logic_check_skip"][0]
        assert rec["code"] == "LC002"
        assert "人口基準表" in rec["detail"]

    def test_passing_logic_rules_are_not_recorded(self):
        """只有 skip 才落帳；pass 的規則不該灌爆帳本。"""
        alarms = _extract_alarms("A3", {"logic_check_results": [
            {"rule_id": "LC006", "status": "pass", "skip_reason": None},
        ]})
        assert "logic_check_skip" not in _types(alarms)

    def test_ai_quality_unavailable_is_separate_from_agent_b_fail(self):
        """AI 停擺與品質不合格必須是兩種 alarm，否則稽核會把它們混在一起計數。"""
        alarms = _extract_alarms("Agent B", {"scorecard": {
            "verdict": "NOT_ASSESSED",
            "ai_quality_detail": "三維度 LLM-judge 無回應",
        }})
        assert "ai_quality_unavailable" in _types(alarms)
        assert "agent_b_fail" not in _types(alarms)
        rec = [a for a in alarms if a["alarm_type"] == "ai_quality_unavailable"][0]
        assert rec["code"] == "E015"
        assert rec["severity"] == "P3"

    def test_genuine_agent_b_fail_still_recorded_as_before(self):
        alarms = _extract_alarms("Agent B", {"scorecard": {
            "verdict": "FAIL", "overall_weighted_score": 0.4,
            "passing_threshold": 0.85, "failed_reasons": ["數據準確度不足"],
        }})
        assert "agent_b_fail" in _types(alarms)
        assert "ai_quality_unavailable" not in _types(alarms)

    def test_new_error_codes_land_as_active_error(self):
        alarms = _extract_alarms("A3", {"active_errors": [
            {"code": "E013", "severity": "P2", "description": "邏輯自洽違規"},
            {"code": "E014", "severity": "P3", "description": "範本用語錯誤"},
        ]})
        codes = {a["code"] for a in alarms if a["alarm_type"] == "active_error"}
        assert {"E013", "E014"} <= codes

    def test_malformed_entries_are_ignored(self):
        alarms = _extract_alarms("A3", {
            "cross_report_skips": ["不是 dict", None],
            "logic_check_results": ["也不是 dict"],
        })
        assert alarms == []


# ═══════════════════════════════════════════════════════════════
# 2. run_pipeline 呼叫端接線（防「整行刪掉還全綠」）
# ═══════════════════════════════════════════════════════════════

class TestRunPipelineWiring:

    def _source(self):
        """產報流程的原始碼。

        ⚠ 讀的是 `_run_pipeline`（實作）而不是 `run_pipeline`——後者自階段 8 起只是
        一層「炸了也要留下量測」的薄外殼，讀它會什麼接線都看不到。兩個都串起來，
        將來若又把實作搬回外層也不會漏。
        """
        from backend.scripts import run_pipeline

        return (
            inspect.getsource(run_pipeline.run_pipeline)
            + inspect.getsource(run_pipeline._run_pipeline)
        )

    def test_check_alarms_helper_is_actually_called(self):
        assert "_record_check_alarms_if_enabled(" in self._source()

    def test_check_alarms_called_after_each_check_stage(self):
        """A3、Format Gate、Agent B 三個階段都要落帳，不能只接一個。"""
        assert self._source().count("_record_check_alarms_if_enabled(") >= 3

    def test_human_confirmation_helper_is_actually_called(self):
        assert "_human_confirmation_reasons(" in self._source()

    def test_active_errors_are_passed_to_the_ledger(self):
        """路徑乙原本只落 source_conflicts / source_degradations，
        A3 的 active_errors（含 E009／E010）一筆都沒進帳本。"""
        from backend.scripts import run_pipeline
        src = inspect.getsource(run_pipeline._record_check_alarms_if_enabled)
        assert '"active_errors"' in src
        assert '"cross_report_skips"' in src
        assert '"logic_check_results"' in src
        assert '"scorecard"' in src

    def test_overrides_channel_is_wired(self):
        assert "crossReportOverrides" in self._source()

    def test_event_name_channel_is_wired(self):
        assert "eventName" in self._source()

    def test_ledger_write_is_flag_gated_and_non_blocking(self):
        """帳本失效不得擋產報（全專案一致的約定）。"""
        from backend.scripts import run_pipeline
        src = inspect.getsource(run_pipeline._record_check_alarms_if_enabled)
        assert "EOC_RUN_LEDGER" in src
        assert "except Exception" in src


class TestA3Wiring:

    def test_a3_calls_both_new_check_families(self):
        from backend.agents import a3_anomaly_auditor as mod
        src = inspect.getsource(mod.a3_anomaly_auditor)
        assert "run_logic_checks(" in src
        assert "run_cross_report_checks(" in src

    def test_a3_returns_fixed_rule_results(self):
        from backend.agents import a3_anomaly_auditor as mod
        src = inspect.getsource(mod.a3_anomaly_auditor)
        assert '"logic_check_results"' in src
        assert '"cross_report_skips"' in src

    def test_logic_checks_run_even_without_evidence(self):
        """看板結構表與 evidence 是兩個獨立來源；evidence 空不代表沒東西可驗。"""
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        out = a3_anomaly_auditor({
            "raw_evidence": [],
            "active_errors": [],
            "casualty_rows": [{"鄉鎮市別": "臺東市", "死亡": -1}],
        })
        codes = {e["code"] for e in out["active_errors"]}
        assert "E013" in codes, "evidence 為空時仍須跑邏輯自洽檢查"
        assert out["logic_check_results"]


class TestFormatGateWiring:

    def test_gate_writes_structured_violations(self):
        from backend.agents.format_validation_gate import format_validation_gate
        from backend.isa.primitives import now_taipei
        chunk = {
            "evidence_id": "EVD-20260829-CWA-001",
            "source_type": "CWA_API",
            "observation_time": now_taipei().strftime("%Y-%m-%dT%H:%M:%S"),
            "content_summary": "雨量 5 釐米",   # 觸發非阻擋的 FMT-UNIT
        }
        out = format_validation_gate({"evidence_chunks": [chunk], "run_id": "t"})
        assert out["format_gate_passed"] is True          # 非阻擋不影響通過
        assert out["format_gate_warnings"], "非阻擋違規要進 warnings"
        assert any(v["rule_id"] == "FMT-UNIT" for v in out["format_gate_violations"])

    def test_blocking_violation_still_fails_gate(self):
        from backend.agents.format_validation_gate import format_validation_gate
        out = format_validation_gate({
            "evidence_chunks": [{"evidence_id": "", "source_type": "CWA_API",
                                 "observation_time": "", "content_summary": ""}],
            "run_id": "t",
        })
        assert out["format_gate_passed"] is False
        assert out["format_gate_verdict"] == "FAIL"
        assert all(v["blocking"] for v in out["format_gate_violations"]
                   if v["rule_id"] == "FMT-REQUIRED")

    def test_empty_chunks_records_rule_id(self):
        from backend.agents.format_validation_gate import format_validation_gate
        out = format_validation_gate({"evidence_chunks": [], "run_id": "t"})
        assert out["format_gate_passed"] is False
        assert out["format_gate_violations"][0]["rule_id"] == "FMT-EMPTY-INPUT"
