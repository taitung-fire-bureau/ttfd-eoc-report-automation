"""跨報一致性檢查（X1 累計倒退 / X2 時間倒流）單元測試 — DEVLOG-056。

對應 backend/services/cross_report_checks.py。
規則移植自 docs/golden_sample/_cross_report_checks.py（離線 211 份／16 事件校準）。
"""

import logging

from backend.services.cross_report_checks import (
    CUMULATIVE_REVIEW,
    CUMULATIVE_STRICT,
    check_cumulative_regression,
    check_report_time_regression,
    compute_report_observation_time,
    extract_cumulative_snapshot,
    parse_report_time,
)


# ── 測試輔助 ─────────────────────────────────────────────────

def make_evidence(observation_time="2026-03-17T10:00:00+08:00", content=None):
    return {
        "evidence_id": "EVD-20260317-CWA-001",
        "source_type": "CWA_API",
        "observation_time": observation_time,
        "collection_time": "2026-03-17T10:05:00+08:00",
        "content": content or {},
    }


def make_previous_d_state(cumulative=None, report_observation_time=None):
    prev = {
        "rainfall": {},
        "wind_speed": {},
        "power_outage": 0,
        "evacuation": 0,
        "traffic_blocks": [],
        "timestamp": "2026-03-17T09:00:00+08:00",
    }
    if cumulative is not None:
        prev["cumulative"] = cumulative
    if report_observation_time is not None:
        prev["report_observation_time"] = report_observation_time
    return prev


# ════════════════════════════════════════════════════════════════
# TestParseReportTime — 民國/西元/ISO 時間解析
# ════════════════════════════════════════════════════════════════

class TestParseReportTime:

    def test_iso_format(self):
        dt = parse_report_time("2026-03-17T10:00:00+08:00")
        assert dt is not None
        assert (dt.year, dt.month, dt.day, dt.hour) == (2026, 3, 17, 10)

    def test_roc_format_with_time(self):
        dt = parse_report_time("113/07/24 12:00")
        assert dt is not None
        assert (dt.year, dt.month, dt.day, dt.hour) == (2024, 7, 24, 12)

    def test_roc_format_date_only(self):
        dt = parse_report_time("105/09/26")
        assert dt is not None
        assert (dt.year, dt.month, dt.day) == (2016, 9, 26)

    def test_western_slash_format(self):
        dt = parse_report_time("2016/09/26 17:00")
        assert dt is not None
        assert (dt.year, dt.hour) == (2016, 17)

    def test_garbage_returns_none(self):
        assert parse_report_time("garbage") is None

    def test_none_returns_none(self):
        assert parse_report_time(None) is None

    def test_non_string_returns_none(self):
        assert parse_report_time(12345) is None

    def test_invalid_date_returns_none(self):
        assert parse_report_time("113/13/45") is None


# ════════════════════════════════════════════════════════════════
# TestExtractCumulativeSnapshot — 本報累計快照（A3/A4 共用）
# ════════════════════════════════════════════════════════════════

class TestExtractCumulativeSnapshot:

    def test_board_rows_summed(self):
        """看板結構表路徑：Σ累計撤離、Σ死亡/失蹤/受傷"""
        state = {
            "evacuation_rows": [
                {"鄉鎮": "太麻里鄉", "累計撤離": "30"},
                {"鄉鎮": "卑南鄉", "累計撤離": "20"},
            ],
            "casualty_rows": [
                {"鄉鎮": "太麻里鄉", "死亡": 1, "失蹤": 0, "受傷": 3},
                {"鄉鎮": "卑南鄉", "死亡": 0, "失蹤": 1, "受傷": 2},
            ],
        }
        snap = extract_cumulative_snapshot(state, [])
        assert snap["evacuated_cumulative"] == 50.0
        assert snap["deaths"] == 1.0
        assert snap["missing"] == 1.0
        assert snap["injuries"] == 5.0
        assert snap["source"] == "board"

    def test_board_empty_string_values_count_as_zero(self):
        """看板欄位空字串 → 0（與 board_export 合計口徑一致）"""
        state = {"evacuation_rows": [{"累計撤離": ""}, {"累計撤離": "10"}]}
        snap = extract_cumulative_snapshot(state, [])
        assert snap["evacuated_cumulative"] == 10.0

    def test_evidence_fallback(self):
        """無看板結構表 → 退 evidence content（backtest fixture 同名欄位）"""
        evs = [make_evidence(content={"evacuation_count": 25, "casualty_count": 2})]
        snap = extract_cumulative_snapshot({}, evs)
        assert snap["evacuated_cumulative"] == 25.0
        assert snap["casualty_total"] == 2.0
        assert snap["deaths"] is None  # evidence 路徑無傷亡明細
        assert snap["source"] == "evidence"

    def test_no_sources_all_none(self):
        snap = extract_cumulative_snapshot({}, [])
        assert snap["evacuated_cumulative"] is None
        assert snap["casualty_total"] is None
        assert snap["source"] is None

    def test_evidence_null_values_skipped(self):
        """fixture 常見 casualty_count: null → 不取"""
        evs = [make_evidence(content={"evacuation_count": None, "casualty_count": None})]
        snap = extract_cumulative_snapshot({}, evs)
        assert snap["evacuated_cumulative"] is None
        assert snap["casualty_total"] is None

    def test_malformed_state_does_not_raise(self):
        """evacuation_rows 是字串等壞格式 → 不 crash，回 None 快照"""
        snap = extract_cumulative_snapshot({"evacuation_rows": "garbage"}, [])
        assert snap["evacuated_cumulative"] is None


