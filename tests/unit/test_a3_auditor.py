"""
A3 Anomaly Auditor TDD Tests
對應 BDD feature：features/a3_anomaly_auditor.feature
"""

import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

TZ_TAIPEI = timezone(timedelta(hours=8))


# ── 測試輔助：合格 Evidence 模板 ────────────────────────────────

def make_evidence(
    evidence_id="EVD-20260317-CWA-001",
    source_type="CWA_API",
    sha256_hash="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    observation_time="2026-03-17T10:00:00+08:00",
    collection_time="2026-03-17T10:05:00+08:00",
    source_path="http://api.cwa.gov.tw/test",
    content_summary="測試摘要",
    content=None,
):
    return {
        "evidence_id": evidence_id,
        "source_type": source_type,
        "source_path": source_path,
        "observation_time": observation_time,
        "collection_time": collection_time,
        "sha256_hash": sha256_hash,
        "content_summary": content_summary,
        "content": content or {},
    }


def make_state(raw_evidence=None, previous_d_state=None, event_name="測試颱風"):
    # W3＋外部審查 H-02：認不出事件就不做跨報比對，所以合成 state 一定要有事件名
    # （正式 run_pipeline 由 payload.eventName／看板 meta 帶入）。
    return {
        "event_name": event_name,
        "raw_evidence": raw_evidence if raw_evidence is not None else [],
        "active_errors": [],
        "hard_gate_triggered": False,
        "previous_d_state": previous_d_state,
    }


def make_previous_d_state(rainfall=None, timestamp="2026-03-17T09:00:00+08:00"):
    """建立 previous_d_state 測試資料"""
    return {
        "rainfall": rainfall or {},
        "wind_speed": {},
        "power_outage": 0,
        "evacuation": 0,
        "traffic_blocks": [],
        "timestamp": timestamp,
    }


# ════════════════════════════════════════════════════════════════
# TestValidateEvidenceId — E002 evidence_id 格式驗證
# ════════════════════════════════════════════════════════════════

class TestValidateEvidenceId:

    def test_valid_cwa_evidence_id(self):
        from backend.agents.a3_anomaly_auditor import _validate_evidence_id
        assert _validate_evidence_id("EVD-20260317-CWA-001") is True

    def test_valid_fire_evidence_id(self):
        from backend.agents.a3_anomaly_auditor import _validate_evidence_id
        assert _validate_evidence_id("EVD-20260317-FIRE-042") is True

    def test_valid_diff_evidence_id(self):
        from backend.agents.a3_anomaly_auditor import _validate_evidence_id
        assert _validate_evidence_id("EVD-20260317-DIFF-001") is True

    def test_invalid_id_no_prefix(self):
        from backend.agents.a3_anomaly_auditor import _validate_evidence_id
        assert _validate_evidence_id("INVALID-ID") is False

    def test_invalid_id_wrong_date_format(self):
        from backend.agents.a3_anomaly_auditor import _validate_evidence_id
        assert _validate_evidence_id("EVD-2026317-CWA-001") is False

    def test_invalid_id_missing_index(self):
        from backend.agents.a3_anomaly_auditor import _validate_evidence_id
        assert _validate_evidence_id("EVD-20260317-CWA") is False

    def test_invalid_id_empty_string(self):
        from backend.agents.a3_anomaly_auditor import _validate_evidence_id
        assert _validate_evidence_id("") is False


# ════════════════════════════════════════════════════════════════
# TestValidateSha256 — E002 sha256 格式驗證
# ════════════════════════════════════════════════════════════════

class TestValidateSha256:

    def test_valid_sha256(self):
        from backend.agents.a3_anomaly_auditor import _validate_sha256
        valid = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        assert _validate_sha256(valid) is True

    def test_too_short(self):
        from backend.agents.a3_anomaly_auditor import _validate_sha256
        assert _validate_sha256("abc123") is False

    def test_too_long(self):
        from backend.agents.a3_anomaly_auditor import _validate_sha256
        assert _validate_sha256("a" * 65) is False

    def test_non_hex_character(self):
        from backend.agents.a3_anomaly_auditor import _validate_sha256
        # 64 chars but contains 'z' (non-hex)
        bad = "z" + "a" * 63
        assert _validate_sha256(bad) is False

    def test_empty_string(self):
        from backend.agents.a3_anomaly_auditor import _validate_sha256
        assert _validate_sha256("") is False

    def test_uppercase_hex_accepted(self):
        from backend.agents.a3_anomaly_auditor import _validate_sha256
        upper = "A" * 64
        assert _validate_sha256(upper) is True


