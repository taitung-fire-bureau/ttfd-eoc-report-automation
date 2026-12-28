"""run_pipeline 的看板時效警告落帳測試（_record_board_alarm_if_needed）。

1150711 拍板：開設閘門判閉不擋合併，改「首頁提醒＋異常記 log」。
帳本部分：EOC_RUN_LEDGER=on 且 enrich meta 有 warning 才寫 run_alarms；
寫入失敗不得擋產報。record_alarm 全 monkeypatch，不碰 sqlite。
"""
from __future__ import annotations

import backend.scripts.run_pipeline as rp
from backend.services import report_store

_META = {
    "sourceUsed": "db",
    "event": "測試颱風",
    "seq": 3,
    "reason": None,
    "eocOpen": False,
    "latestReportAt": "2026-07-10T22:28:32+08:00",
    "warning": "應變中心開設狀態未確認（看板最新報次：2026-07-10T22:28:32+08:00）；已照常合併看板資料，請確認資料時效",
}

_SOURCE = {
    "source_system": "MANUAL",
    "source_mode": "manual",
    "source_locator": "人工輸入表單",
    "source_field": "evacuation_count",
    "source_record_id": "MANUAL-001",
    "observation_time": "2026-08-26T09:00:00+08:00",
    "fetched_at": "2026-08-26T09:01:00+08:00",
    "fallback_reason": None,
    "workflow_run_id": "RUN-SOURCE-LEDGER",
}


def _capture_record_alarm(monkeypatch):
    calls: list[dict] = []

    def _fake(run_id, step_name, alarm_type, **kwargs):
        calls.append({"run_id": run_id, "step_name": step_name,
                      "alarm_type": alarm_type, **kwargs})
        return 1

    monkeypatch.setattr(report_store, "record_alarm", _fake)
    return calls


def test_no_warning_records_nothing(monkeypatch):
    monkeypatch.setenv("EOC_RUN_LEDGER", "on")
    calls = _capture_record_alarm(monkeypatch)
    rp._record_board_alarm_if_needed("RUN-1", {**_META, "warning": None})
    assert calls == []


def test_ledger_off_records_nothing(monkeypatch):
    monkeypatch.delenv("EOC_RUN_LEDGER", raising=False)  # 預設 off
    calls = _capture_record_alarm(monkeypatch)
    rp._record_board_alarm_if_needed("RUN-1", dict(_META))
    assert calls == []


def test_ledger_on_records_board_stale_merge(monkeypatch):
    monkeypatch.setenv("EOC_RUN_LEDGER", "on")
    calls = _capture_record_alarm(monkeypatch)
    rp._record_board_alarm_if_needed("RUN-1", dict(_META))
    assert len(calls) == 1
    call = calls[0]
    assert call["run_id"] == "RUN-1"
    assert call["step_name"] == "Board"
    assert call["alarm_type"] == "board_stale_merge"
    assert call["severity"] == "P3"
    assert "應變中心開設狀態未確認" in call["detail"]
    assert "event=測試颱風" in call["detail"]
    assert "seq=3" in call["detail"]


def test_record_failure_swallowed(monkeypatch, capsys):
    monkeypatch.setenv("EOC_RUN_LEDGER", "on")

    def _boom(*a, **k):
        raise RuntimeError("db locked")

    monkeypatch.setattr(report_store, "record_alarm", _boom)
    rp._record_board_alarm_if_needed("RUN-1", dict(_META))  # 不得 raise
    assert "落帳失敗" in capsys.readouterr().err


def test_source_summary_uses_existing_ledger_flag(monkeypatch):
    monkeypatch.setenv("EOC_RUN_LEDGER", "on")
    calls = []
    monkeypatch.setattr(
        report_store,
        "record_step",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    rp._record_sources_if_enabled(
        "RUN-SOURCE-LEDGER", {"report_sources": [_SOURCE]}
    )

    assert calls[0][0] == ("RUN-SOURCE-LEDGER", "source_provenance")
    assert calls[0][1]["payload"]["source_count"] == 1
    assert calls[0][1]["payload"]["source_modes"] == {"manual": 1}


def test_source_summary_ledger_off_writes_nothing(monkeypatch):
    monkeypatch.delenv("EOC_RUN_LEDGER", raising=False)
    monkeypatch.setattr(
        report_store,
        "record_step",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("不應寫帳本")),
    )

    rp._record_sources_if_enabled("RUN-SOURCE-LEDGER", {"report_sources": [_SOURCE]})


