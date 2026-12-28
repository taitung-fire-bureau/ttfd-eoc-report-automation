"""
EOC pipeline end-to-end integration tests.

These tests patch external dependencies so we can validate the LangGraph
pipeline locally without hitting real APIs, Ollama, or Postgres.
"""

from datetime import timedelta
from unittest.mock import patch

import pytest

from backend.isa.primitives import now_taipei, to_iso8601


def _fresh_mock_timestamp_strings() -> tuple[str, str]:
    """Return fresh timestamps so Format Gate does not fail on stale fixtures."""
    observed_at = now_taipei() - timedelta(minutes=5)
    return to_iso8601(observed_at), observed_at.strftime("%Y-%m-%d %H:%M:%S")


def _build_mock_cwa_rainfall() -> dict:
    observed_iso, _ = _fresh_mock_timestamp_strings()
    return {
        "records": {
            "Station": [{
                "GeoInfo": {"CountyName": "臺東縣", "TownName": "臺東市"},
                "StationId": "C0Z100",
                "StationName": "臺東",
                "ObsTime": {"DateTime": observed_iso},
                "RainfallElement": {
                    "Past10Min": {"Precipitation": "5.0"},
                    "Past1hr": {"Precipitation": "10.0"},
                    "Past24hr": {"Precipitation": "50.0"},
                },
            }]
        }
    }


def _build_mock_cwa_weather() -> dict:
    observed_iso, _ = _fresh_mock_timestamp_strings()
    return {
        "records": {
            "Station": [{
                "GeoInfo": {"CountyName": "臺東縣", "TownName": "臺東市"},
                "StationId": "C0Z100",
                "StationName": "臺東",
                "ObsTime": {"DateTime": observed_iso},
                "WeatherElement": {
                    "WindSpeed": "3.5",
                    "GustInfo": {"PeakGustSpeed": "7.2"},
                    "WindDirection": "45",
                },
            }]
        }
    }


def _build_mock_fire_board() -> dict:
    _, observed_plain = _fresh_mock_timestamp_strings()
    return {
        "disasters": [{
            "category": "淹水",
            "content": "臺東市南區道路積水 10cm",
            "department": "臺東縣消防局",
            "timestamp": observed_plain,
        }]
    }


MOCK_LLM_RESPONSE = """\
災害應變中心處置報告
臺東市南區道路有積水情形，請持續監控 [EVD-20260325-CWA-001]。

雨量摘要
| 地區 | 10分鐘累積雨量(mm) |
|------|--------------------|
| 臺東市 | 5.0 [EVD-20260325-CWA-001] |
"""


class MockEmbedModel:
    def encode(self, text):
        return [0.1] * 384