# ════════════════════════════════════════════════════════════════
# TestCheckTimeOrder — E003 時間排序驗證
# ════════════════════════════════════════════════════════════════

class TestCheckTimeOrder:

    def test_valid_order_col_after_obs(self):
        from backend.agents.a3_anomaly_auditor import _check_time_order_anomaly
        ev = make_evidence(
            observation_time="2026-03-17T10:00:00+08:00",
            collection_time="2026-03-17T10:05:00+08:00",
        )
        assert _check_time_order_anomaly(ev) is None

    def test_equal_times_ok(self):
        from backend.agents.a3_anomaly_auditor import _check_time_order_anomaly
        ev = make_evidence(
            observation_time="2026-03-17T10:00:00+08:00",
            collection_time="2026-03-17T10:00:00+08:00",
        )
        assert _check_time_order_anomaly(ev) is None

    def test_obs_after_col_triggers_e003(self):
        from backend.agents.a3_anomaly_auditor import _check_time_order_anomaly
        ev = make_evidence(
            observation_time="2026-03-17T10:10:00+08:00",
            collection_time="2026-03-17T10:05:00+08:00",
        )
        assert _check_time_order_anomaly(ev) is not None

    def test_invalid_time_string_treated_as_anomaly(self):
        from backend.agents.a3_anomaly_auditor import _check_time_order_anomaly
        ev = make_evidence(
            observation_time="not-a-date",
            collection_time="2026-03-17T10:05:00+08:00",
        )
        # 無法解析的時間字串也視為異常，但訊息要講「解析失敗」，不可冒充成排序問題
        detail = _check_time_order_anomaly(ev)
        assert detail is not None
        assert "無法解析" in detail

    def test_naive_observation_time_is_not_a_false_anomaly(self):
        """看板給的觀測時間不帶時區，不得因此被判成排序異常（2026-09-16 實跑）。

        這是正式資料實跑撞到的假警報：obs 10:34:30 明明早於 col 10:50:02，
        卻因為 naive 與 aware 不能相比丟 TypeError，被 `except` 一律判為異常。
        既有的測試兩邊都帶時區，所以一路沒抓到。
        """
        from backend.agents.a3_anomaly_auditor import _check_time_order_anomaly
        ev = make_evidence(
            observation_time="2026-09-16T10:34:30",
            collection_time="2026-09-16T10:50:02.461847+08:00",
        )
        assert _check_time_order_anomaly(ev) is None

    def test_naive_observation_time_still_caught_when_really_later(self):
        """補時區之後仍要真的比——不帶時區但確實較晚的，照樣要判異常。"""
        from backend.agents.a3_anomaly_auditor import _check_time_order_anomaly
        ev = make_evidence(
            observation_time="2026-09-16T11:30:00",
            collection_time="2026-09-16T10:50:02.461847+08:00",
        )
        detail = _check_time_order_anomaly(ev)
        assert detail is not None
        assert "時間排序異常" in detail


# ════════════════════════════════════════════════════════════════
# TestCheckRainfallLimit — E005 物理極限驗證
# ════════════════════════════════════════════════════════════════

class TestCheckRainfallLimit:

    def test_below_limit_no_e005(self):
        from backend.agents.a3_anomaly_auditor import _check_rainfall_limit
        ev = make_evidence(content={"rainfall_10min": 100.0})
        assert _check_rainfall_limit(ev) is False

    def test_exactly_at_limit_no_e005(self):
        from backend.agents.a3_anomaly_auditor import _check_rainfall_limit
        ev = make_evidence(content={"rainfall_10min": 300.0})
        assert _check_rainfall_limit(ev) is False

    def test_above_limit_triggers_e005(self):
        from backend.agents.a3_anomaly_auditor import _check_rainfall_limit
        ev = make_evidence(content={"rainfall_10min": 350.0})
        assert _check_rainfall_limit(ev) is True

    def test_no_rainfall_field_no_e005(self):
        from backend.agents.a3_anomaly_auditor import _check_rainfall_limit
        ev = make_evidence(content={"wind_speed": 20.0})
        assert _check_rainfall_limit(ev) is False

    def test_none_content_no_e005(self):
        from backend.agents.a3_anomaly_auditor import _check_rainfall_limit
        ev = make_evidence(content=None)
        assert _check_rainfall_limit(ev) is False


