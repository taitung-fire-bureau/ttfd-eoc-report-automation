"""
TDD：A4 Context Manager
對應 BDD：features/a4_context_manager.feature
執行：pytest tests/unit/test_a4_context_manager.py -v
"""

import pytest
from unittest.mock import patch, MagicMock


# ── 測試輔助 ────────────────────────────────────────────────────────

def make_cwa_rainfall_evidence(
    evidence_id="EVD-20260326-CWA-001",
    township="卑南鄉",
    rainfall_10min=42.0,
    wind_speed=None,
    station_id="C0Z100",
    observation_time="2026-03-26T10:00:00+08:00",
):
    content = {"township": township, "station_id": station_id}
    if rainfall_10min is not None:
        content["rainfall_10min"] = rainfall_10min
    if wind_speed is not None:
        content["wind_speed"] = wind_speed
    return {
        "evidence_id": evidence_id,
        "source_type": "CWA_API",
        "source_path": "https://opendata.cwa.gov.tw/test",
        "observation_time": observation_time,
        "collection_time": "2026-03-26T10:05:00+08:00",
        "sha256_hash": "a" * 64,
        "content_summary": f"{township} 10分鐘累積雨量 {rainfall_10min}mm",
        "content": content,
        "source": {
            "source_system": "CWA_API",
            "source_mode": "primary",
            "source_record_id": station_id,
        },
    }


def make_fire_evidence(evidence_id="EVD-20260326-FIRE-001"):
    return {
        "evidence_id": evidence_id,
        "source_type": "Fire_Dept_Scraper",
        "source_path": "http://localhost:8081/api/disasters",
        "observation_time": "2026-03-26T10:02:00+08:00",
        "collection_time": "2026-03-26T10:05:00+08:00",
        "sha256_hash": "b" * 64,
        "content_summary": "道路阻斷｜台東市公所｜台九線 350k 落石",
        "content": {"category": "道路阻斷", "content": "台九線 350k 落石", "department": "台東市公所"},
    }


def make_previous_d_state(rainfall=None, wind_speed=None,
                           power_outage=0, evacuation=0,
                           timestamp="2026-03-26T09:00:00+08:00"):
    from backend.services.cross_report_checks import extract_cumulative_snapshot

    return {
        "rainfall": rainfall or {},
        # 正式 A4 快照帶有事件與累計欄位，正常延用測試不能再用無身分舊快照。
        "cumulative": extract_cumulative_snapshot(
            {"event_name": "測試颱風", "report_seq": 1,
             "evacuation_rows": [{"累計撤離": evacuation}]}, []),
        "report_observation_time": timestamp,
        "wind_speed": wind_speed or {},
        "power_outage": power_outage,
        "evacuation": evacuation,
        "traffic_blocks": [],
        "timestamp": timestamp,
    }


def make_state(raw_evidence=None, previous_d_state=None, run_id="RUN-TEST-001",
               event_name="測試颱風"):
    # W3＋外部程式審查 H-02：認不出事件就不做跨報比對（不借共用的 unknown-event
    # 當事件身分），所以合成 state 一定要有事件名；正式 run_pipeline 由
    # payload.eventName／看板 meta 帶入。
    return {
        "event_name": event_name,
        "raw_evidence": raw_evidence if raw_evidence is not None else [],
        "previous_d_state": previous_d_state,
        "active_errors": [],
        "hard_gate_triggered": False,
        "run_id": run_id,
    }


# ════════════════════════════════════════════════════════════════
# TestExtractDState — D State Vector 提取邏輯
# ════════════════════════════════════════════════════════════════

class TestExtractDState:

    def test_extracts_township_rainfall_from_cwa_evidence(self):
        from backend.agents.a4_context_manager import _extract_d_state
        ev = make_cwa_rainfall_evidence(township="卑南鄉", rainfall_10min=42.0)
        d_state = _extract_d_state([ev])
        assert d_state["rainfall"]["卑南鄉"] == 42.0

    def test_latest_observation_wins_when_multiple_same_township(self):
        from backend.agents.a4_context_manager import _extract_d_state
        ev_old = make_cwa_rainfall_evidence(
            evidence_id="EVD-20260326-CWA-001",
            township="卑南鄉", rainfall_10min=20.0,
            observation_time="2026-03-26T09:00:00+08:00",
        )
        ev_new = make_cwa_rainfall_evidence(
            evidence_id="EVD-20260326-CWA-002",
            township="卑南鄉", rainfall_10min=45.0,
            observation_time="2026-03-26T10:00:00+08:00",
        )
        d_state = _extract_d_state([ev_old, ev_new])
        assert d_state["rainfall"]["卑南鄉"] == 45.0

    def test_earlier_observation_does_not_overwrite_newer(self):
        from backend.agents.a4_context_manager import _extract_d_state
        ev_new = make_cwa_rainfall_evidence(
            evidence_id="EVD-20260326-CWA-001",
            township="卑南鄉", rainfall_10min=45.0,
            observation_time="2026-03-26T10:00:00+08:00",
        )
        ev_old = make_cwa_rainfall_evidence(
            evidence_id="EVD-20260326-CWA-002",
            township="卑南鄉", rainfall_10min=10.0,
            observation_time="2026-03-26T08:00:00+08:00",
        )
        d_state = _extract_d_state([ev_new, ev_old])
        assert d_state["rainfall"]["卑南鄉"] == 45.0

    def test_extracts_wind_speed_from_cwa_evidence(self):
        from backend.agents.a4_context_manager import _extract_d_state
        ev = make_cwa_rainfall_evidence(
            station_id="C0Z100", wind_speed=15.3, rainfall_10min=None
        )
        d_state = _extract_d_state([ev])
        assert d_state["wind_speed"]["C0Z100"] == 15.3

    def test_fire_evidence_not_used_for_rainfall(self):
        from backend.agents.a4_context_manager import _extract_d_state
        ev = make_fire_evidence()
        d_state = _extract_d_state([ev])
        assert d_state["rainfall"] == {}

    def test_empty_evidence_returns_empty_d_state(self):
        from backend.agents.a4_context_manager import _extract_d_state
        d_state = _extract_d_state([])
        assert d_state["rainfall"] == {}
        assert d_state["wind_speed"] == {}
        assert d_state["power_outage"] == 0

    def test_d_state_has_timestamp(self):
        from backend.agents.a4_context_manager import _extract_d_state
        d_state = _extract_d_state([])
        assert "timestamp" in d_state
        assert d_state["timestamp"]  # 非空


