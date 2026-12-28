"""
TDD：dashboard data → raw_evidence 轉換（Phase 3）。
對應：backend/services/dashboard_payload.py
執行：pytest tests/unit/test_dashboard_payload.py -v
"""
import logging
from datetime import datetime, timedelta, timezone

from backend.services.dashboard_payload import (
    dashboard_data_to_raw_evidence,
    weather_degradations_from_data_status,
)


TZ = timezone(timedelta(hours=8))

SAMPLE_DATA = {
    "rainfall": [
        {
            "name": "卑南測站", "town": "臺東市",
            "hr1": 8.2, "hr3": 42.5, "hr24": 126.0,
            "_source": {"stationId": "C0Z200", "obsTime": "2026-05-26T09:00:00+08:00"},
        },
        {"name": "鹿野測站", "town": "鹿野鄉", "hr1": "-", "hr3": 18.3, "hr24": 88.6},
    ],
    "wind": [
        {
            "name": "臺東測站", "town": "臺東市",
            "windSpeed": 12.5, "windDir": 270, "gust": 18.6,
            "_source": {"stationId": "467660"},
        },
    ],
    "disasters": [
        {"category": "土石流", "content": "台9線350K雙向中斷", "department": "卑南鄉公所",
         "timestamp": "2026-05-26 09:05:00"},
    ],
}


class TestConvert:

    def test_counts_one_evidence_per_source_row(self):
        evidence = dashboard_data_to_raw_evidence(SAMPLE_DATA)
        # 2 雨量 + 1 風速 + 1 災情 = 4
        assert len(evidence) == 4

    def test_source_types_assigned(self):
        evidence = dashboard_data_to_raw_evidence(SAMPLE_DATA)
        types = [e["source_type"] for e in evidence]
        assert types.count("CWA_API") == 3       # 雨量 2 + 風速 1
        assert types.count("Fire_Dept_Scraper") == 1

    def test_required_fields_present(self):
        # Format Gate 要求的欄位都要在
        evidence = dashboard_data_to_raw_evidence(SAMPLE_DATA)
        for ev in evidence:
            for f in ["evidence_id", "source_type", "observation_time", "content_summary"]:
                assert ev.get(f), f"{ev['evidence_id']} 缺 {f}"

    def test_evidence_ids_unique(self):
        evidence = dashboard_data_to_raw_evidence(SAMPLE_DATA)
        ids = [e["evidence_id"] for e in evidence]
        assert len(ids) == len(set(ids))

    def test_rainfall_10min_is_none_not_fabricated(self):
        # 首頁無 10 分鐘資料 → 不假造
        evidence = dashboard_data_to_raw_evidence(SAMPLE_DATA)
        rain = [e for e in evidence if "rainfall_1hr" in e["content"]]
        assert rain
        assert all(e["content"]["rainfall_10min"] is None for e in rain)
        assert rain[0]["content"]["rainfall_1hr"] == 8.2

    def test_dash_value_becomes_none(self):
        # 第二筆雨量 hr1 = "-" → None
        evidence = dashboard_data_to_raw_evidence(SAMPLE_DATA)
        luye = next(e for e in evidence if e["content"].get("station_name") == "鹿野測站")
        assert luye["content"]["rainfall_1hr"] is None
        assert luye["content"]["rainfall_24hr"] == 88.6

    def test_wind_speed_maps_for_d_state(self):
        # wind_speed + station_id 要在，d_state extractor 才抓得到
        evidence = dashboard_data_to_raw_evidence(SAMPLE_DATA)
        wind = next(e for e in evidence if e["content"].get("wind_speed") is not None)
        assert wind["content"]["wind_speed"] == 12.5
        assert wind["content"]["station_id"] == "467660"

    def test_disaster_summary_includes_category_and_dept(self):
        evidence = dashboard_data_to_raw_evidence(SAMPLE_DATA)
        fire = next(e for e in evidence if e["source_type"] == "Fire_Dept_Scraper")
        assert "土石流" in fire["content_summary"]
        assert "卑南鄉公所" in fire["content_summary"]

    def test_empty_data_returns_empty_list(self):
        assert dashboard_data_to_raw_evidence({}) == []
        assert dashboard_data_to_raw_evidence({"rainfall": [], "wind": [], "disasters": []}) == []

    def test_observation_time_uses_source_obs_time(self):
        evidence = dashboard_data_to_raw_evidence(SAMPLE_DATA)
        assert evidence[0]["observation_time"] == "2026-05-26T09:00:00+08:00"