# ════════════════════════════════════════════════════════════════
# TestAuditSingleEvidence — 單筆 Evidence 審核邏輯
# ════════════════════════════════════════════════════════════════

class TestAuditSingleEvidence:

    def test_valid_evidence_returns_no_errors(self):
        from backend.agents.a3_anomaly_auditor import _audit_single_evidence
        ev = make_evidence()
        errors = _audit_single_evidence(ev)
        assert errors == []

    def test_invalid_evidence_id_returns_e002(self):
        from backend.agents.a3_anomaly_auditor import _audit_single_evidence
        ev = make_evidence(evidence_id="BAD-FORMAT")
        errors = _audit_single_evidence(ev)
        codes = [e["code"] for e in errors]
        assert "E002" in codes

    def test_invalid_sha256_returns_e002(self):
        from backend.agents.a3_anomaly_auditor import _audit_single_evidence
        ev = make_evidence(sha256_hash="tooshort")
        errors = _audit_single_evidence(ev)
        codes = [e["code"] for e in errors]
        assert "E002" in codes

    def test_time_order_anomaly_returns_e003(self):
        from backend.agents.a3_anomaly_auditor import _audit_single_evidence
        ev = make_evidence(
            observation_time="2026-03-17T10:10:00+08:00",
            collection_time="2026-03-17T10:05:00+08:00",
        )
        errors = _audit_single_evidence(ev)
        codes = [e["code"] for e in errors]
        assert "E003" in codes

    def test_rainfall_over_limit_returns_e005(self):
        from backend.agents.a3_anomaly_auditor import _audit_single_evidence
        ev = make_evidence(content={"rainfall_10min": 400.0})
        errors = _audit_single_evidence(ev)
        codes = [e["code"] for e in errors]
        assert "E005" in codes

    def test_multiple_errors_on_same_evidence(self):
        from backend.agents.a3_anomaly_auditor import _audit_single_evidence
        ev = make_evidence(
            evidence_id="BAD",
            observation_time="2026-03-17T10:10:00+08:00",
            collection_time="2026-03-17T10:05:00+08:00",
        )
        errors = _audit_single_evidence(ev)
        codes = [e["code"] for e in errors]
        assert "E002" in codes
        assert "E003" in codes


# ════════════════════════════════════════════════════════════════
# TestAgentIntegration — LangGraph Node 整合測試
# ════════════════════════════════════════════════════════════════