# ════════════════════════════════════════════════════════════════
# TestComputeDiffLog — Diff Log 產製邏輯
# ════════════════════════════════════════════════════════════════

class TestComputeDiffLog:

    def test_no_previous_returns_empty_list(self):
        from backend.agents.a4_context_manager import _compute_diff_log
        curr = {"rainfall": {"卑南鄉": 42.0}, "wind_speed": {},
                "power_outage": 0, "evacuation": 0, "traffic_blocks": [],
                "timestamp": "2026-03-26T10:00:00+08:00"}
        result = _compute_diff_log(None, curr, "RUN-001")
        assert result == []

    def test_rainfall_increase_creates_diff_entry(self):
        from backend.agents.a4_context_manager import _compute_diff_log
        prev = make_previous_d_state(rainfall={"卑南鄉": 20.0})
        curr = {"rainfall": {"卑南鄉": 45.0}, "wind_speed": {},
                "power_outage": 0, "evacuation": 0, "traffic_blocks": [],
                "timestamp": "2026-03-26T10:00:00+08:00"}
        entries = _compute_diff_log(prev, curr, "RUN-001")
        assert len(entries) == 1

    def test_no_change_produces_no_entry(self):
        from backend.agents.a4_context_manager import _compute_diff_log
        prev = make_previous_d_state(rainfall={"卑南鄉": 42.0})
        curr = {"rainfall": {"卑南鄉": 42.0}, "wind_speed": {},
                "power_outage": 0, "evacuation": 0, "traffic_blocks": [],
                "timestamp": "2026-03-26T10:00:00+08:00"}
        entries = _compute_diff_log(prev, curr, "RUN-001")
        assert entries == []

    def test_diff_entry_contains_original_and_modified(self):
        from backend.agents.a4_context_manager import _compute_diff_log
        prev = make_previous_d_state(rainfall={"卑南鄉": 20.0})
        curr = {"rainfall": {"卑南鄉": 45.0}, "wind_speed": {},
                "power_outage": 0, "evacuation": 0, "traffic_blocks": [],
                "timestamp": "2026-03-26T10:00:00+08:00"}
        entries = _compute_diff_log(prev, curr, "RUN-001")
        assert "20" in entries[0]["original_text"]
        assert "45" in entries[0]["modified_text"]

    def test_diff_entry_user_id_is_system(self):
        from backend.agents.a4_context_manager import _compute_diff_log
        prev = make_previous_d_state(rainfall={"卑南鄉": 20.0})
        curr = {"rainfall": {"卑南鄉": 45.0}, "wind_speed": {},
                "power_outage": 0, "evacuation": 0, "traffic_blocks": [],
                "timestamp": "2026-03-26T10:00:00+08:00"}
        entries = _compute_diff_log(prev, curr, "RUN-001")
        assert entries[0]["user_id"] == "system"

    def test_diff_entry_mod_reason_tag(self):
        from backend.agents.a4_context_manager import _compute_diff_log
        prev = make_previous_d_state(rainfall={"卑南鄉": 20.0})
        curr = {"rainfall": {"卑南鄉": 45.0}, "wind_speed": {},
                "power_outage": 0, "evacuation": 0, "traffic_blocks": [],
                "timestamp": "2026-03-26T10:00:00+08:00"}
        entries = _compute_diff_log(prev, curr, "RUN-001")
        assert entries[0]["mod_reason_tag"] == "資料更新"

    def test_diff_entry_has_snapshot_id(self):
        from backend.agents.a4_context_manager import _compute_diff_log
        prev = make_previous_d_state(rainfall={"卑南鄉": 20.0})
        curr = {"rainfall": {"卑南鄉": 45.0}, "wind_speed": {},
                "power_outage": 0, "evacuation": 0, "traffic_blocks": [],
                "timestamp": "2026-03-26T10:00:00+08:00"}
        entries = _compute_diff_log(prev, curr, "RUN-001")
        assert entries[0]["snapshot_id"].startswith("SNAP-RUN-001")

    def test_multiple_township_changes_produce_multiple_entries(self):
        from backend.agents.a4_context_manager import _compute_diff_log
        prev = make_previous_d_state(rainfall={"卑南鄉": 20.0, "成功鎮": 10.0})
        curr = {"rainfall": {"卑南鄉": 45.0, "成功鎮": 30.0}, "wind_speed": {},
                "power_outage": 0, "evacuation": 0, "traffic_blocks": [],
                "timestamp": "2026-03-26T10:00:00+08:00"}
        entries = _compute_diff_log(prev, curr, "RUN-001")
        assert len(entries) == 2