# ════════════════════════════════════════════════════════════════
# TestComputeReportObservationTime — 本報觀測時間彙整
# ════════════════════════════════════════════════════════════════

class TestComputeReportObservationTime:

    def test_max_of_multiple(self):
        evs = [
            make_evidence(observation_time="2026-03-17T09:00:00+08:00"),
            make_evidence(observation_time="2026-03-17T11:00:00+08:00"),
            make_evidence(observation_time="2026-03-17T10:00:00+08:00"),
        ]
        assert compute_report_observation_time(evs) == "2026-03-17T11:00:00+08:00"

    def test_unparseable_entries_skipped(self):
        evs = [
            make_evidence(observation_time="not-a-date"),
            make_evidence(observation_time="2026-03-17T10:00:00+08:00"),
        ]
        assert compute_report_observation_time(evs) == "2026-03-17T10:00:00+08:00"

    def test_empty_returns_none(self):
        assert compute_report_observation_time([]) is None

    def test_all_unparseable_returns_none(self):
        assert compute_report_observation_time([make_evidence(observation_time="???")]) is None


# ════════════════════════════════════════════════════════════════
# TestCumulativeRegression — X1 累計倒退（E009）
# ════════════════════════════════════════════════════════════════

class TestCumulativeRegression:

    def test_strict_field_regression_hits_e009_p2(self):
        """累計撤離 100 → 80：E009/P2（STRICT，無待複核字樣）"""
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": 100})
        snap = {"evacuated_cumulative": 80.0}
        errors = check_cumulative_regression(snap, prev)
        assert len(errors) == 1
        err = errors[0]
        assert err["code"] == "E009"
        assert err["severity"] == "P2"
        assert err["class_"] == "B"
        assert "累計撤離人數" in err["description"]
        assert "待複核" not in err["description"]

    def test_increase_no_error(self):
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": 80})
        assert check_cumulative_regression({"evacuated_cumulative": 100.0}, prev) == []

    def test_equal_value_no_error(self):
        """相等不算倒退（嚴格 <，離線口徑）"""
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": 100})
        assert check_cumulative_regression({"evacuated_cumulative": 100.0}, prev) == []

    def test_review_field_regression_marks_review(self):
        """deaths 2 → 1：E009/P2 且 description 標「待複核」"""
        prev = make_previous_d_state(cumulative={"deaths": 2})
        errors = check_cumulative_regression({"deaths": 1.0}, prev)
        assert len(errors) == 1
        assert errors[0]["code"] == "E009"
        assert errors[0]["severity"] == "P2"
        assert "待複核" in errors[0]["description"]

    def test_multiple_fields_independent(self):
        prev = make_previous_d_state(
            cumulative={"evacuated_cumulative": 100, "deaths": 2, "injuries": 5})
        snap = {"evacuated_cumulative": 50.0, "deaths": 1.0, "injuries": 5.0}
        errors = check_cumulative_regression(snap, prev)
        assert len(errors) == 2  # evacuated + deaths；injuries 相等不算

    def test_no_previous_returns_empty(self):
        """第一報：previous_d_state=None → skip"""
        assert check_cumulative_regression({"evacuated_cumulative": 50.0}, None) == []

    def test_previous_without_cumulative_key_returns_empty(self):
        """舊版 snapshot（無 cumulative 鍵）→ skip，升級過渡自癒"""
        prev = make_previous_d_state()  # 不帶 cumulative
        assert check_cumulative_regression({"evacuated_cumulative": 50.0}, prev) == []

    def test_previous_value_none_skipped(self):
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": None})
        assert check_cumulative_regression({"evacuated_cumulative": 50.0}, prev) == []

    def test_current_value_none_skipped(self):
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": 100})
        assert check_cumulative_regression({"evacuated_cumulative": None}, prev) == []

    def test_bool_values_not_treated_as_numbers(self):
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": True})
        assert check_cumulative_regression({"evacuated_cumulative": 0.0}, prev) == []

    # ── 失敗路徑 ────────────────────────────────────────────

    def test_previous_cumulative_is_string_no_raise_warns(self, caplog):
        """prev cumulative 整包是字串 → 不 raise、回 []、有 warning"""
        prev = make_previous_d_state(cumulative="garbage")
        with caplog.at_level(logging.WARNING):
            errors = check_cumulative_regression({"evacuated_cumulative": 50.0}, prev)
        assert errors == []
        assert any("cross_report" in r.message for r in caplog.records)

    def test_previous_value_is_string_no_raise_warns(self, caplog):
        """prev 單一欄位值是 'abc' → 不 raise、該欄 skip、有 warning"""
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": "abc"})
        with caplog.at_level(logging.WARNING):
            errors = check_cumulative_regression({"evacuated_cumulative": 50.0}, prev)
        assert errors == []
        assert any("evacuated_cumulative" in r.message for r in caplog.records)

    def test_previous_cumulative_is_list_no_raise(self):
        prev = make_previous_d_state(cumulative=[1, 2, 3])
        assert check_cumulative_regression({"evacuated_cumulative": 50.0}, prev) == []

    def test_field_constants_cover_expected_keys(self):
        """欄位常數守衛：case_count 類欄位不得混入（離線 27/45 假陽性教訓）"""
        all_keys = set(CUMULATIVE_STRICT) | set(CUMULATIVE_REVIEW)
        assert "evacuated_cumulative" in CUMULATIVE_STRICT
        assert {"deaths", "injuries", "missing"} <= set(CUMULATIVE_REVIEW)
        assert not any("case_count" in k for k in all_keys)