class TestAgentIntegration:

    def test_happy_path_three_valid_evidences(self):
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        evidences = [
            make_evidence(evidence_id=f"EVD-20260317-CWA-{i:03d}") for i in range(1, 4)
        ]
        state = make_state(raw_evidence=evidences)
        result = a3_anomaly_auditor(state)
        assert result["active_errors"] == []
        assert result["hard_gate_triggered"] is False

    def test_empty_raw_evidence_triggers_e001(self):
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        state = make_state(raw_evidence=[])
        result = a3_anomaly_auditor(state)
        codes = [e["code"] for e in result["active_errors"]]
        assert "E001" in codes
        assert result["hard_gate_triggered"] is True

    def test_one_bad_among_good_still_triggers_hard_gate(self):
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        evidences = [
            make_evidence(evidence_id="EVD-20260317-CWA-001"),
            make_evidence(evidence_id="EVD-20260317-CWA-002"),
            make_evidence(
                evidence_id="EVD-20260317-FIRE-001",
                observation_time="2026-03-17T10:10:00+08:00",
                collection_time="2026-03-17T10:05:00+08:00",
            ),
        ]
        state = make_state(raw_evidence=evidences)
        result = a3_anomaly_auditor(state)
        codes = [e["code"] for e in result["active_errors"]]
        assert "E003" in codes
        assert result["hard_gate_triggered"] is True

    def test_p3_error_does_not_trigger_hard_gate(self):
        """E004 (P3) 在 state 中存在時，A3 根據它正確設定 hard_gate=False。
        A3 只回傳自己新增的錯誤（E004 由 Annotated reducer 保留在 state，不在 A3 回傳值中）。
        """
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        e004 = {
            "code": "E004",
            "severity": "P3",
            "triggered_at": "2026-03-17T10:00:00+08:00",
            "description": "逾時",
            "resolved": False,
        }
        evidences = [make_evidence()]
        state = make_state(raw_evidence=evidences)
        state["active_errors"] = [e004]
        result = a3_anomaly_auditor(state)
        # P3 不觸發 hard_gate（A3 讀入既有 E004 + 本次無新錯誤）
        assert result["hard_gate_triggered"] is False
        # A3 本次無新審核錯誤（E004 來自上游，不在 A3 回傳值中）
        assert result["active_errors"] == []

    def test_upstream_p1_error_triggers_hard_gate(self):
        """A3 讀入 state 的既有 E001（P1），即使本次 raw_evidence 合法，仍應觸發 hard_gate。
        A3 只回傳自己新增的錯誤；E001 由 Annotated reducer 保留在 state，不在 A3 回傳值中。
        """
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        upstream_e001 = {
            "code": "E001",
            "severity": "P1",
            "triggered_at": "2026-03-17T09:00:00+08:00",
            "description": "A1 連線失敗",
            "resolved": False,
        }
        evidences = [make_evidence()]
        state = make_state(raw_evidence=evidences)
        state["active_errors"] = [upstream_e001]
        result = a3_anomaly_auditor(state)
        # A3 讀入既有 E001（P1）+ 本次無新審核錯誤 → hard_gate=True
        assert result["hard_gate_triggered"] is True
        # A3 本次無新審核錯誤（E001 來自上游，不在 A3 回傳值中）
        assert result["active_errors"] == []

    def test_e005_rainfall_triggers_hard_gate(self):
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        evidences = [make_evidence(content={"rainfall_10min": 500.0})]
        state = make_state(raw_evidence=evidences)
        result = a3_anomaly_auditor(state)
        codes = [e["code"] for e in result["active_errors"]]
        assert "E005" in codes
        assert result["hard_gate_triggered"] is True

    def test_e002_invalid_id_triggers_hard_gate(self):
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        evidences = [make_evidence(evidence_id="INVALID-FORMAT")]
        state = make_state(raw_evidence=evidences)
        result = a3_anomaly_auditor(state)
        codes = [e["code"] for e in result["active_errors"]]
        assert "E002" in codes
        assert result["hard_gate_triggered"] is True

    def test_result_keys_are_correct(self):
        """回傳的 dict 必須包含正確的 key"""
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        state = make_state(raw_evidence=[make_evidence()])
        result = a3_anomaly_auditor(state)
        assert "active_errors" in result
        assert "hard_gate_triggered" in result

    def test_error_structure_has_required_fields(self):
        """每個 ActiveError 必須有必要欄位"""
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        state = make_state(raw_evidence=[])
        result = a3_anomaly_auditor(state)
        for error in result["active_errors"]:
            assert "code" in error
            assert "severity" in error
            assert "triggered_at" in error
            assert "description" in error
            assert "resolved" in error


# ════════════════════════════════════════════════════════════════
# TestSlidingWindowSlope — Sliding Window 歷史斜率監控
# ════════════════════════════════════════════════════════════════