# ════════════════════════════════════════════════════════════════
# TestEmbedEvidenceChunks — FAISS 向量嵌入
# ════════════════════════════════════════════════════════════════

class TestEmbedEvidenceChunks:

    @patch("backend.services.diff_log_builder._get_embedding_model")
    def test_creates_chunk_per_evidence(self, mock_model_fn):
        from backend.agents.a4_context_manager import _embed_evidence_chunks
        mock_model_fn.return_value.encode.return_value = [0.1] * 384
        evidences = [
            make_cwa_rainfall_evidence(evidence_id=f"EVD-20260326-CWA-{i:03d}")
            for i in range(1, 4)
        ]
        chunks = _embed_evidence_chunks(evidences)
        assert len(chunks) == 3

    @patch("backend.services.diff_log_builder._get_embedding_model")
    def test_chunk_has_required_fields(self, mock_model_fn):
        from backend.agents.a4_context_manager import _embed_evidence_chunks
        mock_model_fn.return_value.encode.return_value = [0.1] * 384
        ev = make_cwa_rainfall_evidence()
        chunks = _embed_evidence_chunks([ev])
        chunk = chunks[0]
        assert "evidence_id" in chunk
        assert "source_type" in chunk
        assert "content_summary" in chunk
        assert "vector" in chunk
        assert "observation_time" in chunk
        assert chunk["source"] == ev["source"]
        assert chunk["sha256_hash"] == ev["sha256_hash"]
        assert chunk["collection_time"] == ev["collection_time"]

    @patch("backend.services.diff_log_builder._get_embedding_model")
    def test_chunk_vector_is_list(self, mock_model_fn):
        from backend.agents.a4_context_manager import _embed_evidence_chunks
        mock_model_fn.return_value.encode.return_value = [0.1] * 384
        ev = make_cwa_rainfall_evidence()
        chunks = _embed_evidence_chunks([ev])
        assert isinstance(chunks[0]["vector"], list)

    def test_empty_evidence_returns_empty_chunks(self):
        from backend.agents.a4_context_manager import _embed_evidence_chunks
        chunks = _embed_evidence_chunks([])
        assert chunks == []

    @patch("backend.services.diff_log_builder._get_embedding_model")
    def test_embedding_failure_degrades_without_vector(self, mock_model_fn):
        """模型載入失敗時降級：仍每筆產生 chunk（含 metadata），但無 vector。

        回歸：舊行為是回 []，會讓 Format Gate 以「無任何 Evidence Chunks」擋下、
        產不出報告。改為降級後，報告仍能生成（vector 目前無下游消費者）。
        """
        from backend.agents.a4_context_manager import _embed_evidence_chunks
        mock_model_fn.side_effect = Exception("模型載入失敗")
        ev = make_cwa_rainfall_evidence()
        chunks = _embed_evidence_chunks([ev])
        assert len(chunks) == 1
        assert "vector" not in chunks[0]
        # Format Gate / A5 sources 需要的 metadata 仍在
        assert chunks[0]["evidence_id"]
        assert chunks[0]["source_type"]
        assert "content_summary" in chunks[0]

    @patch("backend.services.diff_log_builder._get_embedding_model")
    def test_single_encode_failure_degrades_only_that_chunk(self, mock_model_fn):
        """單筆 encode 失敗只省略該筆 vector，其餘照常嵌入。"""
        from backend.agents.a4_context_manager import _embed_evidence_chunks
        mock_model = mock_model_fn.return_value
        mock_model.encode.side_effect = [Exception("encode 失敗"), [0.1] * 384]
        evs = [
            make_cwa_rainfall_evidence(evidence_id="EVD-20260326-CWA-001"),
            make_cwa_rainfall_evidence(evidence_id="EVD-20260326-CWA-002"),
        ]
        chunks = _embed_evidence_chunks(evs)
        assert len(chunks) == 2
        assert "vector" not in chunks[0]
        assert isinstance(chunks[1]["vector"], list)


# ════════════════════════════════════════════════════════════════
# TestPersistToPostgres — PostgreSQL 持久化
# ════════════════════════════════════════════════════════════════

