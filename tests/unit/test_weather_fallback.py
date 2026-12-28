"""TDD 測試：CWA 氣象備援讀取（DEVLOG-059）

涵蓋 `backend/services/weather_fallback.py` 與 `weather_store.latest_per_station()`，
以及 `source_policy` 的新鮮度門檻判定。

執行：pytest tests/unit/test_weather_fallback.py -v
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.models.evidence import SourceDescriptor
from backend.services import source_policy, weather_fallback, weather_store

TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 8, 28, 12, 0, 0, tzinfo=TZ)


# ── Fixtures ────────────────────────────────────────────────

def _rain_row(station_id: str, obs_time: datetime, *, mm=12.5, name=None, township="臺東市"):
    return {
        "obs_time": obs_time.isoformat(),
        "station_id": station_id,
        "station_name": name or f"{station_id}站",
        "township": township,
        "obs_type": "rainfall",
        "rainfall_10min": mm,
        "rainfall_1hr": mm * 2,
        "rainfall_24hr": mm * 10,
        "wind_speed": None,
        "gust_speed": None,
        "wind_direction": None,
        "alert_level": None,
        "source": "CWA_API",
        "collected_at": obs_time.isoformat(),
    }


def _wind_row(station_id: str, obs_time: datetime, *, speed=11.0):
    return {
        "obs_time": obs_time.isoformat(),
        "station_id": station_id,
        "station_name": f"{station_id}站",
        "township": "成功鎮",
        "obs_type": "wind",
        "rainfall_10min": None,
        "rainfall_1hr": None,
        "rainfall_24hr": None,
        "wind_speed": speed,
        "gust_speed": speed + 5,
        "wind_direction": "NE",
        "alert_level": None,
        "source": "CWA_API",
        "collected_at": obs_time.isoformat(),
    }


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "weather.sqlite"


# ── weather_store.latest_per_station ────────────────────────

class TestLatestPerStation:

    def test_returns_newest_row_per_station(self, db_path):
        weather_store.insert_observations(
            [
                _rain_row("C0S66", NOW - timedelta(minutes=60), mm=1.0),
                _rain_row("C0S66", NOW - timedelta(minutes=10), mm=9.0),
                _rain_row("C0S67", NOW - timedelta(minutes=30), mm=4.0),
            ],
            db_path=db_path,
        )
        rows = weather_store.latest_per_station("rainfall", db_path=db_path)
        assert len(rows) == 2
        by_station = {row["station_id"]: row for row in rows}
        assert by_station["C0S66"]["rainfall_10min"] == 9.0
        assert by_station["C0S67"]["rainfall_10min"] == 4.0

    def test_skips_rows_with_no_observed_value(self, db_path):
        """全欄 NULL 的列是「測站回報缺值」，不是成功觀測，不得當備援。"""
        empty = _rain_row("C0S66", NOW - timedelta(minutes=5))
        empty.update(rainfall_10min=None, rainfall_1hr=None, rainfall_24hr=None)
        weather_store.insert_observations(
            [_rain_row("C0S66", NOW - timedelta(minutes=90), mm=3.0), empty],
            db_path=db_path,
        )
        rows = weather_store.latest_per_station("rainfall", db_path=db_path)
        assert len(rows) == 1
        assert rows[0]["rainfall_10min"] == 3.0

    def test_obs_type_isolated(self, db_path):
        weather_store.insert_observations(
            [_rain_row("C0S66", NOW), _wind_row("466990", NOW)], db_path=db_path
        )
        assert len(weather_store.latest_per_station("rainfall", db_path=db_path)) == 1
        assert len(weather_store.latest_per_station("wind", db_path=db_path)) == 1

    def test_unknown_obs_type_returns_empty(self, db_path):
        assert weather_store.latest_per_station("earthquake", db_path=db_path) == []

    def test_empty_store_returns_empty(self, db_path):
        assert weather_store.latest_per_station("rainfall", db_path=db_path) == []


# ── 新鮮度門檻 ──────────────────────────────────────────────

class TestFallbackThreshold:

    def test_registry_default_is_180_minutes(self):
        assert source_policy.fallback_max_age_minutes("rainfall") == 180
        assert source_policy.fallback_max_age_minutes("wind") == 180

    def test_unregistered_item_has_no_threshold(self):
        assert source_policy.fallback_max_age_minutes("disasters") is None
        assert source_policy.is_fallback_expired(NOW, "disasters", NOW) is False

    def test_env_override(self, monkeypatch):
        monkeypatch.setenv("EOC_WEATHER_FALLBACK_MAX_AGE_MIN", "30")
        assert source_policy.fallback_max_age_minutes("rainfall") == 30
        assert source_policy.is_fallback_expired(NOW - timedelta(minutes=45), "rainfall", NOW)

    def test_invalid_env_override_falls_back_to_registry(self, monkeypatch):
        """打錯字不得靜默把門檻關掉。"""
        monkeypatch.setenv("EOC_WEATHER_FALLBACK_MAX_AGE_MIN", "abc")
        assert source_policy.fallback_max_age_minutes("rainfall") == 180

    def test_boundary_not_expired(self):
        assert source_policy.is_fallback_expired(NOW - timedelta(minutes=180), "rainfall", NOW) is False
        assert source_policy.is_fallback_expired(NOW - timedelta(minutes=181), "rainfall", NOW) is True

    def test_unparseable_time_is_fail_closed(self):
        assert source_policy.is_fallback_expired("not-a-time", "rainfall", NOW) is True
        assert source_policy.is_fallback_expired(None, "rainfall", NOW) is True


# ── load_fallback 三態 ──────────────────────────────────────

class TestLoadFallback:

    def test_fresh_backup_returns_fallback(self, db_path):
        weather_store.insert_observations(
            [_rain_row("C0S66", NOW - timedelta(minutes=40), mm=7.5)], db_path=db_path
        )
        outcome = weather_fallback.load_fallback("rainfall", now=NOW, db_path=db_path)
        assert outcome.status == "fallback"
        assert outcome.usable is True
        assert outcome.freshness == "fallback"
        assert outcome.age_minutes == pytest.approx(40.0)
        assert outcome.max_age_minutes == 180
        assert len(outcome.stations) == 1
        assert "已自動改用歷史觀測庫備援" in outcome.warning

    def test_expired_backup_returns_stale_but_usable(self, db_path):
        weather_store.insert_observations(
            [_rain_row("C0S66", NOW - timedelta(minutes=260), mm=7.5)], db_path=db_path
        )
        outcome = weather_fallback.load_fallback("rainfall", now=NOW, db_path=db_path)
        assert outcome.status == "stale"
        assert outcome.usable is True
        assert outcome.freshness == "stale"
        assert "超過新鮮度門檻" in outcome.warning
        assert "stale=true" in outcome.reason

    def test_mixed_ages_keeps_only_fresh_stations(self, db_path):
        """一新一舊時不得混著標成「備援」，舊的要被丟掉並計數。"""
        weather_store.insert_observations(
            [
                _rain_row("C0S66", NOW - timedelta(minutes=20), mm=5.0),
                _rain_row("C0S67", NOW - timedelta(days=3), mm=1.0),
            ],
            db_path=db_path,
        )
        outcome = weather_fallback.load_fallback("rainfall", now=NOW, db_path=db_path)
        assert outcome.status == "fallback"
        assert [s["StationId"] for s in outcome.stations] == ["C0S66"]
        assert outcome.dropped_stale_stations == 1

    def test_empty_store_returns_unavailable(self, db_path):
        outcome = weather_fallback.load_fallback("rainfall", now=NOW, db_path=db_path)
        assert outcome.status == "unavailable"
        assert outcome.usable is False
        assert outcome.stations == []
        assert "無可用備援" in outcome.warning

    def test_db_error_degrades_without_raising(self, monkeypatch, db_path):
        """備援機制本身壞掉不得反過來打斷產報。"""
        def boom(*args, **kwargs):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(weather_store, "latest_per_station", boom)
        outcome = weather_fallback.load_fallback("rainfall", now=NOW, db_path=db_path)
        assert outcome.status == "unavailable"
        assert "fallback_error=RuntimeError" in outcome.reason

    def test_disabled_flag_skips_store_entirely(self, monkeypatch, db_path):
        calls = {"n": 0}

        def counted(*args, **kwargs):
            calls["n"] += 1
            return []

        monkeypatch.setattr(weather_store, "latest_per_station", counted)
        monkeypatch.setenv("EOC_CWA_FALLBACK", "off")
        outcome = weather_fallback.load_fallback("rainfall", now=NOW, db_path=db_path)
        assert outcome.status == "unavailable"
        assert calls["n"] == 0
        assert "EOC_CWA_FALLBACK=off" in outcome.reason

    def test_non_weather_item_rejected(self):
        with pytest.raises(ValueError):
            weather_fallback.load_fallback("disasters", now=NOW)


# ── 逆映射與來源九欄 ────────────────────────────────────────

class TestStationsFromRows:

    def test_rainfall_roundtrip_matches_cwa_shape(self, db_path):
        weather_store.insert_observations(
            [_rain_row("C0S66", NOW - timedelta(minutes=15), mm=6.5)], db_path=db_path
        )
        rows = weather_store.latest_per_station("rainfall", db_path=db_path)
        station = weather_fallback.stations_from_rows(rows, "rainfall")[0]
        assert station["StationId"] == "C0S66"
        assert station["GeoInfo"]["CountyName"] == "臺東縣"
        assert station["GeoInfo"]["TownName"] == "臺東市"
        assert station["RainfallElement"]["Past10Min"]["Precipitation"] == 6.5
        assert station["ObsTime"]["DateTime"]

    def test_wind_roundtrip_matches_cwa_shape(self, db_path):
        weather_store.insert_observations([_wind_row("466990", NOW)], db_path=db_path)
        rows = weather_store.latest_per_station("wind", db_path=db_path)
        station = weather_fallback.stations_from_rows(rows, "wind")[0]
        assert station["WeatherElement"]["WindSpeed"] == 11.0
        assert station["WeatherElement"]["GustInfo"]["PeakGustSpeed"] == 16.0
        assert station["WeatherElement"]["WindDirection"] == "NE"

    def test_rows_missing_dedup_key_are_skipped(self):
        rows = [{"station_id": None, "obs_time": NOW.isoformat()}, {"station_id": "X", "obs_time": None}]
        assert weather_fallback.stations_from_rows(rows, "rainfall") == []

    def test_reason_is_accepted_by_source_descriptor(self, db_path):
        """SourceDescriptor 在 fallback 模式強制 reason 非空，這裡把契約釘死。"""
        weather_store.insert_observations(
            [_rain_row("C0S66", NOW - timedelta(minutes=30))], db_path=db_path
        )
        outcome = weather_fallback.load_fallback("rainfall", now=NOW, db_path=db_path)
        descriptor = SourceDescriptor(
            source_system="WEATHER_STORE",
            source_mode="fallback",
            source_locator="weather_observations",
            source_field="rainfall_10min",
            source_record_id="C0S66",
            observation_time=NOW - timedelta(minutes=30),
            fetched_at=NOW,
            fallback_reason=outcome.reason,
            workflow_run_id="RUN-TEST",
        )
        assert descriptor.fallback_reason
        assert "trigger=source_down" in descriptor.fallback_reason


# ── 降級落帳記錄 ────────────────────────────────────────────

class TestDegradationRecord:

    def test_fallback_used_record_carries_audit_fields(self, db_path):
        weather_store.insert_observations(
            [_rain_row("C0S66", NOW - timedelta(minutes=30))], db_path=db_path
        )
        outcome = weather_fallback.load_fallback("rainfall", now=NOW, db_path=db_path)
        record = outcome.as_record(trigger="source_down", severity="P3")
        assert record["status"] == "fallback_used"
        assert record["severity"] == "P3"
        assert record["trigger"] == "source_down"
        assert record["source_system"] == "WEATHER_STORE"
        assert record["observation_time"]
        assert record["age_minutes"] == pytest.approx(30.0)
        assert record["station_count"] == 1

    def test_stale_and_unavailable_use_distinct_statuses(self, db_path):
        weather_store.insert_observations(
            [_rain_row("C0S66", NOW - timedelta(minutes=400))], db_path=db_path
        )
        stale = weather_fallback.load_fallback("rainfall", now=NOW, db_path=db_path)
        assert stale.as_record(trigger="source_down", severity="P2")["status"] == "fallback_stale"

        empty = weather_fallback.load_fallback("wind", now=NOW, db_path=db_path)
        assert empty.as_record(trigger="source_down", severity="P2")["status"] == "no_source_available"