class TestSlidingWindowSlope:

    def test_no_previous_d_state_returns_no_errors(self):
        """previous_d_state 為 None 時跳過，不觸發任何 E005"""
        from backend.agents.a3_anomaly_auditor import _check_sliding_window_slope
        ev = make_evidence(content={"township": "卑南鄉", "rainfall_10min": 80.0},
                           observation_time="2026-03-17T10:00:00+08:00")
        errors = _check_sliding_window_slope([ev], previous_d_state=None)
        assert errors == []

    def test_slope_above_threshold_triggers_e005(self):
        """雨量上升速率 > 50mm/hr → 觸發 E005"""
        from backend.agents.a3_anomaly_auditor import _check_sliding_window_slope
        prev = make_previous_d_state(
            rainfall={"卑南鄉": 10.0},
            timestamp="2026-03-17T09:00:00+08:00",
        )
        # 1 小時後雨量增加 80mm → 斜率 80mm/hr > 50mm/hr
        ev = make_evidence(
            content={"township": "卑南鄉", "rainfall_10min": 90.0},
            observation_time="2026-03-17T10:00:00+08:00",
        )
        errors = _check_sliding_window_slope([ev], prev)
        codes = [e["code"] for e in errors]
        assert "E005" in codes
        assert errors[0]["severity"] == "P1"

    def test_slope_below_threshold_no_e005(self):
        """雨量上升速率 < 50mm/hr → 不觸發 E005"""
        from backend.agents.a3_anomaly_auditor import _check_sliding_window_slope
        prev = make_previous_d_state(
            rainfall={"卑南鄉": 10.0},
            timestamp="2026-03-17T09:00:00+08:00",
        )
        # 1 小時後增加 20mm → 斜率 20mm/hr < 50mm/hr
        ev = make_evidence(
            content={"township": "卑南鄉", "rainfall_10min": 30.0},
            observation_time="2026-03-17T10:00:00+08:00",
        )
        errors = _check_sliding_window_slope([ev], prev)
        assert errors == []

    def test_rainfall_decreasing_no_e005(self):
        """雨量下降 → 不觸發 E005"""
        from backend.agents.a3_anomaly_auditor import _check_sliding_window_slope
        prev = make_previous_d_state(
            rainfall={"卑南鄉": 100.0},
            timestamp="2026-03-17T09:00:00+08:00",
        )
        ev = make_evidence(
            content={"township": "卑南鄉", "rainfall_10min": 50.0},
            observation_time="2026-03-17T10:00:00+08:00",
        )
        errors = _check_sliding_window_slope([ev], prev)
        assert errors == []

    def test_township_not_in_previous_state_skips(self):
        """township 不在 previous_d_state 中 → 跳過，不報錯"""
        from backend.agents.a3_anomaly_auditor import _check_sliding_window_slope
        prev = make_previous_d_state(
            rainfall={"成功鎮": 10.0},
            timestamp="2026-03-17T09:00:00+08:00",
        )
        ev = make_evidence(
            content={"township": "卑南鄉", "rainfall_10min": 200.0},
            observation_time="2026-03-17T10:00:00+08:00",
        )
        errors = _check_sliding_window_slope([ev], prev)
        assert errors == []

    def test_no_township_in_content_skips(self):
        """content 沒有 township 欄位 → 跳過"""
        from backend.agents.a3_anomaly_auditor import _check_sliding_window_slope
        prev = make_previous_d_state(
            rainfall={"卑南鄉": 10.0},
            timestamp="2026-03-17T09:00:00+08:00",
        )
        ev = make_evidence(
            content={"rainfall_10min": 200.0},  # 無 township
            observation_time="2026-03-17T10:00:00+08:00",
        )
        errors = _check_sliding_window_slope([ev], prev)
        assert errors == []

    def test_zero_time_delta_skips(self):
        """obs_time 等於 previous_d_state.timestamp → 避免除以零，跳過"""
        from backend.agents.a3_anomaly_auditor import _check_sliding_window_slope
        prev = make_previous_d_state(
            rainfall={"卑南鄉": 10.0},
            timestamp="2026-03-17T10:00:00+08:00",
        )
        ev = make_evidence(
            content={"township": "卑南鄉", "rainfall_10min": 999.0},
            observation_time="2026-03-17T10:00:00+08:00",
        )
        errors = _check_sliding_window_slope([ev], prev)
        assert errors == []

    def test_multiple_townships_independent_check(self):
        """多個 township，只有超標的那個觸發 E005"""
        from backend.agents.a3_anomaly_auditor import _check_sliding_window_slope
        prev = make_previous_d_state(
            rainfall={"卑南鄉": 10.0, "成功鎮": 10.0},
            timestamp="2026-03-17T09:00:00+08:00",
        )
        ev_ok = make_evidence(
            evidence_id="EVD-20260317-CWA-001",
            content={"township": "成功鎮", "rainfall_10min": 30.0},
            observation_time="2026-03-17T10:00:00+08:00",
        )
        ev_bad = make_evidence(
            evidence_id="EVD-20260317-CWA-002",
            content={"township": "卑南鄉", "rainfall_10min": 90.0},
            observation_time="2026-03-17T10:00:00+08:00",
        )
        errors = _check_sliding_window_slope([ev_ok, ev_bad], prev)
        assert len(errors) == 1
        assert "卑南鄉" in errors[0]["description"]

    def test_integration_sliding_window_triggers_hard_gate(self):
        """整合測試：Sliding Window E005 應透過 a3_anomaly_auditor 觸發 hard_gate"""
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        prev = make_previous_d_state(
            rainfall={"卑南鄉": 10.0},
            timestamp="2026-03-17T09:00:00+08:00",
        )
        ev = make_evidence(
            content={"township": "卑南鄉", "rainfall_10min": 90.0},
            observation_time="2026-03-17T10:00:00+08:00",
        )
        state = make_state(raw_evidence=[ev], previous_d_state=prev)
        result = a3_anomaly_auditor(state)
        codes = [e["code"] for e in result["active_errors"]]
        assert "E005" in codes
        assert result["hard_gate_triggered"] is True