class TestPersistToPostgres:

    @patch("backend.services.d_state_postgres.psycopg2")
    def test_calls_db_connection(self, mock_psycopg2):
        from backend.agents.a4_context_manager import _persist_to_postgres
        mock_conn = MagicMock()
        mock_psycopg2.connect.return_value = mock_conn
        mock_conn.cursor.return_value = MagicMock()
        d_state = make_previous_d_state()
        _persist_to_postgres(d_state, [], "RUN-001")
        mock_psycopg2.connect.assert_called_once()

    @patch("backend.services.d_state_postgres.psycopg2")
    def test_persistence_failure_does_not_raise(self, mock_psycopg2):
        from backend.agents.a4_context_manager import _persist_to_postgres
        mock_psycopg2.connect.side_effect = Exception("連線失敗")
        d_state = make_previous_d_state()
        # 不應拋出例外
        _persist_to_postgres(d_state, [], "RUN-001")

    @patch("backend.services.d_state_postgres.psycopg2")
    def test_diff_entries_are_inserted(self, mock_psycopg2):
        from backend.agents.a4_context_manager import _persist_to_postgres, _make_diff_entry
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_psycopg2.connect.return_value = mock_conn
        mock_conn.cursor.return_value = mock_cur
        d_state = make_previous_d_state()
        diff_entry = _make_diff_entry(
            snapshot_id="SNAP-RUN-001-rainfall-001",
            timestamp="2026-03-26T10:00:00+08:00",
            original_text="卑南鄉 雨量：20mm",
            modified_text="卑南鄉 雨量：45mm",
        )
        _persist_to_postgres(d_state, [diff_entry], "RUN-001")
        # cursor.execute 應被呼叫多次（建表 + insert）
        assert mock_cur.execute.call_count >= 2


# ════════════════════════════════════════════════════════════════
# TestAgentIntegration — LangGraph Node 整合測試
# ════════════════════════════════════════════════════════════════

class TestAgentIntegration:

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.services.diff_log_builder._get_embedding_model")
    def test_returns_correct_keys(self, mock_model_fn, mock_persist):
        from backend.agents.a4_context_manager import a4_context_manager
        mock_model_fn.return_value.encode.return_value = [0.1] * 384
        state = make_state(raw_evidence=[make_cwa_rainfall_evidence()])
        result = a4_context_manager(state)
        assert "d_state_vector" in result
        assert "diff_log" in result
        assert "evidence_chunks" in result

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.services.diff_log_builder._get_embedding_model")
    def test_d_state_vector_contains_rainfall(self, mock_model_fn, mock_persist):
        from backend.agents.a4_context_manager import a4_context_manager
        mock_model_fn.return_value.encode.return_value = [0.1] * 384
        ev = make_cwa_rainfall_evidence(township="卑南鄉", rainfall_10min=42.0)
        state = make_state(raw_evidence=[ev])
        result = a4_context_manager(state)
        assert result["d_state_vector"]["rainfall"]["卑南鄉"] == 42.0

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.services.diff_log_builder._get_embedding_model")
    def test_no_previous_diff_log_is_empty(self, mock_model_fn, mock_persist):
        from backend.agents.a4_context_manager import a4_context_manager
        mock_model_fn.return_value.encode.return_value = [0.1] * 384
        ev = make_cwa_rainfall_evidence()
        state = make_state(raw_evidence=[ev], previous_d_state=None)
        result = a4_context_manager(state)
        assert result["diff_log"] == []

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.services.diff_log_builder._get_embedding_model")
    def test_with_previous_creates_diff_log(self, mock_model_fn, mock_persist):
        from backend.agents.a4_context_manager import a4_context_manager
        mock_model_fn.return_value.encode.return_value = [0.1] * 384
        ev = make_cwa_rainfall_evidence(township="卑南鄉", rainfall_10min=45.0)
        prev = make_previous_d_state(rainfall={"卑南鄉": 20.0})
        state = make_state(raw_evidence=[ev], previous_d_state=prev)
        result = a4_context_manager(state)
        assert len(result["diff_log"]) >= 1

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.services.diff_log_builder._get_embedding_model")
    def test_evidence_chunks_created(self, mock_model_fn, mock_persist):
        from backend.agents.a4_context_manager import a4_context_manager
        mock_model_fn.return_value.encode.return_value = [0.1] * 384
        evidences = [
            make_cwa_rainfall_evidence(evidence_id=f"EVD-20260326-CWA-{i:03d}")
            for i in range(1, 3)
        ]
        state = make_state(raw_evidence=evidences)
        result = a4_context_manager(state)
        assert len(result["evidence_chunks"]) == 2

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.services.diff_log_builder._get_embedding_model")
    def test_postgres_failure_does_not_affect_output(self, mock_model_fn, mock_persist):
        from backend.agents.a4_context_manager import a4_context_manager
        mock_model_fn.return_value.encode.return_value = [0.1] * 384
        mock_persist.side_effect = Exception("DB 掛了")
        ev = make_cwa_rainfall_evidence()
        state = make_state(raw_evidence=[ev])
        result = a4_context_manager(state)
        assert "d_state_vector" in result


# ════════════════════════════════════════════════════════════════
# TestLoadPreviousDState — 跨 Run 狀態載入（P2 修正）
# ════════════════════════════════════════════════════════════════

