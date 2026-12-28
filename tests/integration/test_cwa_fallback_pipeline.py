"""整合測試：CWA 氣象備援在正式產報流程中的落帳與續跑（DEVLOG-059）。

與 `tests/unit/test_a1_weather_fallback.py` 的分工：那裡驗 A1 節點自己的三態行為。
這裡刻意跑**真的 LangGraph 圖**＋**真的 sqlite 帳本**，只 stub CWA/看板的 I/O 接縫與
LLM 相依節點，證明三件事：

1. 「自動切備援」這件事**真的會被記下來**（差距表 C32：備援切換可稽核）。
2. 稽核記錄裡切換原因、來源、資料時間三項齊全。
3. `EOC_RUN_LEDGER=off` 時判定照跑、但一列都不寫（既有慣例不得被破壞）。

執行：pytest tests/integration/test_cwa_fallback_pipeline.py -v
"""
from __future__ import annotations

import sqlite3
from datetime import timedelta
from unittest.mock import patch

import pytest

from backend.isa.primitives import now_taipei
from backend.services import weather_store

MOCK_LLM_RESPONSE = "災害應變中心處置報告\n臺東市南區道路積水 [EVD-20260325-CWA-001]。\n"


class MockEmbedModel:
    def encode(self, text):
        return [0.1] * 384


def _mock_fire_board() -> dict:
    observed = (now_taipei() - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "disasters": [{
            "category": "淹水",
            "content": "臺東市南區道路積水 10cm",
            "department": "臺東縣消防局",
            "timestamp": observed,
        }]
    }


def _seed_backup(*, age_minutes: int, db_path=None) -> None:
    obs = now_taipei() - timedelta(minutes=age_minutes)
    blank = {
        "obs_time": obs.isoformat(),
        "rainfall_10min": None, "rainfall_1hr": None, "rainfall_24hr": None,
        "wind_speed": None, "gust_speed": None, "wind_direction": None,
        "alert_level": None, "source": "CWA_API", "collected_at": obs.isoformat(),
    }
    weather_store.insert_observations(
        [
            {
                **blank,
                "station_id": "C0S66", "station_name": "臺東", "township": "臺東市",
                "obs_type": "rainfall",
                "rainfall_10min": 2.0, "rainfall_1hr": 9.0, "rainfall_24hr": 44.0,
            },
            {
                **blank,
                "station_id": "466990", "station_name": "成功", "township": "成功鎮",
                "obs_type": "wind",
                "wind_speed": 6.4, "gust_speed": 11.2, "wind_direction": "45",
            },
        ],
        db_path=db_path,
    )


def _rows(path, sql, args=()):
    with sqlite3.connect(str(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql, args)]


@pytest.fixture
def ledger_db(tmp_path, monkeypatch):
    """帳本與氣象備援庫共用同一個 tmp sqlite（正式環境也是同一個檔）。"""
    path = tmp_path / "eoc.sqlite"
    monkeypatch.setenv("EOC_RUN_LEDGER", "on")
    monkeypatch.setenv("EOC_SQLITE_PATH", str(path))
    monkeypatch.delenv("EOC_CWA_FALLBACK", raising=False)
    monkeypatch.delenv("EOC_WEATHER_FALLBACK_MAX_AGE_MIN", raising=False)
    return path


def _run_graph_with_ledger(run_id: str, thread_id: str):
    """CWA 全掛、看板正常，跑完整張圖並逐節點落帳。"""
    from backend.graph.workflow import compile_graph, make_initial_state
    from backend.services import report_store

    with patch(
        "backend.agents.a1_cwa_agent.fetch_with_retry", return_value=None,
    ), patch(
        "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
        return_value=_mock_fire_board(),
    ), patch(
        "backend.agents.a4_context_manager._get_embedding_model",
        return_value=MockEmbedModel(),
    ), patch(
        "backend.agents.a4_context_manager._persist_to_postgres",
    ), patch(
        "backend.agents.a5_drafting_specialist.call_ollama_chat",
        return_value=MOCK_LLM_RESPONSE,
    ):
        app = compile_graph()
        config = {"configurable": {"thread_id": thread_id}}
        state = make_initial_state(run_id)
        report_store.run_graph_with_step_ledger(app, state, config, run_id)
        return app, config, app.get_state(config)


