"""
TDD：A1 CWA API 格式解析測試
對應真實 API 回應格式（output/rainfall_sample.json / weather_sample.json）

執行：pytest tests/unit/test_a1_parser.py -v
"""

import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

from backend.config import settings
from backend.agents.a1_cwa_agent import (
    _filter_taitung,
    _build_rainfall_evidence,
    _build_weather_evidence,
    _safe_float,
    _summarize_rainfall,
    _summarize_weather,
)

TZ = timezone(timedelta(hours=8))
COL_TIME = datetime(2026, 3, 26, 10, 5, 0, tzinfo=TZ)

# ── 真實 API 格式 Fixtures ──────────────────────────────────

@pytest.fixture
def taitung_rainfall_station():
    """模擬一筆臺東縣雨量測站（對應真實 API 格式）"""
    return {
        "StationName": "卑南",
        "StationId": "C0Z200",
        "Maintainer": "中央氣象署",
        "ObsTime": {"DateTime": "2026-03-26T10:00:00+08:00"},
        "GeoInfo": {
            "CountyName": "臺東縣",
            "TownName": "卑南鄉",
        },
        "RainfallElement": {
            "Now": {"Precipitation": "1.5"},
            "Past10Min": {"Precipitation": "42.0"},
            "Past1hr": {"Precipitation": "85.0"},
            "Past3hr": {"Precipitation": "150.0"},
            "Past6Hr": {"Precipitation": "200.0"},
            "Past12hr": {"Precipitation": "300.0"},
            "Past24hr": {"Precipitation": "350.0"},
        },
    }


@pytest.fixture
def taitung_weather_station():
    """模擬一筆臺東縣氣象測站（對應真實 API 格式）"""
    return {
        "StationName": "臺東",
        "StationId": "467660",
        "ObsTime": {"DateTime": "2026-03-26T10:00:00+08:00"},
        "GeoInfo": {
            "CountyName": "臺東縣",
            "TownName": "臺東市",
        },
        "WeatherElement": {
            "Weather": "多雲",
            "Now": {"Precipitation": "0.5"},
            "WindDirection": "135.0",
            "WindSpeed": "8.5",
            "AirTemperature": "28.3",
            "GustInfo": {
                "PeakGustSpeed": "15.2",
                "Occurred_at": {"WindDirection": "140.0", "DateTime": "2026-03-26T09:55:00+08:00"},
            },
        },
    }


@pytest.fixture
def non_taitung_station():
    """非臺東縣測站（應被篩除）"""
    return {
        "StationName": "花蓮",
        "StationId": "466990",
        "GeoInfo": {"CountyName": "花蓮縣", "TownName": "花蓮市"},
        "RainfallElement": {"Past10Min": {"Precipitation": "0.0"}},
    }


@pytest.fixture
def missing_value_station():
    """含缺值（-99）的測站"""
    return {
        "StationName": "大武",
        "StationId": "C0Z210",
        "ObsTime": {"DateTime": "2026-03-26T10:00:00+08:00"},
        "GeoInfo": {"CountyName": "臺東縣", "TownName": "大武鄉"},
        "RainfallElement": {
            "Past10Min": {"Precipitation": "-99"},   # 缺值
            "Past1hr": {"Precipitation": "-99"},
            "Past24hr": {"Precipitation": "120.0"},
        },
    }


# ── 篩選臺東縣 ──────────────────────────────────────────────

class TestFilterTaitung:

    def test_keeps_taitung_stations(self, taitung_rainfall_station):
        raw = {"records": {"Station": [taitung_rainfall_station]}}
        result = _filter_taitung(raw)
        assert len(result) == 1
        assert result[0]["StationName"] == "卑南"

    def test_removes_non_taitung_stations(self, non_taitung_station):
        raw = {"records": {"Station": [non_taitung_station]}}
        result = _filter_taitung(raw)
        assert len(result) == 0

    def test_mixed_stations_only_taitung_kept(
        self, taitung_rainfall_station, non_taitung_station
    ):
        raw = {"records": {"Station": [taitung_rainfall_station, non_taitung_station]}}
        result = _filter_taitung(raw)
        assert len(result) == 1

    def test_empty_stations(self):
        raw = {"records": {"Station": []}}
        assert _filter_taitung(raw) == []


# ── 雨量 Evidence 建立 ──────────────────────────────────────