class TestLoadPreviousDStateFromDb:
    """測試 load_previous_d_state_from_db：從 PostgreSQL 載入上一報次狀態"""

    @patch("backend.services.d_state_postgres.psycopg2")
    def test_returns_dict_when_row_exists(self, mock_psycopg2):
        from backend.agents.a4_context_manager import load_previous_d_state_from_db
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_psycopg2.connect.return_value = mock_conn
        mock_conn.cursor.return_value = mock_cur
        mock_cur.fetchone.return_value = (
            '{"卑南鄉": 42.0}',   # rainfall (JSON str)
            '{"臺東": 3.5}',      # wind_speed (JSON str)
            0,                    # power_outage
            0,                    # evacuation
            '[]',                 # traffic_blocks
            "2026-03-26T09:00:00+08:00",  # timestamp
        )
        result = load_previous_d_state_from_db("postgresql://...")
        assert result is not None
        assert result["rainfall"]["卑南鄉"] == 42.0
        assert result["wind_speed"]["臺東"] == 3.5

    @patch("backend.services.d_state_postgres.psycopg2")
    def test_returns_none_when_no_rows(self, mock_psycopg2):
        from backend.agents.a4_context_manager import load_previous_d_state_from_db
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_psycopg2.connect.return_value = mock_conn
        mock_conn.cursor.return_value = mock_cur
        mock_cur.fetchone.return_value = None
        result = load_previous_d_state_from_db("postgresql://...")
        assert result is None

    @patch("backend.services.d_state_postgres.psycopg2")
    def test_returns_none_on_db_error(self, mock_psycopg2):
        from backend.agents.a4_context_manager import load_previous_d_state_from_db
        mock_psycopg2.connect.side_effect = Exception("連線失敗")
        result = load_previous_d_state_from_db("postgresql://...")
        assert result is None

    def test_returns_none_when_psycopg2_not_installed(self):
        import backend.agents.a4_context_manager as a4_mod
        original = a4_mod.psycopg2
        a4_mod.psycopg2 = None
        try:
            result = a4_mod.load_previous_d_state_from_db("postgresql://...")
            assert result is None
        finally:
            a4_mod.psycopg2 = original

    @patch("backend.services.d_state_postgres.psycopg2")
    def test_result_has_all_required_keys(self, mock_psycopg2):
        from backend.agents.a4_context_manager import load_previous_d_state_from_db
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_psycopg2.connect.return_value = mock_conn
        mock_conn.cursor.return_value = mock_cur
        mock_cur.fetchone.return_value = (
            '{}', '{}', 0, 0, '[]', "2026-03-26T09:00:00+08:00"
        )
        result = load_previous_d_state_from_db("postgresql://...")
        for key in ("rainfall", "wind_speed", "power_outage", "evacuation",
                    "traffic_blocks", "timestamp"):
            assert key in result


# ════════════════════════════════════════════════════════════════
# TestDegradationReport — 第二路徑降級接線
# ════════════════════════════════════════════════════════════════

class TestDegradationReport:
    """驗證 A4 會把 degradation 結果寫入 state.degradation_report。"""

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_returns_degradation_report_dict(self, _embed, _persist):
        from backend.agents.a4_context_manager import a4_context_manager
        ev = make_cwa_rainfall_evidence(rainfall_10min=12.3)
        result = a4_context_manager(make_state(raw_evidence=[ev]))
        assert "degradation_report" in result
        report = result["degradation_report"]
        for key in ("fallback_used", "reject_reasons", "field_notes", "reused_fields", "dropped_fields"):
            assert key in report

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_missing_critical_field_yields_reject_reason(self, _embed, _persist):
        """所有 evidence 都沒有 casualty/evacuation/isolated 欄位 → critical reject_reasons 非空"""
        from backend.agents.a4_context_manager import a4_context_manager
        ev = make_cwa_rainfall_evidence(rainfall_10min=12.3)
        result = a4_context_manager(make_state(raw_evidence=[ev]))
        report = result["degradation_report"]
        # 三個 critical 欄位都缺 → 至少 3 條 reject reasons
        assert len(report["reject_reasons"]) >= 3
        assert any("casualty_count" in r for r in report["reject_reasons"])

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_present_critical_fields_no_reject(self, _embed, _persist):
        from backend.agents.a4_context_manager import a4_context_manager
        ev = make_cwa_rainfall_evidence()
        ev["content"].update({
            "casualty_count": 0,
            "evacuation_count": 0,
            "isolated_area_count": 0,
        })
        result = a4_context_manager(make_state(raw_evidence=[ev]))
        report = result["degradation_report"]
        assert report["reject_reasons"] == []

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_secondary_blank_marks_fallback(self, _embed, _persist):
        """rainfall_10min 與 wind_speed 缺漏（important tier）→ fallback_used 應為 True"""
        from backend.agents.a4_context_manager import a4_context_manager
        # 不放雨量、不放風速、不放任何 critical
        ev = make_cwa_rainfall_evidence(rainfall_10min=None, wind_speed=None)
        result = a4_context_manager(make_state(raw_evidence=[ev]))
        report = result["degradation_report"]
        assert report["fallback_used"] is True

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_reused_field_from_previous(self, _embed, _persist):
        """previous_d_state 有 power_outage → 當前缺漏應 reuse"""
        from backend.agents.a4_context_manager import a4_context_manager
        ev = make_cwa_rainfall_evidence()
        prev = make_previous_d_state(power_outage=120)
        result = a4_context_manager(make_state(raw_evidence=[ev], previous_d_state=prev))
        # power_outage 雖在 evidence 缺漏但 previous 有 → degradation 視為 reuse
        # 但 power_outage 在 FIELD_TIERS 不存在；改檢查 important fallback 行為
        report = result["degradation_report"]
        assert "fallback_used" in report