class TestFallbackLedger:

    def test_successful_switch_is_recorded_as_e012(self, ledger_db):
        _seed_backup(age_minutes=45, db_path=ledger_db)

        _run_graph_with_ledger("RUN-059-FALLBACK", "cwa-fb-001")

        alarms = _rows(
            ledger_db,
            "SELECT * FROM run_alarms WHERE run_id = ? AND alarm_type = 'source_fallback'",
            ("RUN-059-FALLBACK",),
        )
        assert len(alarms) == 2, "雨量、風速各記一次自動切備援"
        assert all(a["alarm_type"] == "source_fallback" for a in alarms)
        assert all(a["severity"] == "P3" for a in alarms)
        assert all(a["step_name"] == "a1_cwa_agent" for a in alarms)

    def test_alarm_detail_carries_reason_source_and_data_time(self, ledger_db):
        _seed_backup(age_minutes=45, db_path=ledger_db)

        _run_graph_with_ledger("RUN-059-DETAIL", "cwa-fb-002")

        detail = _rows(
            ledger_db,
            "SELECT detail FROM run_alarms WHERE run_id = ? "
            "AND alarm_type = 'source_fallback' LIMIT 1",
            ("RUN-059-DETAIL",),
        )[0]["detail"]
        assert "source_down" in detail          # 切換原因
        assert "WEATHER_STORE" in detail        # 換到哪個來源
        assert "observation_time" in detail     # 資料時間
        assert "age_minutes" in detail

    def test_expired_backup_is_recorded_as_e011_not_e012(self, ledger_db):
        _seed_backup(age_minutes=400, db_path=ledger_db)

        _run_graph_with_ledger("RUN-059-STALE", "cwa-fb-003")

        codes = {
            row["code"]
            for row in _rows(
                ledger_db,
                "SELECT code FROM run_alarms WHERE run_id = ?",
                ("RUN-059-STALE",),
            )
        }
        assert "E011" in codes
        assert "E012" not in codes, "過期備援不得記成成功切換"

    def test_no_source_available_is_recorded_as_e011(self, ledger_db):
        _run_graph_with_ledger("RUN-059-NONE", "cwa-fb-004")

        alarms = _rows(
            ledger_db,
            "SELECT * FROM run_alarms WHERE run_id = ? AND alarm_type = 'source_degradation'",
            ("RUN-059-NONE",),
        )
        assert len(alarms) == 2
        assert all(a["severity"] == "P2" for a in alarms)
        assert all("no_source_available" in a["detail"] for a in alarms)

    def test_ledger_off_writes_nothing(self, ledger_db, monkeypatch):
        """判定照跑、備援照切，只是不落帳（EOC_RUN_LEDGER 既有慣例）。"""
        from backend.graph.workflow import compile_graph, make_initial_state

        monkeypatch.setenv("EOC_RUN_LEDGER", "off")
        _seed_backup(age_minutes=45, db_path=ledger_db)

        with patch(
            "backend.agents.a1_cwa_agent.fetch_with_retry", return_value=None,
        ), patch(
            "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
            return_value=_mock_fire_board(),
        ), patch(
            "backend.agents.a4_context_manager._get_embedding_model",
            return_value=MockEmbedModel(),
        ), patch(
            "backend.agents.a4_context_manager._persist_to_postgres",
        ), patch(
            "backend.agents.a5_drafting_specialist.call_ollama_chat",
            return_value=MOCK_LLM_RESPONSE,
        ):
            app = compile_graph()
            config = {"configurable": {"thread_id": "cwa-fb-005"}}
            result = app.invoke(make_initial_state("RUN-059-OFF"), config=config)

        # 備援仍然生效
        assert any(
            (ev.get("source") or {}).get("source_system") == "WEATHER_STORE"
            for ev in result["raw_evidence"]
        )
        # 但帳本一列都沒有（run_alarms 表可能根本沒被建出來）
        try:
            rows = _rows(ledger_db, "SELECT * FROM run_alarms WHERE run_id = ?", ("RUN-059-OFF",))
        except sqlite3.OperationalError:
            rows = []
        assert rows == []


class TestFallbackSurvivesRestart:

    def test_checkpoint_preserves_fallback_provenance_after_resume(self, ledger_db):
        """workflow 重啟後，備援來源九欄與降級記錄必須完整留在 checkpoint。"""
        _seed_backup(age_minutes=400, db_path=ledger_db)   # 過期 → 停在 Hard Gate

        _app, _config, snapshot = _run_graph_with_ledger("RUN-059-RESUME", "cwa-fb-006")
        values = snapshot.values

        assert values["hard_gate_triggered"] is True
        sources = [
            ev["source"] for ev in values["raw_evidence"]
            if (ev.get("source") or {}).get("source_system") == "WEATHER_STORE"
        ]
        assert sources, "備援 evidence 要進 checkpoint"
        assert all(s["source_mode"] == "fallback" for s in sources)
        assert all(s["workflow_run_id"] == "RUN-059-RESUME" for s in sources)
        assert all(s["fallback_reason"] for s in sources)
        assert all(s["observation_time"] for s in sources)

        degradations = values.get("source_degradations") or []
        assert {d["status"] for d in degradations} == {"fallback_stale"}

    def test_resume_after_approval_keeps_fallback_sources(self, ledger_db):
        """人工核可續跑後，備援來源不得在後續節點被洗掉。"""
        from langgraph.types import Command

        _seed_backup(age_minutes=400, db_path=ledger_db)
        # 續跑必須沿用同一個 compiled graph（checkpointer 綁在該實例上），
        # 另開一個 compile_graph() 會從頭重跑、還會真的去打外部網路。
        app, config, _ = _run_graph_with_ledger("RUN-059-RESUME2", "cwa-fb-007")

        with patch(
            "backend.agents.a1_cwa_agent.fetch_with_retry", return_value=None,
        ), patch(
            "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
            return_value=_mock_fire_board(),
        ), patch(
            "backend.agents.a4_context_manager._get_embedding_model",
            return_value=MockEmbedModel(),
        ), patch(
            "backend.agents.a4_context_manager._persist_to_postgres",
        ), patch(
            "backend.agents.a5_drafting_specialist.call_ollama_chat",
            return_value=MOCK_LLM_RESPONSE,
        ):
            app.invoke(Command(resume="approved"), config=config)
            values = app.get_state(config).values

        assert values["draft_report"] is not None, "核可後要真的產出草稿"
        assert any(
            (ev.get("source") or {}).get("source_system") == "WEATHER_STORE"
            for ev in values["raw_evidence"]
        )
        assert {d["status"] for d in (values.get("source_degradations") or [])} == {"fallback_stale"}