# ════════════════════════════════════════════════════════════════
# TestRulesLibraryIntegration — E006 規則庫違規
# ════════════════════════════════════════════════════════════════

class TestRulesLibraryIntegration:

    def test_forbidden_term_produces_e006_p2(self):
        from backend.agents.a3_anomaly_auditor import _check_rules_violations
        ev = make_evidence(content_summary="據說台東市出現災情")
        errors = _check_rules_violations(ev)
        codes = [(e["code"], e["severity"]) for e in errors]
        assert ("E006", "P2") in codes
        assert any("據說" in e["description"] for e in errors)

    def test_stt_typo_produces_e006_p3(self):
        from backend.agents.a3_anomaly_auditor import _check_rules_violations
        ev = make_evidence(content_summary="三陀兒颱風帶來兔子流")
        errors = _check_rules_violations(ev)
        # 應同時偵測到颱風名與災情類型的 STT 錯字
        p3_descriptions = [e["description"] for e in errors if e["severity"] == "P3"]
        assert any("山陀兒" in d for d in p3_descriptions)
        assert any("土石流" in d for d in p3_descriptions)

    def test_forbidden_term_triggers_hard_gate(self):
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        ev = make_evidence(content_summary="據說台東市出現災情")
        state = make_state(raw_evidence=[ev])
        result = a3_anomaly_auditor(state)
        assert result["hard_gate_triggered"] is True
        assert any(e["code"] == "E006" for e in result["active_errors"])

    def test_clean_summary_yields_no_e006(self):
        from backend.agents.a3_anomaly_auditor import _check_rules_violations
        ev = make_evidence(content_summary="台東市 10 分鐘雨量 5mm，無災情")
        errors = _check_rules_violations(ev)
        assert errors == []


# ════════════════════════════════════════════════════════════════
# TestCrossReportChecks — 跨報比對 E009/E010（DEVLOG-056）
# 透過 a3 node 端到端驗證（規則本體測試在 test_cross_report_checks.py）
# ════════════════════════════════════════════════════════════════