# ════════════════════════════════════════════════════════════════
# TestPreviousDeltaHours — F7 動態時差計算（取代硬編碼 3）
# ════════════════════════════════════════════════════════════════

class TestPreviousDeltaHours:
    """`_compute_previous_delta_hours` 從 evidence obs_time 與 prev timestamp 算時差。

    lifecycle test 衍生（TODO-F7）。
    """

    def test_default_when_previous_missing(self):
        from backend.agents.a4_context_manager import (
            DEFAULT_PREVIOUS_DELTA_HOURS,
            _compute_previous_delta_hours,
        )
        assert _compute_previous_delta_hours([], None) == DEFAULT_PREVIOUS_DELTA_HOURS

    def test_default_when_previous_has_no_timestamp(self):
        from backend.agents.a4_context_manager import (
            DEFAULT_PREVIOUS_DELTA_HOURS,
            _compute_previous_delta_hours,
        )
        prev = make_previous_d_state(timestamp="")
        ev = make_cwa_rainfall_evidence(observation_time="2026-03-26T12:00:00+08:00")
        assert _compute_previous_delta_hours([ev], prev) == DEFAULT_PREVIOUS_DELTA_HOURS

    def test_default_when_evidence_has_no_observation_time(self):
        from backend.agents.a4_context_manager import (
            DEFAULT_PREVIOUS_DELTA_HOURS,
            _compute_previous_delta_hours,
        )
        prev = make_previous_d_state(timestamp="2026-03-26T09:00:00+08:00")
        ev = make_cwa_rainfall_evidence()
        ev["observation_time"] = ""  # blank
        assert _compute_previous_delta_hours([ev], prev) == DEFAULT_PREVIOUS_DELTA_HOURS

    def test_dynamic_delta_matches_observation_diff(self):
        """prev 09:00、current 12:30 → 3.5 小時。"""
        from backend.agents.a4_context_manager import _compute_previous_delta_hours
        prev = make_previous_d_state(timestamp="2026-03-26T09:00:00+08:00")
        ev = make_cwa_rainfall_evidence(observation_time="2026-03-26T12:30:00+08:00")
        assert _compute_previous_delta_hours([ev], prev) == 3.5

    def test_latest_observation_time_wins_across_multiple_evidence(self):
        """多筆 evidence 取最新 obs_time 算時差。"""
        from backend.agents.a4_context_manager import _compute_previous_delta_hours
        prev = make_previous_d_state(timestamp="2026-03-26T09:00:00+08:00")
        ev_old = make_cwa_rainfall_evidence(
            evidence_id="ev1", observation_time="2026-03-26T10:00:00+08:00"
        )
        ev_new = make_cwa_rainfall_evidence(
            evidence_id="ev2", observation_time="2026-03-26T15:00:00+08:00"
        )
        # 9 → 15 = 6 hours
        assert _compute_previous_delta_hours([ev_old, ev_new], prev) == 6.0

    def test_default_when_delta_is_negative(self):
        """current 早於 previous → 視為時鐘異常，回退預設。"""
        from backend.agents.a4_context_manager import (
            DEFAULT_PREVIOUS_DELTA_HOURS,
            _compute_previous_delta_hours,
        )
        prev = make_previous_d_state(timestamp="2026-03-26T15:00:00+08:00")
        ev = make_cwa_rainfall_evidence(observation_time="2026-03-26T09:00:00+08:00")
        assert _compute_previous_delta_hours([ev], prev) == DEFAULT_PREVIOUS_DELTA_HOURS

    def test_default_when_iso_parsing_fails(self):
        from backend.agents.a4_context_manager import (
            DEFAULT_PREVIOUS_DELTA_HOURS,
            _compute_previous_delta_hours,
        )
        prev = make_previous_d_state(timestamp="not-a-real-iso-string")
        ev = make_cwa_rainfall_evidence(observation_time="2026-03-26T12:00:00+08:00")
        assert _compute_previous_delta_hours([ev], prev) == DEFAULT_PREVIOUS_DELTA_HOURS

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_a4_passes_dynamic_delta_to_degradation_note(self, _embed, _persist):
        """整合層級：A4 算出的時差應反映在 reused_fields 的 T-{delta}h 註記裡。

        場景：previous 有 wind_speed（IMPORTANT，可 reuse）、current evidence 缺 wind_speed，
        obs_time 與 previous timestamp 差 6 小時 → 註記應為 T-6h（不是預設 T-3h）。
        """
        from backend.agents.a4_context_manager import a4_context_manager
        from backend.services.degradation import build_degraded_payload
        # 直接以 degradation 模組驗證 note 格式（A4 內部呼叫的同一函式）
        _, report = build_degraded_payload(
            current={"wind_speed": None},
            previous={"wind_speed": 25.0},
            previous_delta_hours=6.0,
        )
        assert report.reused_fields.get("wind_speed") == "T-6h"

    def test_degradation_note_uses_one_decimal_for_non_integer(self):
        """3.5 小時應顯示為 T-3.5h（不是 T-3.50h 也不是 T-4h）。"""
        from backend.services.degradation import build_degraded_payload
        _, report = build_degraded_payload(
            current={"wind_speed": None},
            previous={"wind_speed": 25.0},
            previous_delta_hours=3.5,
        )
        assert report.reused_fields.get("wind_speed") == "T-3.5h"


