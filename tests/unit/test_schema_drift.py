"""Unit tests for backend.services.schema_drift（TODO-B2）。

資料欄位監控（schema drift 偵測）—
本檔覆蓋偵測引擎 + 三個內建 schema（CWA 雨量 / CWA 氣象 / TTFD 看板）的行為。
"""
from __future__ import annotations

import pytest

from backend.services.schema_drift import (
    CWA_RAINFALL_SCHEMA,
    CWA_WEATHER_SCHEMA,
    DriftEvent,
    DriftKind,
    PathExpectation,
    SCHEMA_REGISTRY,
    SchemaExpectation,
    TTFD_BOARD_SCHEMA,
    detect_schema_drift,
    summarize_drift,
)


# ── DriftEvent.severity ───────────────────────────────────────


def test_drift_event_critical_returns_p2():
    e = DriftEvent(
        kind=DriftKind.MISSING_REQUIRED,
        path="records.Station",
        expected_type="list",
        actual_repr="<missing>",
        critical=True,
    )
    assert e.severity() == "P2"


def test_drift_event_non_critical_returns_p3():
    e = DriftEvent(
        kind=DriftKind.MISSING_REQUIRED,
        path="records.Station[].GeoInfo",
        expected_type="dict",
        actual_repr="<missing>",
        critical=False,
    )
    assert e.severity() == "P3"


# ── detect_schema_drift：基本路徑解析 ───────────────────────


def _simple_expectation() -> SchemaExpectation:
    return SchemaExpectation(
        source_name="test_source",
        required_paths=[
            PathExpectation("records", "dict", critical=True),
            PathExpectation("records.Station", "list", critical=True, min_length=1),
            PathExpectation("records.Station[].StationId", "str", critical=True),
            PathExpectation("records.Station[].Optional", "str"),
        ],
    )


def test_detect_no_drift_for_compliant_payload():
    payload = {
        "records": {
            "Station": [
                {"StationId": "A1", "Optional": "extra1"},
                {"StationId": "A2", "Optional": "extra2"},
            ]
        }
    }
    assert detect_schema_drift(payload, _simple_expectation()) == []


def test_detect_missing_required_top_level():
    payload = {}
    events = detect_schema_drift(payload, _simple_expectation())
    kinds = [(e.kind, e.path, e.critical) for e in events]
    assert (DriftKind.MISSING_REQUIRED, "records", True) in kinds


def test_detect_type_mismatch_returns_event():
    payload = {"records": "not-a-dict"}
    events = detect_schema_drift(payload, _simple_expectation())
    kinds = {(e.kind, e.path) for e in events}
    assert (DriftKind.TYPE_MISMATCH, "records") in kinds


def test_detect_empty_required_list_for_min_length():
    payload = {"records": {"Station": []}}
    events = detect_schema_drift(payload, _simple_expectation())
    kinds = {(e.kind, e.path) for e in events}
    assert (DriftKind.EMPTY_REQUIRED, "records.Station") in kinds


def test_detect_missing_inside_list_item():
    """有 2 個 station，其中第 2 個缺 StationId → 應命中 records.Station[1].StationId。"""
    payload = {
        "records": {
            "Station": [
                {"StationId": "A1"},
                {"Optional": "no-id"},
            ]
        }
    }
    events = detect_schema_drift(payload, _simple_expectation())
    paths = [e.path for e in events]
    assert any(p.startswith("records.Station[1]") and p.endswith("StationId") for p in paths)


def test_detect_optional_missing_is_not_critical():
    payload = {
        "records": {
            "Station": [
                {"StationId": "A1"},  # 缺 Optional 欄位（非 critical）
            ]
        }
    }
    events = detect_schema_drift(payload, _simple_expectation())
    optional_events = [e for e in events if e.path.endswith("Optional")]
    assert len(optional_events) == 1
    assert optional_events[0].critical is False
    assert optional_events[0].severity() == "P3"


def test_detect_payload_none_yields_all_critical_missing():
    events = detect_schema_drift(None, _simple_expectation())
    assert len(events) > 0
    assert all(e.critical and e.kind == DriftKind.MISSING_REQUIRED for e in events)


def test_detect_any_type_accepts_any_non_none_value():
    schema = SchemaExpectation(
        source_name="any_schema",
        required_paths=[
            PathExpectation("value", "any", critical=True),
        ],
    )
    for v in (0, "x", 0.0, [], False):
        assert detect_schema_drift({"value": v}, schema) == [], f"any 應接受 {v!r}"
    # None 視為 EMPTY
    events = detect_schema_drift({"value": None}, schema)
    assert events
    assert events[0].kind == DriftKind.EMPTY_REQUIRED


# ── 內建 schema：CWA rainfall ─────────────────────────────────


def _valid_cwa_rainfall_payload() -> dict:
    return {
        "records": {
            "Station": [{
                "StationId": "C0Z100",
                "StationName": "臺東",
                "GeoInfo": {"CountyName": "臺東縣", "TownName": "臺東市"},
                "ObsTime": {"DateTime": "2026-06-01T10:00:00+08:00"},
                "RainfallElement": {
                    "Past10Min": {"Precipitation": "5.0"},
                },
            }]
        }
    }