class TestSourceDescriptor:

    def test_workflow_run_id_is_preserved(self):
        evidence = dashboard_data_to_raw_evidence(
            SAMPLE_DATA,
            workflow_run_id="RUN-DASHBOARD-001",
        )

        assert all(
            item["source"]["workflow_run_id"] == "RUN-DASHBOARD-001"
            for item in evidence
        )

    def test_fallback_label_sets_mode_reason_and_real_data_lag(self):
        data = {
            "rainfall": [{
                "name": "卑南測站",
                "town": "臺東市",
                "hr1": 8.2,
                "hr3": 42.5,
                "hr24": 126.0,
                "_source": {
                    "label": "[mock fallback] local rainfall sample",
                    "sourceMode": "fallback",
                    "fallbackReason": "CWA API 不可用，改用本機示範資料",
                    "fetchedAt": "2026-05-26T09:05:00+08:00",
                    "obsTime": "2026-05-26T09:00:00+08:00",
                    "stationId": "C0Z200",
                    "endpoint": "dashboard/pages/api/data-mock.js",
                },
            }],
        }
        collection_time = datetime(2026, 5, 26, 10, 0, tzinfo=TZ)

        evidence = dashboard_data_to_raw_evidence(data, collection_time=collection_time)
        item = evidence[0]
        source = item["source"]

        assert source["source_mode"] == "fallback"
        assert source["fallback_reason"] == "CWA API 不可用，改用本機示範資料"
        assert source["fetched_at"] == "2026-05-26T09:05:00+08:00"
        assert source["observation_time"] == "2026-05-26T09:00:00+08:00"
        lag = datetime.fromisoformat(item["collection_time"]) - datetime.fromisoformat(
            item["observation_time"]
        )
        assert lag.total_seconds() / 60 == 60

    def test_missing_source_fields_warn_and_fall_back_to_collection_time(self, caplog):
        caplog.set_level(logging.WARNING)
        collection_time = datetime(2026, 5, 26, 10, 0, tzinfo=TZ)
        data = {"wind": [{"name": "臺東測站", "windSpeed": 12.5}]}

        evidence = dashboard_data_to_raw_evidence(data, collection_time=collection_time)

        assert evidence[0]["observation_time"] == collection_time.isoformat()
        assert evidence[0]["source"]["fetched_at"] == collection_time.isoformat()
        assert "_source.obsTime 缺漏" in caplog.text
        assert "_source.fetchedAt 缺漏" in caplog.text


class TestWeatherFallbackPropagation:
    """路徑乙（dashboard 產報）的氣象備援傳遞（DEVLOG-059 補強）。

    路徑甲由 A1 直接產生 `data_freshness` / `WEATHER_STORE` / `source_degradations`；
    路徑乙的備援判定在 Node 端（/api/data），這三項原本都沒過得了 Python 邊界。
    路徑乙**沒有 Hard Gate**（run_pipeline 會清 hard_gate_triggered 續跑），
    所以正文警語是過期備援唯一會被承辦人看見的警示，這組測試守著它。
    """

    FALLBACK_SOURCE = {
        "stationId": "C0S660",
        "obsTime": "2026-08-28T09:00:00+08:00",
        "sourceSystem": "WEATHER_STORE",
        "sourceMode": "fallback",
        "sourceLocator": "weather_observations",
        "freshness": "fallback",
        "fallbackReason": "trigger=source_down; item=rainfall",
    }

    def _fallback_data(self, freshness="fallback"):
        src = dict(self.FALLBACK_SOURCE, freshness=freshness)
        return {
            "rainfall": [
                {"name": "臺東", "town": "臺東市", "hr1": 12.0, "hr3": 30.0,
                 "hr24": 88.0, "_source": src},
            ],
            "wind": [],
            "disasters": [],
        }

    def test_fallback_marks_data_freshness_in_content(self):
        evidence = dashboard_data_to_raw_evidence(self._fallback_data())
        assert evidence[0]["content"]["data_freshness"] == "fallback"

    def test_stale_marks_data_freshness_in_content(self):
        evidence = dashboard_data_to_raw_evidence(self._fallback_data("stale"))
        assert evidence[0]["content"]["data_freshness"] == "stale"

    def test_live_content_untouched(self):
        """即時資料一個鍵都不加——content 是 SHA-256 的輸入，不得漂移。"""
        evidence = dashboard_data_to_raw_evidence(SAMPLE_DATA)
        for ev in evidence:
            assert "data_freshness" not in ev["content"]

    def test_fallback_source_system_is_weather_store(self):
        """原本硬寫 CWA_API，會與 locator=weather_observations 自相矛盾。"""
        evidence = dashboard_data_to_raw_evidence(self._fallback_data())
        source = evidence[0]["source"]
        assert source["source_system"] == "WEATHER_STORE"
        assert source["source_mode"] == "fallback"
        assert source["source_locator"] == "weather_observations"

    def test_live_source_system_still_cwa(self):
        evidence = dashboard_data_to_raw_evidence(SAMPLE_DATA)
        cwa = [e for e in evidence if e["source_type"] == "CWA_API"]
        assert all(e["source"]["source_system"] == "CWA_API" for e in cwa)

    def test_unknown_source_system_falls_back_to_registry_primary(self):
        """registry 不認得的值不採信，退回主來源，不讓前端亂填灌進九欄。"""
        data = self._fallback_data()
        data["rainfall"][0]["_source"] = dict(
            self.FALLBACK_SOURCE, sourceSystem="NOT_A_REAL_SYSTEM"
        )
        evidence = dashboard_data_to_raw_evidence(data)
        assert evidence[0]["source"]["source_system"] == "CWA_API"

    def test_body_notice_reaches_report_composer(self):
        """端到端：路徑乙的備援資料要能讓參章長出新鮮度警語。"""
        from backend.services import report_composer

        evidence = dashboard_data_to_raw_evidence(self._fallback_data("stale"))
        rainfall, _wind, _disasters = report_composer._split_evidence(evidence)
        notice = report_composer._weather_freshness_notice(rainfall)
        assert notice is not None
        assert "過期備援" in notice
        assert "非本報時點即時觀測值" in notice