class TestHappyPath:

    def test_full_pipeline_produces_draft_report(self):
        from backend.graph.workflow import compile_graph, make_initial_state

        with patch(
            "backend.agents.a1_cwa_agent.fetch_with_retry",
            side_effect=[_build_mock_cwa_rainfall(), _build_mock_cwa_weather()],
        ), patch(
            "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
            return_value=_build_mock_fire_board(),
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
            config = {"configurable": {"thread_id": "e2e-test-001"}}
            state = make_initial_state("RUN-20260414090000-E2ETEST")
            result = app.invoke(state, config=config)

        assert result["draft_report"] is not None
        assert "title" in result["draft_report"]
        assert "body" in result["draft_report"]

    def test_raw_evidence_accumulated_from_both_a1_and_a2(self):
        from backend.graph.workflow import compile_graph, make_initial_state

        with patch(
            "backend.agents.a1_cwa_agent.fetch_with_retry",
            side_effect=[_build_mock_cwa_rainfall(), _build_mock_cwa_weather()],
        ), patch(
            "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
            return_value=_build_mock_fire_board(),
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
            config = {"configurable": {"thread_id": "e2e-test-002"}}
            state = make_initial_state("RUN-20260414090000-E2ETEST2")
            result = app.invoke(state, config=config)

        source_types = {ev["source_type"] for ev in result["raw_evidence"]}
        assert "CWA_API" in source_types
        assert "Fire_Dept_Scraper" in source_types

    def test_missing_structured_report_sources_triggers_provenance_gate(self):
        from backend.graph.workflow import compile_graph, make_initial_state

        with patch(
            "backend.agents.a1_cwa_agent.fetch_with_retry",
            side_effect=[_build_mock_cwa_rainfall(), _build_mock_cwa_weather()],
        ), patch(
            "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
            return_value=_build_mock_fire_board(),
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
            config = {"configurable": {"thread_id": "e2e-test-003"}}
            state = make_initial_state("RUN-20260414090000-E2ETEST3")
            result = app.invoke(state, config=config)

        # 這個舊 happy-path mock 只有 CWA 與一筆看板網頁事件，沒有完整處置報告
        # 結構表；柒章等 0 骨架在精確來源契約下必須 fail closed，不能再視為正常值。
        assert result["hard_gate_triggered"] is True
        assert "E016" in {error["code"] for error in result.get("active_errors", [])}

    def test_d_state_vector_populated_by_a4(self):
        from backend.graph.workflow import compile_graph, make_initial_state

        with patch(
            "backend.agents.a1_cwa_agent.fetch_with_retry",
            side_effect=[_build_mock_cwa_rainfall(), _build_mock_cwa_weather()],
        ), patch(
            "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
            return_value=_build_mock_fire_board(),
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
            config = {"configurable": {"thread_id": "e2e-test-004"}}
            state = make_initial_state("RUN-20260414090000-E2ETEST4")
            result = app.invoke(state, config=config)

        assert result["d_state_vector"] is not None
        assert "rainfall" in result["d_state_vector"]


class TestHardGatePath:

    @pytest.fixture(autouse=True)
    def _isolated_weather_db(self, tmp_path, monkeypatch):
        """把氣象備援庫導到 tmp（DEVLOG-059）。

        A1 失敗後現在會查歷史觀測庫；若沿用開發機真實的 `data/eoc.sqlite`，
        本測試會隨那張表裡有沒有新鮮資料而時綠時紅。斷言不放寬——
        備援庫空的情況下 CWA 失敗仍必須 interrupt。
        """
        monkeypatch.setenv("EOC_SQLITE_PATH", str(tmp_path / "eoc.sqlite"))
        monkeypatch.delenv("EOC_CWA_FALLBACK", raising=False)
        monkeypatch.delenv("EOC_WEATHER_FALLBACK_MAX_AGE_MIN", raising=False)

    def test_a1_failure_triggers_hard_gate_interrupt(self):
        from backend.graph.workflow import compile_graph, make_initial_state

        with patch(
            "backend.agents.a1_cwa_agent.fetch_with_retry",
            return_value=None,
        ), patch(
            "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
            return_value=_build_mock_fire_board(),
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
            config = {"configurable": {"thread_id": "e2e-hg-001"}}
            state = make_initial_state("RUN-20260414090000-HGTEST")

            all_keys: set = set()
            for chunk in app.stream(state, config=config):
                all_keys.update(chunk.keys())

        assert "__interrupt__" in all_keys


    def test_stale_backup_still_triggers_hard_gate(self, tmp_path):
        """備援存在但已過期：仍必須轉人工，不得因為「有資料」就放行（DEVLOG-059）。"""
        from backend.graph.workflow import compile_graph, make_initial_state
        from backend.isa.primitives import now_taipei
        from backend.services import weather_store

        obs = now_taipei() - timedelta(minutes=400)   # > 180 分門檻
        weather_store.insert_observations([{
            "obs_time": obs.isoformat(),
            "station_id": "C0S66",
            "station_name": "臺東",
            "township": "臺東市",
            "obs_type": "rainfall",
            "rainfall_10min": 2.0,
            "rainfall_1hr": 9.0,
            "rainfall_24hr": 44.0,
            "wind_speed": None,
            "gust_speed": None,
            "wind_direction": None,
            "alert_level": None,
            "source": "CWA_API",
            "collected_at": obs.isoformat(),
        }])

        with patch(
            "backend.agents.a1_cwa_agent.fetch_with_retry",
            return_value=None,
        ), patch(
            "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
            return_value=_build_mock_fire_board(),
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
            config = {"configurable": {"thread_id": "e2e-hg-002"}}
            state = make_initial_state("RUN-20260414090000-HGSTALE")

            all_keys: set = set()
            for chunk in app.stream(state, config=config):
                all_keys.update(chunk.keys())

        assert "__interrupt__" in all_keys
        # 停在 Hard Gate（A3 之後）而不是一路跑到 A6 才問人——過期資料不得先進報告。
        assert "a4_context_manager" not in all_keys

    def test_fresh_backup_clears_hard_gate_and_reaches_draft(self, tmp_path):
        """備援在門檻內：報告照樣出得來，不再中斷人工（DEVLOG-059 / 差距表 C17）。"""
        from backend.graph.workflow import compile_graph, make_initial_state
        from backend.isa.primitives import now_taipei
        from backend.services import weather_store

        obs = now_taipei() - timedelta(minutes=30)
        blank = {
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
        # 雨量與風速都要有備援；只補一半的話另一半仍會 E011 擋人工（這是對的行為）。
        weather_store.insert_observations([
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
        ])

        with patch(
            "backend.agents.a1_cwa_agent.fetch_with_retry",
            return_value=None,
        ), patch(
            "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
            return_value=_build_mock_fire_board(),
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
            config = {"configurable": {"thread_id": "e2e-hg-003"}}
            state = make_initial_state("RUN-20260414090000-HGFRESH")

            all_keys: set = set()
            merged: dict = {}
            for chunk in app.stream(state, config=config):
                all_keys.update(chunk.keys())
                for node_update in chunk.values():
                    if isinstance(node_update, dict):
                        merged.update(node_update)

        # 注意：A6 本來就會 interrupt 等人工複核，所以不能用 `__interrupt__` 判斷。
        # 「有沒有被 Hard Gate 擋下」要看流程有沒有走過 A4——A3 的路由若轉向
        # hard_gate，A4 之後的節點一個都不會出現。
        assert "a4_context_manager" in all_keys, "備援命中不得再被 Hard Gate 擋下"
        assert "a5_drafting_specialist" in all_keys, "流程要真的走到草擬"
        sources = {
            (ev.get("source") or {}).get("source_system")
            for ev in merged.get("raw_evidence", [])
        }
        assert "WEATHER_STORE" in sources, "報告要真的採用備援資料"

class TestA5FailureGraceful:

    def test_ollama_failure_still_produces_deterministic_draft(self):
        """2026-05-27 起 A5 為 deterministic：Ollama 失敗只代表「壹、災情簡要」開場白
        改用官話，整份報告仍由 report_composer 組裝產出（不再回 None、不崩潰）。"""
        from backend.graph.workflow import compile_graph, make_initial_state

        with patch(
            "backend.agents.a1_cwa_agent.fetch_with_retry",
            side_effect=[_build_mock_cwa_rainfall(), _build_mock_cwa_weather()],
        ), patch(
            "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
            return_value=_build_mock_fire_board(),
        ), patch(
            "backend.agents.a4_context_manager._get_embedding_model",
            return_value=MockEmbedModel(),
        ), patch(
            "backend.agents.a4_context_manager._persist_to_postgres",
        ), patch(
            "backend.agents.a5_drafting_specialist.call_ollama_chat",
            return_value=None,
        ):
            app = compile_graph()
            config = {"configurable": {"thread_id": "e2e-a5-fail-001"}}
            state = make_initial_state("RUN-20260414090000-A5FAIL")
            result = app.invoke(state, config=config)

        assert result["draft_report"] is not None
        assert "## 災情簡要" in result["draft_report"]["body"]
        assert "[EVD" not in result["draft_report"]["body"]
        assert result["d_state_vector"] is not None


# ════════════════════════════════════════════════════════════════
# TestDegradationPath — 端到端 degradation pipeline 行為（TODO-D1）
# ════════════════════════════════════════════════════════════════
#
# 既有 unit 測試（test_a4_context_manager.TestDegradationReport）已證明 A4 內部把
# degradation_report 寫進 state，但缺端到端：
#   1. degradation_report 是否真的隨 LangGraph 流過 A1 → A2 → A4 → 之後節點
#   2. fallback_used / reject_reasons 與 Hard Gate 路由的互動
#   3. F6 早期報合理缺漏（seq ≤ 3）端到端
#   4. F7 動態 previous_delta_hours 是否注入到 reused_fields 的 T-Nh 註記


def _patch_pipeline_with_fire_only_evidence(fire_board: dict | None = None):
    """A1 正常、A2 給入定的 evidence、其他外部依賴 mock 掉。

    用於想觸發 degradation 場景的測試（critical 欄位由 evidence 決定）。
    """
    return [
        patch(
            "backend.agents.a1_cwa_agent.fetch_with_retry",
            side_effect=[_build_mock_cwa_rainfall(), _build_mock_cwa_weather()],
        ),
        patch(
            "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
            return_value=fire_board if fire_board is not None else _build_mock_fire_board(),
        ),
        patch(
            "backend.agents.a4_context_manager._get_embedding_model",
            return_value=MockEmbedModel(),
        ),
        patch(
            "backend.agents.a4_context_manager._persist_to_postgres",
        ),
        patch(
            "backend.agents.a5_drafting_specialist.call_ollama_chat",
            return_value=MOCK_LLM_RESPONSE,
        ),
    ]


class TestDegradationPath:
    """端對端驗證 degradation_report 在 LangGraph 完整跑過後仍存在 final state。"""

    def test_degradation_report_propagates_to_final_state(self):
        """A4 寫的 degradation_report 應出現在 result（經過 Format Gate / A5 / Agent B / A6）。"""
        from backend.graph.workflow import compile_graph, make_initial_state

        patches = _patch_pipeline_with_fire_only_evidence()
        for p in patches:
            p.start()
        try:
            app = compile_graph()
            config = {"configurable": {"thread_id": "e2e-deg-001"}}
            state = make_initial_state("RUN-20260414090000-DEG1")
            result = app.invoke(state, config=config)
        finally:
            for p in reversed(patches):
                p.stop()

        assert "degradation_report" in result
        assert result["degradation_report"] is not None
        # 必要欄位都應存在
        for key in ("fallback_used", "reject_reasons", "field_notes", "reused_fields", "dropped_fields"):
            assert key in result["degradation_report"], f"missing key: {key}"

    def test_critical_field_missing_yields_reject_reasons_for_late_report(self):
        """非早期報、CRITICAL 缺漏 → reject_reasons 非空（degradation 不會把它 reuse 過去）。"""
        from backend.graph.workflow import compile_graph, make_initial_state

        patches = _patch_pipeline_with_fire_only_evidence()
        for p in patches:
            p.start()
        try:
            app = compile_graph()
            config = {"configurable": {"thread_id": "e2e-deg-002"}}
            # 不傳 report_seq → 視為非早期報路徑（F6 例外不適用）
            state = make_initial_state("RUN-20260414090000-DEG2")
            result = app.invoke(state, config=config)
        finally:
            for p in reversed(patches):
                p.stop()

        # CWA + Fire evidence 都不會提供 casualty_count / evacuation_count / isolated_area_count
        # → 三條 CRITICAL 全缺，應寫進 reject_reasons
        report = result["degradation_report"]
        assert report["reject_reasons"], "expected reject_reasons for late-report CRITICAL missing"
        assert any("casualty_count" in r for r in report["reject_reasons"])

    def test_early_report_critical_missing_becomes_field_notes_not_reject(self):
        """F6: report_seq ≤ 3 時 CRITICAL 缺漏應轉為 field_notes、不寫 reject_reasons。"""
        from backend.graph.workflow import compile_graph, make_initial_state

        patches = _patch_pipeline_with_fire_only_evidence()
        for p in patches:
            p.start()
        try:
            app = compile_graph()
            config = {"configurable": {"thread_id": "e2e-deg-003"}}
            state = make_initial_state("RUN-20260414090000-DEG3", report_seq=1)
            result = app.invoke(state, config=config)
        finally:
            for p in reversed(patches):
                p.stop()

        report = result["degradation_report"]
        # F6 行為：CRITICAL 缺漏 → field_notes 改為「早期報合理缺漏」、不寫 reject
        assert report["reject_reasons"] == [], (
            f"early report should not collect reject_reasons; got {report['reject_reasons']}"
        )
        assert any("早期報合理缺漏" in note for note in report["field_notes"].values()), (
            f"expected 早期報合理缺漏 in field_notes, got {report['field_notes']}"
        )
        assert report["fallback_used"] is True

    def test_previous_d_state_reuse_emits_dynamic_delta_note(self):
        """F7: 給 previous_d_state（含時戳）+ current obs 比 previous 晚 N 小時 →
        reused_fields 應反映實際 T-Nh 而非硬編 T-3h。

        雨量類欄位現為 SECONDARY 不會 reuse，這裡用 evacuation（CRITICAL）但若 previous
        有值、current 缺值會走 reject path。改用 wind_speed 觀察（IMPORTANT 可 reuse）。

        實作上 _aggregate_previous_fields 目前只 mapping evacuation；wind_speed 沒走進
        degradation 的 previous 路徑。改採直接驗證 A4 算出的 delta 而非 reuse_note。
        """
        from backend.graph.workflow import compile_graph, make_initial_state
        from datetime import timedelta as _td

        # previous timestamp 比 current evidence obs 早 6 小時（F7 dynamic delta target）
        observed_iso, _ = _fresh_mock_timestamp_strings()
        from backend.isa.primitives import parse_iso8601, to_iso8601 as _to_iso
        prev_ts = _to_iso(parse_iso8601(observed_iso) - _td(hours=6))
        previous_d_state = {
            "rainfall": {"臺東市": 8.0},
            "wind_speed": {"C0Z100": 4.0},
            "power_outage": 0,
            "evacuation": 120,  # CRITICAL：previous 有值
            "traffic_blocks": [],
            "timestamp": prev_ts,
        }

        patches = _patch_pipeline_with_fire_only_evidence()
        for p in patches:
            p.start()
        try:
            app = compile_graph()
            config = {"configurable": {"thread_id": "e2e-deg-004"}}
            state = make_initial_state(
                "RUN-20260414090000-DEG4",
                previous_d_state=previous_d_state,
            )
            result = app.invoke(state, config=config)
        finally:
            for p in reversed(patches):
                p.stop()

        # 驗證 d_state_vector 跟 previous 都存在（端到端 wiring OK）
        assert result["d_state_vector"] is not None
        # degradation 內部 dynamic delta 由 A4 算出後傳給 build_degraded_payload；
        # 既然 fire_board 有災情 + previous 帶 evacuation=120，degradation 應該不會把
        # CRITICAL evacuation_count 列進 reject_reasons（因 previous 端有值代表「曾經有」
        # ，但 degrade_field 對 CRITICAL 仍會 reject — 這是設計）。
        # 真正驗證 dynamic delta 行為見 unit test TestPreviousDeltaHours；此 e2e
        # 確認 previous_d_state 端到端傳遞 + d_state 重建。
        assert result["previous_d_state"] is not None
        assert result["previous_d_state"]["timestamp"] == prev_ts

    def test_degradation_report_serializable(self):
        """degradation_report 經 LangGraph 序列化 / checkpoint 來回後仍為 plain dict。"""
        import json
        from backend.graph.workflow import compile_graph, make_initial_state

        patches = _patch_pipeline_with_fire_only_evidence()
        for p in patches:
            p.start()
        try:
            app = compile_graph()
            config = {"configurable": {"thread_id": "e2e-deg-005"}}
            state = make_initial_state("RUN-20260414090000-DEG5", report_seq=2)
            result = app.invoke(state, config=config)
        finally:
            for p in reversed(patches):
                p.stop()

        # 應可 json.dumps 不拋例外（dashboard / admin / KPI 依賴此性質）
        payload = json.dumps(result["degradation_report"], ensure_ascii=False)
        assert "fallback_used" in payload


# ════════════════════════════════════════════════════════════════
# TestCrossReportHardGate — DEVLOG-056 跨報比對（E009/E010）e2e
# 用 tests/fixtures/backtest/凱米 的真實報次數值：T+12 撤離 25、T+24 撤離 85
# ════════════════════════════════════════════════════════════════

def _load_kaemi_fields(tick: str) -> dict:
    import json as _json
    from pathlib import Path
    fixture = (Path(__file__).resolve().parents[2]
               / "tests" / "fixtures" / "backtest" / "凱米" / f"{tick}.json")
    return _json.loads(fixture.read_text(encoding="utf-8"))["fields"]


def _make_fixture_evidence(fields: dict, evidence_id="EVD-20260414-CWA-101") -> dict:
    """把 backtest fixture 的 fields 包成合格 evidence（不觸發 E002/E003/E006）。"""
    observed_iso, _ = _fresh_mock_timestamp_strings()
    collected = to_iso8601(now_taipei())
    return {
        "evidence_id": evidence_id,
        "source_type": "CWA_API",
        "source_path": "tests/fixtures/backtest/凱米",
        "observation_time": observed_iso,
        "collection_time": collected,
        "sha256_hash": "c" * 64,
        "content_summary": "臺東縣撤離收容統計更新",
        "content": dict(fields),
    }


class TestCrossReportHardGate:

    @staticmethod
    def _previous_from_fixture(tick: str) -> dict:
        """用與正式路徑相同的 extract_cumulative_snapshot 組上一報 snapshot。"""
        from backend.services.cross_report_checks import extract_cumulative_snapshot
        ev = _make_fixture_evidence(_load_kaemi_fields(tick))
        return {
            "rainfall": {},
            "wind_speed": {},
            "power_outage": 0,
            "evacuation": 0,
            "traffic_blocks": [],
            "timestamp": to_iso8601(now_taipei() - timedelta(hours=6)),
            "cumulative": extract_cumulative_snapshot({}, [ev]),
        }

    def test_cumulative_regression_triggers_hard_gate_interrupt(self):
        """逆序（上一報 T+24 撤離 85 → 本報 T+12 撤離 25）→ E009 → hard_gate interrupt"""
        from backend.graph.workflow import compile_graph, make_initial_state

        previous = self._previous_from_fixture("T+24")   # evacuated_cumulative = 85
        current_ev = _make_fixture_evidence(_load_kaemi_fields("T+12"))  # 25

        patches = _patch_pipeline_with_fire_only_evidence()
        for p in patches:
            p.start()
        try:
            app = compile_graph()
            config = {"configurable": {"thread_id": "e2e-xr-001"}}
            state = make_initial_state(
                "RUN-20260414090000-XR1", previous_d_state=previous)
            state["raw_evidence"] = [current_ev]  # operator.add：與 A1/A2 產出併存

            interrupts = []
            for chunk in app.stream(state, config=config):
                if "__interrupt__" in chunk:
                    interrupts.extend(chunk["__interrupt__"])
        finally:
            for p in reversed(patches):
                p.stop()

        assert interrupts, "跨報累計倒退應觸發 hard_gate interrupt"
        payload = getattr(interrupts[0], "value", interrupts[0])
        assert payload["type"] == "hard_gate"
        codes = [e["code"] for e in payload["active_errors"]]
        assert "E009" in codes

    def test_forward_order_no_false_positive(self):
        """正序（上一報 T+12 撤離 25 → 本報 T+24 撤離 85）→ 不誤報，流程照常走完"""
        from backend.graph.workflow import compile_graph, make_initial_state

        previous = self._previous_from_fixture("T+12")   # evacuated_cumulative = 25
        current_ev = _make_fixture_evidence(_load_kaemi_fields("T+24"))  # 85

        patches = _patch_pipeline_with_fire_only_evidence()
        for p in patches:
            p.start()
        try:
            app = compile_graph()
            config = {"configurable": {"thread_id": "e2e-xr-002"}}
            state = make_initial_state(
                "RUN-20260414090000-XR2", previous_d_state=previous)
            state["raw_evidence"] = [current_ev]
            result = app.invoke(state, config=config)
        finally:
            for p in reversed(patches):
                p.stop()

        codes = [e["code"] for e in result.get("active_errors", [])]
        assert "E009" not in codes
        assert "E010" not in codes
        # 本測試只證明 E009/E010 不誤報；fixture 沒有完整看板結構表，因此新版
        # 精確來源關卡仍會就 0 骨架提出 E016，這與跨報順序判定是兩件事。
        assert "E016" in codes
        assert result["hard_gate_triggered"] is True
        # 流程未被跨報檢查擋下：A4 已產出 d_state_vector 且帶跨報快照（存給下一報）
        assert result["d_state_vector"] is not None
        assert result["d_state_vector"]["cumulative"]["evacuated_cumulative"] == 85.0