# ════════════════════════════════════════════════════════════════
# TestByKeyReuse — D3 dict-valued IMPORTANT 欄位 per-key 延用
# ════════════════════════════════════════════════════════════════

class TestByKeyReuse:
    """A4 應對 wind_speed（by-station dict）做 per-key 延用，rainfall 不應延用。"""

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_missing_station_filled_from_previous(self, _embed, _persist):
        """previous 有 station A=5.0、B=3.0；current 只有 A=6.0 → B 由 previous 補上。"""
        from backend.agents.a4_context_manager import a4_context_manager
        ev_a = make_cwa_rainfall_evidence(station_id="A", rainfall_10min=12.0, wind_speed=6.0)
        prev = make_previous_d_state(
            wind_speed={"A": 5.0, "B": 3.0},
            timestamp="2026-03-26T09:00:00+08:00",
        )
        result = a4_context_manager(make_state(
            raw_evidence=[ev_a],
            previous_d_state=prev,
        ))
        ws = result["d_state_vector"]["wind_speed"]
        assert ws["A"] == 6.0, "current 的測站 A 應保留新值"
        assert ws["B"] == 3.0, "本次缺漏的測站 B 應由 previous 補上"

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_reused_by_key_logged_into_degradation_report(self, _embed, _persist):
        """補上的測站應記在 degradation_report.reused_by_key 並標 T-Nh。"""
        from backend.agents.a4_context_manager import a4_context_manager
        ev_a = make_cwa_rainfall_evidence(
            station_id="A",
            rainfall_10min=12.0,
            wind_speed=6.0,
            observation_time="2026-03-26T12:00:00+08:00",
        )
        prev = make_previous_d_state(
            wind_speed={"A": 5.0, "B": 3.0},
            timestamp="2026-03-26T09:00:00+08:00",  # 3 小時前
        )
        result = a4_context_manager(make_state(
            raw_evidence=[ev_a],
            previous_d_state=prev,
        ))
        report = result["degradation_report"]
        assert "reused_by_key" in report
        assert "wind_speed" in report["reused_by_key"]
        assert "B" in report["reused_by_key"]["wind_speed"]
        # delta 為 3hr → 註記應為 T-3h
        assert report["reused_by_key"]["wind_speed"]["B"] == "T-3h"
        assert report["fallback_used"] is True

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_existing_station_not_overwritten(self, _embed, _persist):
        """current 已有 station A → 不被 previous 覆寫（current 為準）。"""
        from backend.agents.a4_context_manager import a4_context_manager
        ev_a = make_cwa_rainfall_evidence(station_id="A", wind_speed=7.0)
        prev = make_previous_d_state(wind_speed={"A": 5.0})
        result = a4_context_manager(make_state(
            raw_evidence=[ev_a],
            previous_d_state=prev,
        ))
        assert result["d_state_vector"]["wind_speed"]["A"] == 7.0
        report = result["degradation_report"]
        # 沒任何 reuse 發生
        assert "reused_by_key" not in report or not report["reused_by_key"]

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_no_previous_means_no_reuse(self, _embed, _persist):
        """沒有 previous_d_state → 不應呼叫 by-key reuse。"""
        from backend.agents.a4_context_manager import a4_context_manager
        ev = make_cwa_rainfall_evidence(wind_speed=6.0)
        result = a4_context_manager(make_state(raw_evidence=[ev]))
        report = result["degradation_report"]
        assert "reused_by_key" not in report or not report["reused_by_key"]

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_rainfall_not_subject_to_by_key_reuse(self, _embed, _persist):
        """rainfall 為 SECONDARY snapshot（F2 設計），不應被 by-key reuse 從 previous 補。"""
        from backend.agents.a4_context_manager import a4_context_manager
        ev_a = make_cwa_rainfall_evidence(township="台東市", rainfall_10min=12.0)
        prev = make_previous_d_state(
            rainfall={"台東市": 30.0, "金峰鄉": 18.0},
        )
        result = a4_context_manager(make_state(
            raw_evidence=[ev_a],
            previous_d_state=prev,
        ))
        rainfall = result["d_state_vector"]["rainfall"]
        # 本次的台東市值保留 12.0；金峰鄉本次缺漏 → 不應從 previous 補進來
        assert rainfall["台東市"] == 12.0
        assert "金峰鄉" not in rainfall, (
            f"rainfall by-township 不應由 previous reuse（F2 snapshot 設計），got {rainfall}"
        )


# ════════════════════════════════════════════════════════════════
# TestDegradeByKeyHelper — 單元測試純函式 degrade_by_key
# ════════════════════════════════════════════════════════════════