class TestWeatherDegradationsFromDataStatus:
    """dataStatus.a1 → source_degradations（差距表 C32：備援切換可稽核）。"""

    def _data(self, a1_status):
        return {
            "rainfall": [{"name": "臺東", "town": "臺東市", "hr1": 1.0}],
            "wind": [],
            "dataStatus": {"a1": a1_status},
        }

    def test_live_produces_no_records(self):
        data = self._data({"rainfall": {"status": "ok"}, "wind": {"status": "ok"}})
        assert weather_degradations_from_data_status(data) == []

    def test_missing_data_status_produces_no_records(self):
        assert weather_degradations_from_data_status({"rainfall": []}) == []
        assert weather_degradations_from_data_status({}) == []

    def test_fallback_records_p3_fallback_used(self):
        data = self._data({
            "rainfall": {
                "status": "fallback", "freshness": "fallback",
                "obsTime": "2026-08-28T09:00:00+08:00",
                "ageMinutes": 45.0, "maxAgeMinutes": 180,
            },
            "wind": {"status": "ok"},
        })
        records = weather_degradations_from_data_status(data)

        assert len(records) == 1
        rec = records[0]
        assert rec["item"] == "rainfall"
        assert rec["status"] == "fallback_used"
        assert rec["severity"] == "P3"
        assert rec["source_system"] == "WEATHER_STORE"
        assert rec["observation_time"] == "2026-08-28T09:00:00+08:00"
        assert rec["age_minutes"] == 45.0
        assert rec["max_age_minutes"] == 180
        assert "已自動改用歷史觀測庫備援" in rec["warning"]

    def test_stale_and_unavailable_record_p2(self):
        data = self._data({
            "rainfall": {"status": "stale", "obsTime": "2026-08-28T01:00:00+08:00",
                         "ageMinutes": 600.0, "maxAgeMinutes": 180},
            "wind": {"status": "unavailable"},
        })
        records = weather_degradations_from_data_status(data)

        by_item = {r["item"]: r for r in records}
        assert by_item["rainfall"]["status"] == "fallback_stale"
        assert by_item["rainfall"]["severity"] == "P2"
        assert by_item["wind"]["status"] == "no_source_available"
        assert by_item["wind"]["severity"] == "P2"

    def test_records_are_ledger_ready(self):
        """欄位形狀必須能被 report_store._extract_alarms 直接吃成 E012／E011。"""
        from backend.services import report_store

        data = self._data({
            "rainfall": {"status": "fallback", "obsTime": "2026-08-28T09:00:00+08:00",
                         "ageMinutes": 45.0, "maxAgeMinutes": 180},
            "wind": {"status": "unavailable"},
        })
        records = weather_degradations_from_data_status(data)
        alarms = report_store._extract_alarms(
            "Board source policy", {"source_degradations": records}
        )

        codes = {a["alarm_type"]: a for a in alarms}
        assert codes["source_fallback"]["code"] == "E012"
        assert codes["source_fallback"]["severity"] == "P3"
        assert codes["source_degradation"]["code"] == "E011"
        assert codes["source_degradation"]["severity"] == "P2"