# ════════════════════════════════════════════════════════════════
# TestReportTimeRegression — X2 觀測時間倒流（E010）
# ════════════════════════════════════════════════════════════════

class TestReportTimeRegression:

    def test_time_regression_hits_e010_p2(self):
        """上一報 12:00、本報 max obs 09:00 → E010/P2"""
        prev = make_previous_d_state(
            report_observation_time="2026-03-17T12:00:00+08:00")
        evs = [make_evidence(observation_time="2026-03-17T09:00:00+08:00")]
        errors = check_report_time_regression(evs, prev)
        assert len(errors) == 1
        assert errors[0]["code"] == "E010"
        assert errors[0]["severity"] == "P2"
        assert errors[0]["class_"] == "B"

    def test_time_advances_no_error(self):
        prev = make_previous_d_state(
            report_observation_time="2026-03-17T09:00:00+08:00")
        evs = [make_evidence(observation_time="2026-03-17T12:00:00+08:00")]
        assert check_report_time_regression(evs, prev) == []

    def test_equal_time_no_error(self):
        prev = make_previous_d_state(
            report_observation_time="2026-03-17T10:00:00+08:00")
        evs = [make_evidence(observation_time="2026-03-17T10:00:00+08:00")]
        assert check_report_time_regression(evs, prev) == []

    def test_roc_format_previous_parsed(self):
        """上一報時間是民國格式也要能比（naive vs naive）"""
        prev = make_previous_d_state(report_observation_time="115/03/17 12:00")
        evs = [make_evidence(observation_time="2026-03-17 09:00:00")]
        errors = check_report_time_regression(evs, prev)
        assert len(errors) == 1
        assert errors[0]["code"] == "E010"

    def test_no_previous_returns_empty(self):
        evs = [make_evidence()]
        assert check_report_time_regression(evs, None) == []

    def test_previous_without_time_key_returns_empty(self):
        """舊版 snapshot（無 report_observation_time 鍵）→ skip"""
        prev = make_previous_d_state()
        evs = [make_evidence()]
        assert check_report_time_regression(evs, prev) == []

    def test_unparseable_previous_no_raise_warns(self, caplog):
        prev = make_previous_d_state(report_observation_time="garbage")
        evs = [make_evidence()]
        with caplog.at_level(logging.WARNING):
            errors = check_report_time_regression(evs, prev)
        assert errors == []
        assert any("report_observation_time" in r.message for r in caplog.records)

    def test_no_parseable_current_returns_empty(self):
        prev = make_previous_d_state(
            report_observation_time="2026-03-17T12:00:00+08:00")
        evs = [make_evidence(observation_time="???")]
        assert check_report_time_regression(evs, prev) == []

    def test_empty_evidence_returns_empty(self):
        prev = make_previous_d_state(
            report_observation_time="2026-03-17T12:00:00+08:00")
        assert check_report_time_regression([], prev) == []
