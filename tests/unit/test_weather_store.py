"""weather_store 離線單元測試。"""
from __future__ import annotations

import sqlite3

from backend.services import weather_store


def test_insert_seven_fields(tmp_path):
    db_path = tmp_path / "weather.sqlite"
    row = {
        "obs_time": "2026-07-07T14:10:00+08:00",
        "station_id": "C0S730",
        "station_name": "臺東",
        "township": "臺東市",
        "obs_type": "rainfall",
        "rainfall_10min": 1.0,
        "rainfall_1hr": 2.5,
        "rainfall_24hr": 12.0,
        "source": "CWA_API",
        "collected_at": "2026-07-07T14:12:00+08:00",
    }

    assert weather_store.insert_observations([row], db_path=db_path) == 1

    rows = weather_store.latest_observations(db_path=db_path)
    assert len(rows) == 1
    got = rows[0]
    assert got["obs_time"] == "2026-07-07T14:10:00+08:00"
    assert got["station_id"] == "C0S730"
    assert got["station_name"] == "臺東"
    assert got["township"] == "臺東市"
    assert got["rainfall_10min"] == 1.0
    assert got["rainfall_1hr"] == 2.5
    assert got["rainfall_24hr"] == 12.0
    assert got["alert_level"] is None


def test_insert_idempotent(tmp_path):
    db_path = tmp_path / "weather.sqlite"
    row = {
        "obs_time": "2026-07-07T14:10:00+08:00",
        "station_id": "C0S730",
        "station_name": "臺東",
        "township": "臺東市",
        "obs_type": "rainfall",
        "rainfall_1hr": 5.5,
        "source": "CWA_API",
        "collected_at": "2026-07-07T14:12:00+08:00",
    }

    assert weather_store.insert_observations([row], db_path=db_path) == 1
    assert weather_store.insert_observations([row], db_path=db_path) == 0

    with sqlite3.connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM weather_observations").fetchone()[0]
    assert count == 1


def test_rows_from_evidence_mapping():
    evidence = [
        {
            "source_type": "CWA_API",
            "observation_time": "2026-07-07T14:10:00+08:00",
            "collection_time": "2026-07-07T14:12:00+08:00",
            "content": {
                "station_id": "R001",
                "station_name": "雨量站",
                "township": "太麻里鄉",
                "rainfall_1hr": 5.5,
                "obs_time": "2026-07-07T14:10:00+08:00",
            },
        },
        {
            "source_type": "CWA_API",
            "observation_time": "2026-07-07T14:20:00+08:00",
            "collection_time": "2026-07-07T14:22:00+08:00",
            "content": {
                "station_id": "W001",
                "station_name": "風速站",
                "township": "成功鎮",
                "wind_speed": 8.0,
                "obs_time": "2026-07-07T14:20:00+08:00",
            },
        },
    ]

    rows = weather_store.rows_from_evidence(evidence)

    assert len(rows) == 2
    assert rows[0]["obs_type"] == "rainfall"
    assert rows[0]["obs_time"] == "2026-07-07T14:10:00+08:00"
    assert rows[0]["source"] == "CWA_API"
    assert rows[0]["rainfall_1hr"] == 5.5
    assert rows[1]["obs_type"] == "wind"
    assert rows[1]["obs_time"] == "2026-07-07T14:20:00+08:00"
    assert rows[1]["source"] == "CWA_API"
    assert rows[1]["wind_speed"] == 8.0


def test_rows_from_evidence_skips_incomplete():
    evidence = [
        {
            "source_type": "CWA_API",
            "observation_time": "2026-07-07T14:10:00+08:00",
            "collection_time": "2026-07-07T14:12:00+08:00",
            "content": {"rainfall_1hr": 5.5},
        },
        {
            "source_type": "CWA_API",
            "observation_time": "2026-07-07T14:20:00+08:00",
            "collection_time": "2026-07-07T14:22:00+08:00",
            "content": {},
        },
    ]

    assert weather_store.rows_from_evidence(evidence) == []


def test_empty_rows_returns_zero():
    assert weather_store.insert_observations([]) == 0


def test_rows_from_stations_mapping():
    """CWA API 原始測站 dict → 觀測列（collector 與 A1 旁路的實際入庫路徑）。"""
    rain = [{
        "StationId": "C0S730",
        "StationName": "假測站",
        "GeoInfo": {"TownName": "臺東市"},
        "ObsTime": {"DateTime": "2026-07-07T15:00:00+08:00"},
        "RainfallElement": {
            "Past10Min": {"Precipitation": "0.5"},
            "Past1hr": {"Precipitation": "5.5"},
            "Past24hr": {"Precipitation": "-99"},   # 缺值 → None
        },
    }]
    wind = [{
        "StationId": "467540",
        "StationName": "假氣象站",
        "GeoInfo": {"TownName": "大武鄉"},
        "ObsTime": {"DateTime": "2026-07-07T15:00:00+08:00"},
        "WeatherElement": {
            "WindSpeed": "8.0",
            "GustInfo": {"PeakGustSpeed": "12.3"},
            "WindDirection": "120",
        },
    }]
    rows = weather_store.rows_from_stations(rain, wind, "2026-07-07T15:02:00+08:00")
    assert len(rows) == 2
    r, w = rows
    assert r["obs_type"] == "rainfall" and r["rainfall_1hr"] == 5.5
    assert r["rainfall_24hr"] is None                     # -99 轉 None
    assert r["township"] == "臺東市" and r["source"] == "CWA_API"
    assert w["obs_type"] == "wind" and w["wind_speed"] == 8.0
    assert w["gust_speed"] == 12.3
    assert rows[0]["collected_at"] == "2026-07-07T15:02:00+08:00"


def test_rows_from_stations_skips_incomplete():
    """缺 StationId 或 ObsTime 的站跳過（去重鍵不完整）。"""
    bad = [
        {"StationName": "無站號", "ObsTime": {"DateTime": "2026-07-07T15:00:00+08:00"}},
        {"StationId": "C0S000", "ObsTime": {}},
    ]
    assert weather_store.rows_from_stations(bad, [], "2026-07-07T15:02:00+08:00") == []


def test_rows_from_stations_insert_roundtrip(tmp_path):
    """站點映射列可直接入庫且冪等。"""
    db_path = tmp_path / "test.sqlite"
    rain = [{
        "StationId": "C0S730",
        "ObsTime": {"DateTime": "2026-07-07T15:00:00+08:00"},
        "RainfallElement": {"Past1hr": {"Precipitation": "3.0"}},
    }]
    rows = weather_store.rows_from_stations(rain, [], "2026-07-07T15:02:00+08:00")
    assert weather_store.insert_observations(rows, db_path=db_path) == 1
    assert weather_store.insert_observations(rows, db_path=db_path) == 0