def test_actual_source_usage_writes_full_descriptor_to_run_steps(monkeypatch):
    monkeypatch.setenv("EOC_RUN_LEDGER", "on")
    calls = []
    monkeypatch.setattr(
        report_store,
        "record_step",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    usage = {"item": "equipment_dispatch", "usage": "report", "source": _SOURCE}

    rp._record_source_usage_if_enabled(
        "RUN-SOURCE-LEDGER", {"source_usage_records": [usage]}
    )

    assert calls[0][0] == (
        "RUN-SOURCE-LEDGER", "source_usage:equipment_dispatch:1"
    )
    assert calls[0][1]["payload"]["source"] == _SOURCE


def test_source_conflict_uses_existing_alarm_extractor(monkeypatch):
    monkeypatch.setenv("EOC_RUN_LEDGER", "on")
    calls = []
    monkeypatch.setattr(
        report_store,
        "record_state_alarms",
        lambda *args, **kwargs: calls.append((args, kwargs)) or 1,
    )
    conflict = {
        "topic": "equipment_dispatch",
        "requires_human_review": True,
        "severity": "P2",
    }

    rp._record_source_alarms_if_enabled(
        "RUN-SOURCE-LEDGER", {"source_conflicts": [conflict]}
    )

    assert calls[0][0][0:2] == ("RUN-SOURCE-LEDGER", "Board source policy")
    assert calls[0][0][2]["source_conflicts"] == [conflict]
    # 降級鍵一律同時送出（DEVLOG-058），沒有降級時為空 list 而非缺鍵
    assert calls[0][0][2]["source_degradations"] == []


def test_source_degradation_goes_through_same_alarm_extractor(monkeypatch):
    """兩來源皆失效必須與衝突走同一條落帳路徑（E011）。"""
    monkeypatch.setenv("EOC_RUN_LEDGER", "on")
    calls = []
    monkeypatch.setattr(
        report_store,
        "record_state_alarms",
        lambda *args, **kwargs: calls.append((args, kwargs)) or 1,
    )
    degradation = {
        "item": "equipment_dispatch",
        "trigger": "missing",
        "status": "no_source_available",
        "warning": "柒章將全 0",
    }

    rp._record_source_alarms_if_enabled(
        "RUN-SOURCE-DEGRADED", {"source_degradations": [degradation]}
    )

    assert calls[0][0][2]["source_degradations"] == [degradation]


def test_source_alarms_not_recorded_when_ledger_off(monkeypatch):
    """EOC_RUN_LEDGER 預設 off：零變更契約，連呼叫都不發生。"""
    monkeypatch.delenv("EOC_RUN_LEDGER", raising=False)
    calls = []
    monkeypatch.setattr(
        report_store,
        "record_state_alarms",
        lambda *args, **kwargs: calls.append((args, kwargs)) or 1,
    )

    rp._record_source_alarms_if_enabled(
        "RUN-OFF", {"source_degradations": [{"item": "equipment_dispatch"}]}
    )

    assert calls == []


class TestSeedWeatherDegradations:
    """氣象備援還原成 source_degradations（DEVLOG-059 補強；差距表 C32）。

    本路徑（dashboard 產報）的備援判定在 Node 端，降級事件原本止於畫面 badge。
    這組測試守住兩件事：①有備援就要落帳 ②不得洗掉 EMIC 已寫入的那筆。
    """

    _EMIC_EXISTING = {
        "item": "equipment_dispatch",
        "trigger": "empty_value",
        "status": "fallback_used",
        "severity": "P3",
        "source_system": "EMIC_A3",
    }

    def _data(self, a1_status):
        return {
            "rainfall": [{"name": "臺東", "town": "臺東市", "hr1": 1.0}],
            "wind": [],
            "dataStatus": {"a1": a1_status},
        }

    def test_live_leaves_state_untouched(self):
        state = {}
        records = rp._seed_weather_degradations(
            state, self._data({"rainfall": {"status": "ok"}, "wind": {"status": "ok"}})
        )
        assert records == []
        assert "source_degradations" not in state

    def test_fallback_seeds_record(self):
        state = {}
        rp._seed_weather_degradations(state, self._data({
            "rainfall": {"status": "fallback", "obsTime": "2026-08-28T09:00:00+08:00",
                         "ageMinutes": 45.0, "maxAgeMinutes": 180},
            "wind": {"status": "ok"},
        }))
        assert len(state["source_degradations"]) == 1
        assert state["source_degradations"][0]["status"] == "fallback_used"

    def test_merges_instead_of_overwriting_existing(self):
        """pipeline_board_enrich 的 EMIC 那筆不得被洗掉（同 A1 那個坑）。"""
        state = {"source_degradations": [dict(self._EMIC_EXISTING)]}
        rp._seed_weather_degradations(state, self._data({
            "rainfall": {"status": "unavailable"},
            "wind": {"status": "ok"},
        }))
        systems = [d["source_system"] for d in state["source_degradations"]]
        assert "EMIC_A3" in systems
        assert "WEATHER_STORE" in systems

    def test_seeded_records_land_in_ledger(self, monkeypatch):
        """端到端：還原 → _record_source_alarms_if_enabled → run_alarms 落 E012。"""
        calls = _capture_record_alarm(monkeypatch)
        monkeypatch.setenv("EOC_RUN_LEDGER", "on")

        state = {}
        rp._seed_weather_degradations(state, self._data({
            "rainfall": {"status": "fallback", "obsTime": "2026-08-28T09:00:00+08:00",
                         "ageMinutes": 45.0, "maxAgeMinutes": 180},
            "wind": {"status": "unavailable"},
        }))
        rp._record_source_alarms_if_enabled("RUN-WEATHER-FALLBACK", state)

        by_type = {c["alarm_type"]: c for c in calls}
        assert by_type["source_fallback"]["code"] == "E012"
        assert by_type["source_degradation"]["code"] == "E011"

    def test_run_pipeline_actually_calls_the_seed(self, monkeypatch):
        """守住正式接線本身：把 run_pipeline 裡那一行呼叫刪掉，這條必須紅。

        外部程式審查（2026-08-28）實測出的漏洞：上面幾條只測 helper 本體，
        把 `run_pipeline()` 內的 `_seed_weather_degradations(state, data)` 整行刪掉，
        87 項測試仍全綠——helper 變成死碼也沒人報警。抽出 helper 是為了可測，
        但「呼叫端有沒有真的呼叫」才是使用者拿得到功能的那一段。

        作法刻意輕量：`sourceDegradations` 在 Board 階段就寫進 result（run_pipeline.py:236），
        早於 Format Gate 的提早返回，所以讓 gate 判 FAIL 即可驗證接線，
        完全不必碰 Ollama（A5／Agent B 都走不到）。
        """
        import backend.agents.a3_anomaly_auditor as a3_mod
        import backend.agents.a4_context_manager as a4_mod
        import backend.agents.format_validation_gate as gate_mod
        import backend.services.pipeline_board_enrich as enrich_mod

        monkeypatch.setattr(a3_mod, "a3_anomaly_auditor", lambda state: {})
        monkeypatch.setattr(a4_mod, "a4_context_manager", lambda state: {})
        monkeypatch.setattr(enrich_mod, "enrich_state_from_board", lambda state: {})
        monkeypatch.setattr(
            gate_mod,
            "format_validation_gate",
            lambda state: {
                "format_gate_passed": False,
                "format_gate_verdict": "FAIL",
                "format_gate_failures": [],
            },
        )

        result = rp.run_pipeline({"data": self._data({
            "rainfall": {"status": "fallback", "obsTime": "2026-08-28T09:00:00+08:00",
                         "ageMinutes": 45.0, "maxAgeMinutes": 180},
            "wind": {"status": "unavailable"},
        })})

        assert result["stoppedAt"] == "format_gate"
        by_item = {d["item"]: d for d in result["sourceDegradations"]}
        assert by_item["rainfall"]["status"] == "fallback_used"
        assert by_item["wind"]["status"] == "no_source_available"