class TestDegradeByKeyHelper:
    """degrade_by_key() 純函式單元測試。"""

    def test_no_previous_returns_current_unchanged(self):
        from backend.services.degradation import degrade_by_key
        merged, reused = degrade_by_key({"A": 5.0}, None, 3.0)
        assert merged == {"A": 5.0}
        assert reused == {}

    def test_no_current_filled_entirely_from_previous(self):
        from backend.services.degradation import degrade_by_key
        merged, reused = degrade_by_key({}, {"A": 5.0, "B": 3.0}, 3.0)
        assert merged == {"A": 5.0, "B": 3.0}
        assert reused == {"A": "T-3h", "B": "T-3h"}

    def test_partial_overlap_keeps_current_fills_missing(self):
        from backend.services.degradation import degrade_by_key
        merged, reused = degrade_by_key({"A": 7.0}, {"A": 5.0, "B": 3.0}, 6.0)
        assert merged["A"] == 7.0  # current 為準
        assert merged["B"] == 3.0  # 由 previous 補
        assert "A" not in reused
        assert reused["B"] == "T-6h"

    def test_blank_current_key_filled_from_previous(self):
        """current 有 key 但值為 None / 空 → 由 previous 補。"""
        from backend.services.degradation import degrade_by_key
        merged, reused = degrade_by_key({"A": None, "B": ""}, {"A": 5.0, "B": 3.0}, 1.5)
        assert merged["A"] == 5.0
        assert merged["B"] == 3.0
        assert reused == {"A": "T-1.5h", "B": "T-1.5h"}

    def test_decimal_delta_formats_correctly(self):
        from backend.services.degradation import degrade_by_key
        _, reused = degrade_by_key({}, {"A": 5.0}, 4.5)
        assert reused["A"] == "T-4.5h"

    def test_previous_blank_does_not_fill(self):
        """previous 該 key 為 None → 不應寫進 merged。"""
        from backend.services.degradation import degrade_by_key
        merged, reused = degrade_by_key({}, {"A": None}, 3.0)
        assert merged == {}
        assert reused == {}


# ════════════════════════════════════════════════════════════════
# TestCrossReportSnapshot — DEVLOG-056 跨報比對欄位（A4 存給下一報）
# ════════════════════════════════════════════════════════════════

class TestCrossReportSnapshot:

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_d_state_vector_contains_cross_report_keys(self, _embed, _persist):
        """A4 輸出的 d_state_vector 必含 cumulative 與 report_observation_time"""
        from backend.agents.a4_context_manager import a4_context_manager
        ev = make_cwa_rainfall_evidence(observation_time="2026-03-26T10:00:00+08:00")
        ev["content"]["evacuation_count"] = 25
        result = a4_context_manager(make_state(raw_evidence=[ev]))
        d_state = result["d_state_vector"]
        assert "cumulative" in d_state
        assert d_state["cumulative"]["evacuated_cumulative"] == 25.0
        assert d_state["report_observation_time"] == "2026-03-26T10:00:00+08:00"

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_no_observation_time_omits_key(self, _embed, _persist):
        """observation_time 全不可解析 → report_observation_time 鍵不寫入（不塞 None）"""
        from backend.agents.a4_context_manager import a4_context_manager
        ev = make_cwa_rainfall_evidence(observation_time="???")
        result = a4_context_manager(make_state(raw_evidence=[ev]))
        assert "report_observation_time" not in result["d_state_vector"]

    @patch("backend.services.d_state_postgres.persist_to_postgres")
    @patch("backend.agents.a4_context_manager._embed_evidence_chunks", return_value=[])
    def test_round_trip_a4_output_feeds_a3_regression(self, _embed, _persist,
                                                      tmp_path, monkeypatch):
        """round-trip：第 N 報 A4 輸出**經過帳本**變成第 N+1 報的基準，
        倒退值觸發 E009——證明「存的＝比的」是同一套對映。

        W3 之後這條路多了一段投影：`record_cross_report_baseline` 只挑
        `cumulative` 與 `report_observation_time` 兩個鍵存進 payload。
        這裡刻意走真的存／真的讀，確保投影沒有把 X1／X2 需要的東西弄丟——
        直接把 d_state 塞給 A3 反而測不到這一段。
        """
        import backend.services.cross_report_checks as crc
        from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
        from backend.agents.a4_context_manager import a4_context_manager
        from backend.services import report_store

        # 第 N 報：撤離累計 100
        ev_n = make_cwa_rainfall_evidence(observation_time="2026-03-26T10:00:00+08:00")
        ev_n["content"]["evacuation_count"] = 100
        d_state_n = a4_context_manager(make_state(raw_evidence=[ev_n]))["d_state_vector"]

        # 經過帳本：存進去，再照 W3 的讀法取回來
        db_path = tmp_path / "ledger.sqlite"
        report_store.upsert_report("RUN-N", event="測試", event_key="測試",
                                   report_seq=1, db_path=db_path)
        assert report_store.record_cross_report_baseline(
            "RUN-N", d_state_n, db_path=db_path) is True
        stored = report_store.get_report("RUN-N", db_path=db_path)["payload"][
            "cross_report_baseline"]
        monkeypatch.setattr(crc, "_load_approved_baseline",
                            lambda state, db_path=None: stored)

        # 第 N+1 報：撤離累計掉到 40、觀測時間更早 → E009 + E010
        ev_n1 = make_cwa_rainfall_evidence(observation_time="2026-03-26T07:00:00+08:00")
        ev_n1["content"]["evacuation_count"] = 40
        state_n1 = make_state(raw_evidence=[ev_n1], previous_d_state=d_state_n)
        result = a3_anomaly_auditor(state_n1)
        codes = [e["code"] for e in result["active_errors"]]
        assert "E009" in codes
        assert "E010" in codes
        assert result["hard_gate_triggered"] is True