class TestBuildRainfallEvidence:

    def test_successful_evidence_creation(self, taitung_rainfall_station):
        ev, errors = _build_rainfall_evidence(taitung_rainfall_station, COL_TIME, 1)
        assert ev is not None
        assert errors == []

    def test_evidence_id_format(self, taitung_rainfall_station):
        ev, _ = _build_rainfall_evidence(taitung_rainfall_station, COL_TIME, 1)
        assert ev["evidence_id"].startswith("EVD-")
        assert "-CWA-" in ev["evidence_id"]
        assert ev["evidence_id"].endswith("001")

    def test_sha256_in_evidence(self, taitung_rainfall_station):
        ev, _ = _build_rainfall_evidence(taitung_rainfall_station, COL_TIME, 1)
        assert len(ev["sha256_hash"]) == 64

    def test_source_type_is_cwa_api(self, taitung_rainfall_station):
        ev, _ = _build_rainfall_evidence(taitung_rainfall_station, COL_TIME, 1)
        assert ev["source_type"] == "CWA_API"

    def test_source_descriptor_fields(self, taitung_rainfall_station):
        ev, _ = _build_rainfall_evidence(
            taitung_rainfall_station, COL_TIME, 1, run_id="RUN-A1-RAIN"
        )
        assert ev["source"] == {
            "source_system": "CWA_API",
            "source_mode": "primary",
            "source_locator": settings.CWA_RAINFALL_RESOURCE,
            "source_field": "rainfall_10min",
            "source_record_id": "C0Z200",
            "observation_time": "2026-03-26T10:00:00+08:00",
            "fetched_at": COL_TIME.isoformat(),
            "fallback_reason": None,
            "workflow_run_id": "RUN-A1-RAIN",
        }

    def test_content_summary_contains_station_name(self, taitung_rainfall_station):
        ev, _ = _build_rainfall_evidence(taitung_rainfall_station, COL_TIME, 1)
        assert "卑南" in ev["content_summary"]

    def test_content_summary_contains_rainfall(self, taitung_rainfall_station):
        ev, _ = _build_rainfall_evidence(taitung_rainfall_station, COL_TIME, 1)
        assert "42.0mm" in ev["content_summary"]

    def test_e005_triggered_on_over_300mm(self, taitung_rainfall_station):
        """10 分鐘雨量超過 300mm 應觸發 E005"""
        taitung_rainfall_station["RainfallElement"]["Past10Min"]["Precipitation"] = "350.0"
        _, errors = _build_rainfall_evidence(taitung_rainfall_station, COL_TIME, 1)
        codes = [e["code"] for e in errors]
        assert "E005" in codes

    def test_e003_triggered_on_inverted_time(self, taitung_rainfall_station):
        """obs_time 晚於 col_time 應觸發 E003"""
        taitung_rainfall_station["ObsTime"]["DateTime"] = "2026-03-26T10:30:00+08:00"
        ev, errors = _build_rainfall_evidence(taitung_rainfall_station, COL_TIME, 1)
        assert ev is None
        codes = [e["code"] for e in errors]
        assert "E003" in codes

    def test_missing_value_handled_gracefully(self, missing_value_station):
        """缺值（-99）不應造成 crash"""
        ev, errors = _build_rainfall_evidence(missing_value_station, COL_TIME, 1)
        assert ev is not None   # 仍可建立（24hr 有值）
        assert "E005" not in [e["code"] for e in errors]   # -99 不觸發 E005


# ── 風速 Evidence 建立 ──────────────────────────────────────

class TestBuildWeatherEvidence:

    def test_successful_weather_evidence(self, taitung_weather_station):
        ev, errors = _build_weather_evidence(taitung_weather_station, COL_TIME, 2)
        assert ev is not None
        assert errors == []

    def test_wind_speed_in_summary(self, taitung_weather_station):
        ev, _ = _build_weather_evidence(taitung_weather_station, COL_TIME, 2)
        assert "8.5m/s" in ev["content_summary"]

    def test_gust_speed_in_summary(self, taitung_weather_station):
        ev, _ = _build_weather_evidence(taitung_weather_station, COL_TIME, 2)
        assert "15.2m/s" in ev["content_summary"]

    def test_source_descriptor_fields(self, taitung_weather_station):
        ev, _ = _build_weather_evidence(
            taitung_weather_station, COL_TIME, 2, run_id="RUN-A1-WIND"
        )
        assert ev["source"]["source_locator"] == settings.CWA_WEATHER_RESOURCE
        assert ev["source"]["source_field"] == "wind_speed"
        assert ev["source"]["source_record_id"] == "467660"
        assert ev["source"]["source_mode"] == "primary"
        assert ev["source"]["workflow_run_id"] == "RUN-A1-WIND"

    def test_missing_gust_speed_handled(self, taitung_weather_station):
        """陣風缺值（-99）不應 crash"""
        taitung_weather_station["WeatherElement"]["GustInfo"]["PeakGustSpeed"] = "-99"
        ev, errors = _build_weather_evidence(taitung_weather_station, COL_TIME, 2)
        assert ev is not None


# ── _safe_float ─────────────────────────────────────────────

class TestSafeFloat:

    def test_normal_value(self):
        assert _safe_float("42.0") == 42.0

    def test_missing_value_returns_none(self):
        assert _safe_float("-99") is None

    def test_none_returns_none(self):
        assert _safe_float(None) is None

    def test_already_float(self):
        assert _safe_float(8.5) == 8.5

    def test_invalid_string_returns_none(self):
        assert _safe_float("N/A") is None


# ── 摘要格式 ────────────────────────────────────────────────

class TestSummarize:

    def test_rainfall_summary_format(self):
        data = {
            "station_name": "卑南", "township": "卑南鄉",
            "rainfall_10min": 42.0, "rainfall_1hr": 85.0, "rainfall_24hr": 350.0,
        }
        summary = _summarize_rainfall(data)
        assert "卑南鄉" in summary
        assert "42.0mm" in summary

    def test_weather_summary_format(self):
        data = {
            "station_name": "臺東", "township": "臺東市",
            "wind_speed": 8.5, "gust_speed": 15.2, "wind_direction": "135.0",
        }
        summary = _summarize_weather(data)
        assert "8.5m/s" in summary
        assert "15.2m/s" in summary