class TestCrossReportChecks:

    _baseline: dict = {}

    @pytest.fixture(autouse=True)
    def _baseline_from_ledger(self, monkeypatch):
        """W3：X1／X2 的基準改向帳本要已核准的第 N-1 報。

        本類測的是「A3 節點有沒有把跨報比對的結果接出來」，不是基準從哪裡來
        （那件事在 `tests/integration/test_cross_report_w3_wiring.py`，含突變檢查）。
        所以把帳本查詢接到 `_prev_with_cross_keys` 剛建的那份。
        """
        import backend.services.cross_report_checks as crc

        type(self)._baseline = {}
        monkeypatch.setattr(crc, "_load_approved_baseline",
                            lambda state, db_path=None: type(self)._baseline.get("value"))

    @classmethod
    def _prev_with_cross_keys(cls, cumulative=None, report_observation_time=None):
        prev = make_previous_d_state()
        if cumulative is not None:
            prev["cumulative"] = cumulative
        if report_observation_time is not None:
            prev["report_observation_time"] = report_observation_time
        cls._baseline["value"] = prev
        return prev

    def test_cumulative_regression_triggers_e009_and_hard_gate(self):
        """上一報累計撤離 100、本報 evidence evacuation_count=50 → E009/P2 + hard gate"""
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        prev = self._prev_with_cross_keys(
            cumulative={"evacuated_cumulative": 100})
        ev = make_evidence(content={"evacuation_count": 50})
        state = make_state(raw_evidence=[ev], previous_d_state=prev)
        result = a3_anomaly_auditor(state)
        e009 = [e for e in result["active_errors"] if e["code"] == "E009"]
        assert len(e009) == 1
        assert e009[0]["severity"] == "P2"
        assert e009[0]["class_"] == "B"
        assert result["hard_gate_triggered"] is True

    def test_cumulative_from_board_rows_in_state(self):
        """run_pipeline 路徑：state 帶看板 evacuation_rows，Σ累計撤離倒退 → E009"""
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        prev = self._prev_with_cross_keys(
            cumulative={"evacuated_cumulative": 100})
        state = make_state(raw_evidence=[make_evidence()], previous_d_state=prev)
        state["evacuation_rows"] = [{"鄉鎮": "太麻里鄉", "累計撤離": "60"}]
        result = a3_anomaly_auditor(state)
        codes = [e["code"] for e in result["active_errors"]]
        assert "E009" in codes
        assert result["hard_gate_triggered"] is True

    def test_time_regression_triggers_e010_and_hard_gate(self):
        """上一報觀測時間晚於本報 → E010/P2 + hard gate"""
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        prev = self._prev_with_cross_keys(
            report_observation_time="2026-03-17T12:00:00+08:00")
        ev = make_evidence(observation_time="2026-03-17T09:00:00+08:00")
        state = make_state(raw_evidence=[ev], previous_d_state=prev)
        result = a3_anomaly_auditor(state)
        e010 = [e for e in result["active_errors"] if e["code"] == "E010"]
        assert len(e010) == 1
        assert e010[0]["severity"] == "P2"
        assert result["hard_gate_triggered"] is True

    def test_no_previous_d_state_no_cross_report_errors(self):
        """第一報：無 previous_d_state → 無 E009/E010、不觸發 hard gate"""
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        ev = make_evidence(content={"evacuation_count": 50})
        state = make_state(raw_evidence=[ev], previous_d_state=None)
        result = a3_anomaly_auditor(state)
        codes = [e["code"] for e in result["active_errors"]]
        assert "E009" not in codes
        assert "E010" not in codes
        assert result["hard_gate_triggered"] is False

    def test_legacy_previous_without_new_keys_skips(self):
        """舊版 snapshot（無 cumulative/report_observation_time 鍵）→ 自動 skip"""
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        prev = make_previous_d_state()  # 舊格式，只有六個原始鍵
        ev = make_evidence(content={"evacuation_count": 50})
        state = make_state(raw_evidence=[ev], previous_d_state=prev)
        result = a3_anomaly_auditor(state)
        codes = [e["code"] for e in result["active_errors"]]
        assert "E009" not in codes
        assert "E010" not in codes

    def test_growing_cumulative_no_false_positive(self):
        """累計值正常遞增 → 不誤報"""
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        prev = self._prev_with_cross_keys(
            cumulative={"evacuated_cumulative": 25},
            report_observation_time="2026-03-17T06:00:00+08:00")
        ev = make_evidence(content={"evacuation_count": 80},
                           observation_time="2026-03-17T10:00:00+08:00")
        state = make_state(raw_evidence=[ev], previous_d_state=prev)
        result = a3_anomaly_auditor(state)
        codes = [e["code"] for e in result["active_errors"]]
        assert "E009" not in codes
        assert "E010" not in codes
        assert result["hard_gate_triggered"] is False

    def test_corrupt_previous_does_not_break_other_checks(self):
        """failure path：previous 壞格式 → 不 crash，其他檢查（E006 禁用詞）照常運作"""
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        prev = make_previous_d_state()
        prev["cumulative"] = "garbage"
        prev["report_observation_time"] = ["not", "a", "time"]
        ev = make_evidence(content_summary="據說台東市出現災情",
                           content={"evacuation_count": 50})
        state = make_state(raw_evidence=[ev], previous_d_state=prev)
        result = a3_anomaly_auditor(state)  # 不得 raise
        codes = [e["code"] for e in result["active_errors"]]
        assert "E009" not in codes
        assert "E010" not in codes
        assert "E006" in codes  # 其他檢查不受影響
