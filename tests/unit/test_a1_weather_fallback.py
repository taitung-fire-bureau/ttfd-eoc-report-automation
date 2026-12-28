"""TDD 測試：A1 節點的 CWA 即時失敗 → 自動備援三態（DEVLOG-059）

與 `tests/unit/test_a1_agent.py` 的分工：那裡驗的是 primitives 與 EvidenceRecord 的
單元行為（不呼叫節點）；這裡刻意**不** stub `weather_fallback.load_fallback`，
只 stub CWA 的 HTTP 接縫，讓政策判定與 sqlite 讀取真的跑一遍——
否則「備援有沒有接上正式流程」這件事本身就沒有被測到。

執行：pytest tests/unit/test_a1_weather_fallback.py -v
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from backend.isa.primitives import now_taipei
from backend.services import weather_store


# ── Fixtures ────────────────────────────────────────────────

def _rainfall_payload(obs_time):
    return {
        "records": {
            "Station": [
                {
                    "StationId": "C0S66",
                    "StationName": "臺東",
                    "ObsTime": {"DateTime": obs_time.isoformat()},
                    "GeoInfo": {"CountyName": "臺東縣", "TownName": "臺東市"},
                    "RainfallElement": {
                        "Past10Min": {"Precipitation": "2.5"},
                        "Past1hr": {"Precipitation": "8.0"},
                        "Past24hr": {"Precipitation": "40.0"},
                    },
                }
            ]
        }
    }


def _wind_payload(obs_time):
    return {
        "records": {
            "Station": [
                {
                    "StationId": "466990",
                    "StationName": "成功",
                    "ObsTime": {"DateTime": obs_time.isoformat()},
                    "GeoInfo": {"CountyName": "臺東縣", "TownName": "成功鎮"},
                    "WeatherElement": {
                        "WindSpeed": "9.4",
                        "WindDirection": "NE",
                        "GustInfo": {"PeakGustSpeed": "15.2"},
                    },
                }
            ]
        }
    }


def _seed_store(db_file, *, age_minutes):
    """在歷史觀測庫種一筆雨量、一筆風速，模擬氣象排程已累積的備份。"""
    obs = now_taipei() - timedelta(minutes=age_minutes)
    base = {
        "obs_time": obs.isoformat(),
        "rainfall_10min": None,
        "rainfall_1hr": None,
        "rainfall_24hr": None,
        "wind_speed": None,
        "gust_speed": None,
        "wind_direction": None,
        "alert_level": None,
        "source": "CWA_API",
        "collected_at": obs.isoformat(),
    }
    weather_store.insert_observations(
        [
            {
                **base,
                "station_id": "C0S66",
                "station_name": "臺東",
                "township": "臺東市",
                "obs_type": "rainfall",
                "rainfall_10min": 3.0,
                "rainfall_1hr": 11.0,
                "rainfall_24hr": 55.0,
            },
            {
                **base,
                "station_id": "466990",
                "station_name": "成功",
                "township": "成功鎮",
                "obs_type": "wind",
                "wind_speed": 8.1,
                "gust_speed": 14.0,
                "wind_direction": "NE",
            },
        ],
        db_path=db_file,
    )
    return obs


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    """把 A1 的預設 DB 路徑導到 tmp。

    測試絕不可讀寫開發機真實的 `data/eoc.sqlite`——否則備援有沒有料會隨機器而異，
    這條測試就會時綠時紅。
    """
    db_file = tmp_path / "eoc.sqlite"
    monkeypatch.setenv("EOC_SQLITE_PATH", str(db_file))
    monkeypatch.delenv("EOC_CWA_FALLBACK", raising=False)
    monkeypatch.delenv("EOC_WEATHER_FALLBACK_MAX_AGE_MIN", raising=False)
    return db_file


def _run_node(extra_state=None):
    from backend.agents.a1_cwa_agent import a1_cwa_agent

    state = {"run_id": "RUN-TEST-059"}
    state.update(extra_state or {})
    return a1_cwa_agent(state)


# ── 情境 1：API 正常 ────────────────────────────────────────

class TestLiveSuccess:

    def test_uses_primary_and_never_reads_store(self, isolated_db, monkeypatch):
        from backend.agents import a1_cwa_agent as a1

        obs = now_taipei() - timedelta(minutes=3)
        payloads = [_rainfall_payload(obs), _wind_payload(obs)]
        monkeypatch.setattr(a1, "fetch_with_retry", lambda fn, **kw: payloads.pop(0))

        # 把「即時成功時不得碰備援」變成可斷言的事實，而不是靠人眼看程式。
        calls = {"n": 0}
        real_load = a1.weather_fallback.load_fallback

        def counted(*args, **kwargs):
            calls["n"] += 1
            return real_load(*args, **kwargs)

        monkeypatch.setattr(a1.weather_fallback, "load_fallback", counted)

        result = _run_node()

        assert calls["n"] == 0
        assert result["hard_gate_triggered"] is False
        assert len(result["raw_evidence"]) == 2
        assert all(ev["source"]["source_mode"] == "primary" for ev in result["raw_evidence"])
        assert all(ev["source"]["source_system"] == "CWA_API" for ev in result["raw_evidence"])
        assert all("data_freshness" not in ev["content"] for ev in result["raw_evidence"])
        assert "source_degradations" not in result


# ── 情境 2：重試後成功 ──────────────────────────────────────

class TestRetryThenSuccess:

    def test_second_attempt_success_does_not_use_fallback(self, isolated_db, monkeypatch):
        from backend.agents import a1_cwa_agent as a1

        monkeypatch.setattr(a1.settings, "FETCH_WAIT_SECONDS", 0)
        obs = now_taipei() - timedelta(minutes=3)
        attempts = {"n": 0}

        def flaky(resource):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise ConnectionError("timeout")
            if resource == a1.settings.CWA_RAINFALL_RESOURCE:
                return _rainfall_payload(obs)
            return _wind_payload(obs)

        monkeypatch.setattr(a1, "_call_cwa_api", flaky)

        result = _run_node()

        assert attempts["n"] == 3          # 雨量失敗 1 次＋成功 1 次，風速成功 1 次
        assert result["hard_gate_triggered"] is False
        assert len(result["raw_evidence"]) == 2
        assert result["active_errors"] == []
        assert "source_degradations" not in result


# ── 情境 3：API 失敗、備援有效 ──────────────────────────────

class TestFreshBackup:

    def test_injects_fallback_evidence_without_hard_gate(self, isolated_db, monkeypatch):
        from backend.agents import a1_cwa_agent as a1

        obs = _seed_store(isolated_db, age_minutes=45)
        monkeypatch.setattr(a1, "fetch_with_retry", lambda fn, **kw: None)

        result = _run_node()

        assert result["hard_gate_triggered"] is False, "備援命中不得再擋人工"
        assert len(result["raw_evidence"]) == 2
        for ev in result["raw_evidence"]:
            assert ev["source"]["source_mode"] == "fallback"
            assert ev["source"]["source_system"] == "WEATHER_STORE"
            assert ev["source"]["source_locator"] == "weather_observations"
            assert ev["source"]["workflow_run_id"] == "RUN-TEST-059"
            assert ev["source"]["fallback_reason"]
            assert ev["content"]["data_freshness"] == "fallback"
            assert ev["observation_time"][:16] == obs.isoformat()[:16]

    def test_error_codes_record_switch_without_blocking(self, isolated_db, monkeypatch):
        from backend.agents import a1_cwa_agent as a1

        _seed_store(isolated_db, age_minutes=45)
        monkeypatch.setattr(a1, "fetch_with_retry", lambda fn, **kw: None)

        codes = [(e["code"], e["severity"]) for e in _run_node()["active_errors"]]

        assert ("E001", "P3") in codes, "已切備援的 E001 要降為記錄不阻擋"
        assert ("E012", "P3") in codes
        assert not any(code == "E011" for code, _ in codes)

    def test_degradation_records_carry_audit_fields(self, isolated_db, monkeypatch):
        from backend.agents import a1_cwa_agent as a1

        _seed_store(isolated_db, age_minutes=45)
        monkeypatch.setattr(a1, "fetch_with_retry", lambda fn, **kw: None)

        records = _run_node()["source_degradations"]

        assert {r["item"] for r in records} == {"rainfall", "wind"}
        assert all(r["status"] == "fallback_used" for r in records)
        assert all(r["severity"] == "P3" for r in records)
        assert all(r["trigger"] == "source_down" for r in records)
        assert all(r["source_system"] == "WEATHER_STORE" for r in records)
        assert all(r["observation_time"] for r in records)
        assert all(r["age_minutes"] and r["age_minutes"] > 0 for r in records)


# ── 情境 4：API 失敗、備援過期 ──────────────────────────────

class TestExpiredBackup:

    def test_marks_stale_and_hard_gates(self, isolated_db, monkeypatch):
        from backend.agents import a1_cwa_agent as a1

        _seed_store(isolated_db, age_minutes=260)   # > 180 分門檻
        monkeypatch.setattr(a1, "fetch_with_retry", lambda fn, **kw: None)

        result = _run_node()

        assert result["hard_gate_triggered"] is True, "過期備援必須轉人工確認"
        assert len(result["raw_evidence"]) == 2
        for ev in result["raw_evidence"]:
            assert ev["source"]["source_mode"] == "fallback"
            assert ev["content"]["data_freshness"] == "stale"
            assert "stale=true" in ev["source"]["fallback_reason"]

        codes = [(e["code"], e["severity"]) for e in result["active_errors"]]
        assert ("E001", "P1") in codes, "雨量維持原嚴重度"
        assert ("E011", "P2") in codes
        assert not any(code == "E012" for code, _ in codes), "過期備援不得記成成功切換"
        assert all(r["status"] == "fallback_stale" for r in result["source_degradations"])

    def test_threshold_is_configurable(self, isolated_db, monkeypatch):
        """門檻放寬後，同一筆資料就從「過期」變成可用備援。"""
        from backend.agents import a1_cwa_agent as a1

        _seed_store(isolated_db, age_minutes=260)
        monkeypatch.setenv("EOC_WEATHER_FALLBACK_MAX_AGE_MIN", "600")
        monkeypatch.setattr(a1, "fetch_with_retry", lambda fn, **kw: None)

        result = _run_node()

        assert result["hard_gate_triggered"] is False
        assert all(r["status"] == "fallback_used" for r in result["source_degradations"])
        assert all(r["max_age_minutes"] == 600 for r in result["source_degradations"])


# ── 情境 5：即時與備援都失效 ────────────────────────────────

class TestNoSourceAvailable:

    def test_produces_no_evidence_and_no_fabrication(self, isolated_db, monkeypatch):
        from backend.agents import a1_cwa_agent as a1

        monkeypatch.setattr(a1, "fetch_with_retry", lambda fn, **kw: None)

        result = _run_node()

        assert result["raw_evidence"] == [], "沒有資料就是沒有，不得填入任何推估值"
        assert result["hard_gate_triggered"] is True
        codes = [(e["code"], e["severity"]) for e in result["active_errors"]]
        assert ("E001", "P1") in codes
        assert ("E001", "P2") in codes
        assert codes.count(("E011", "P2")) == 2
        assert all(
            r["status"] == "no_source_available" and r["station_count"] == 0
            for r in result["source_degradations"]
        )


# ── 失敗路徑 ────────────────────────────────────────────────

class TestFailurePaths:

    def test_existing_source_degradations_are_preserved(self, isolated_db, monkeypatch):
        """`source_degradations` 沒有 reducer，直接回傳會洗掉 EMIC 先寫的那筆。"""
        from backend.agents import a1_cwa_agent as a1

        monkeypatch.setattr(a1, "fetch_with_retry", lambda fn, **kw: None)
        prior = {
            "item": "equipment_dispatch",
            "trigger": "missing",
            "status": "no_source_available",
        }

        result = _run_node({"source_degradations": [prior]})

        assert prior in result["source_degradations"]
        assert len(result["source_degradations"]) == 3   # EMIC 1 ＋ 雨量／風速各 1

    def test_flag_off_restores_legacy_hard_gate_behaviour(self, isolated_db, monkeypatch):
        from backend.agents import a1_cwa_agent as a1

        _seed_store(isolated_db, age_minutes=10)   # 有新鮮備援，但旗標關閉
        monkeypatch.setenv("EOC_CWA_FALLBACK", "off")
        monkeypatch.setattr(a1, "fetch_with_retry", lambda fn, **kw: None)

        result = _run_node()

        assert result["raw_evidence"] == []
        assert result["hard_gate_triggered"] is True

    def test_store_read_error_does_not_break_the_node(self, isolated_db, monkeypatch):
        """備援機制本身壞掉，A1 仍要正常結束並轉人工，不得往外拋。"""
        from backend.agents import a1_cwa_agent as a1

        monkeypatch.setattr(a1, "fetch_with_retry", lambda fn, **kw: None)

        def boom(*args, **kwargs):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(weather_store, "latest_per_station", boom)

        result = _run_node()

        assert result["raw_evidence"] == []
        assert result["hard_gate_triggered"] is True
        assert all(
            r["status"] == "no_source_available" for r in result["source_degradations"]
        )
        assert any("讀取失敗" in e["description"] or "無可用備援" in e["description"]
                   for e in result["active_errors"])

    def test_live_success_writes_backup_for_next_time(self, isolated_db, monkeypatch):
        """備援旗標開啟時，即時成功必須入庫——存了下次才有得退。"""
        from backend.agents import a1_cwa_agent as a1

        obs = now_taipei() - timedelta(minutes=3)
        payloads = [_rainfall_payload(obs), _wind_payload(obs)]
        monkeypatch.setattr(a1, "fetch_with_retry", lambda fn, **kw: payloads.pop(0))
        monkeypatch.delenv("EOC_WEATHER_DB", raising=False)   # 預設 off 也要寫

        _run_node()

        assert len(weather_store.latest_per_station("rainfall", db_path=isolated_db)) == 1
        assert len(weather_store.latest_per_station("wind", db_path=isolated_db)) == 1