def test_cwa_rainfall_clean_payload_has_no_drift():
    assert detect_schema_drift(_valid_cwa_rainfall_payload(), CWA_RAINFALL_SCHEMA) == []


def test_cwa_rainfall_renamed_station_field_detected():
    """CWA 把 Station 改名為 stations → 應觸發 critical drift。"""
    payload = {"records": {"stations": _valid_cwa_rainfall_payload()["records"]["Station"]}}
    events = detect_schema_drift(payload, CWA_RAINFALL_SCHEMA)
    assert any(
        e.path == "records.Station" and e.critical and e.kind == DriftKind.MISSING_REQUIRED
        for e in events
    )


def test_cwa_rainfall_obs_time_becomes_int_detected():
    """ObsTime.DateTime 從 str 變 int → 應觸發 type_mismatch。"""
    payload = _valid_cwa_rainfall_payload()
    payload["records"]["Station"][0]["ObsTime"]["DateTime"] = 1759282800  # unix ts
    events = detect_schema_drift(payload, CWA_RAINFALL_SCHEMA)
    type_events = [e for e in events if e.kind == DriftKind.TYPE_MISMATCH]
    assert any("ObsTime" in e.path and "DateTime" in e.path for e in type_events)


def test_cwa_rainfall_extra_top_level_field_is_ignored():
    """上游加新欄位（additive） — 不視為 drift（防誤報）。"""
    payload = _valid_cwa_rainfall_payload()
    payload["records"]["new_optional_block"] = {"some": "data"}
    assert detect_schema_drift(payload, CWA_RAINFALL_SCHEMA) == []


def test_cwa_weather_clean_payload_has_no_drift():
    payload = {
        "records": {
            "Station": [{
                "StationId": "C0Z100",
                "StationName": "臺東",
                "ObsTime": {"DateTime": "2026-06-01T10:00:00+08:00"},
                "WeatherElement": {
                    "WindSpeed": "3.5",
                    "GustInfo": {"PeakGustSpeed": "7.2"},
                },
            }]
        }
    }
    assert detect_schema_drift(payload, CWA_WEATHER_SCHEMA) == []


# ── 內建 schema：TTFD 看板 ───────────────────────────────────


def _valid_ttfd_payload() -> dict:
    return {
        "disasters": [{
            "category": "淹水",
            "content": "臺東市南區道路積水 10cm",
            "department": "臺東縣消防局",
            "timestamp": "2026-06-01 10:00:00",
        }]
    }


def test_ttfd_clean_payload_has_no_drift():
    assert detect_schema_drift(_valid_ttfd_payload(), TTFD_BOARD_SCHEMA) == []


def test_ttfd_renamed_disasters_field_detected():
    payload = {"events": _valid_ttfd_payload()["disasters"]}
    events = detect_schema_drift(payload, TTFD_BOARD_SCHEMA)
    assert any(e.path == "disasters" and e.critical for e in events)


def test_ttfd_empty_disasters_list_is_allowed():
    """空 disasters list 不應 drift（無災情上報是合理常態）— TTFD_BOARD_SCHEMA 對 disasters
    沒設 min_length，所以空 list 應通過。"""
    payload = {"disasters": []}
    assert detect_schema_drift(payload, TTFD_BOARD_SCHEMA) == []


def test_ttfd_missing_category_in_one_disaster_detected():
    payload = _valid_ttfd_payload()
    payload["disasters"].append({"content": "no-category", "department": "x", "timestamp": "2026-06-01 11:00:00"})
    events = detect_schema_drift(payload, TTFD_BOARD_SCHEMA)
    assert any("category" in e.path and "[1]" in e.path and e.critical for e in events)


# ── summarize_drift ─────────────────────────────────────────


def test_summarize_drift_returns_none_for_empty():
    assert summarize_drift([], "src") is None


def test_summarize_drift_includes_counts_and_examples():
    events = [
        DriftEvent(DriftKind.MISSING_REQUIRED, "a.b", "str", "<missing>", critical=True),
        DriftEvent(DriftKind.TYPE_MISMATCH, "a.c", "list", "dict", critical=False),
    ]
    s = summarize_drift(events, "TEST")
    assert "TEST" in s
    assert "1 critical" in s
    assert "1 warn" in s
    assert "missing_required@a.b" in s


def test_summarize_drift_truncates_long_lists():
    events = [
        DriftEvent(DriftKind.MISSING_REQUIRED, f"a.b{i}", "str", "<missing>", critical=False)
        for i in range(5)
    ]
    s = summarize_drift(events, "TEST")
    assert "..." in s, "5 個事件應截斷顯示前 3 個並加 ..."


# ── SCHEMA_REGISTRY 完整性 ──────────────────────────────────


def test_registry_contains_three_known_sources():
    assert set(SCHEMA_REGISTRY.keys()) == {
        CWA_RAINFALL_SCHEMA.source_name,
        CWA_WEATHER_SCHEMA.source_name,
        TTFD_BOARD_SCHEMA.source_name,
    }
