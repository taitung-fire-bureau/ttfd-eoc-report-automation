"""WP7：來源政策**真串接**進正式 run_pipeline。

與 `tests/unit/test_pipeline_board_enrich.py` 的分工：
- 那裡驗 `enrich_state_from_board` 的單元行為。
- 這裡刻意**不 stub** `enrich_state_from_board`，只 stub 更底層的看板載入、EMIC
  取數與 LLM 相依節點（A3～Agent B），確保 source_policy 的四種判定、九欄來源、
  衝突與降級真的在正式產報路徑上跑完並落帳。
"""
from __future__ import annotations

import sqlite3

import pytest

import backend.scripts.run_pipeline as rp
from backend.services import pipeline_board_enrich as pbe
from backend.services.board_export import EocOpenStatus

_BOARD_STATE = {
    "run_id": "測試颱風",
    "report_seq": 3,
    "river_levels": [{"name": "卑南溪", "station": "台東大橋"}],
    "emergency_setup": {"level1": ["臺東市"]},
    "equipment_dispatch": [{"鄉鎮市": "臺東市", "消防人": 17, "消防車": 8}],
}

_EMIC_TOTAL = {
    "鄉鎮市": "臺東縣（EMIC）",
    **{field: 0 for field in pbe._DISPATCH_FIELDS},
    "搶救人數": 2, "消防人": 500, "消防車": 215,
    "rpt_time": "2026-08-27T09:00:00",
}


class _EmicCounter:
    """把「看板正常時不得呼叫 EMIC」變成可斷言的事實，而不是靠人眼看程式。"""

    def __init__(self, payload=None):
        self.calls = 0
        self._payload = payload

    def __call__(self, timeout=10):
        self.calls += 1
        if self._payload is None:
            return None
        return dict(self._payload)


def _patch_board(monkeypatch, *, board_state=_BOARD_STATE, source="db", emic=None):
    """只 stub 看板 I/O 與 EMIC 取數；enrich 與 source_policy 全走真實程式碼。"""
    monkeypatch.delenv("EOC_PIPELINE_BOARD_ENRICH", raising=False)
    monkeypatch.delenv("EOC_EMIC_DISPATCH_FALLBACK", raising=False)

    counter = _EmicCounter(emic)
    import backend.services.emic_dispatch as emic_dispatch
    monkeypatch.setattr(emic_dispatch, "fetch_a3_taitung_total", counter)

    monkeypatch.setattr(
        pbe, "load_tables_with_fallback",
        lambda: ({"eventheader": []}, {"source_used": source, "fallback_reason": None}),
    )
    monkeypatch.setattr(
        pbe, "eoc_open_status_from_tables",
        lambda tables, **k: EocOpenStatus(is_open=True, event_id=27, latest_report_iso=None),
    )
    monkeypatch.setattr(pbe, "latest_event_seq", lambda tables: ("測試颱風", 3, 27))
    monkeypatch.setattr(
        pbe, "build_state",
        lambda tables, title, seq, header_id=None, **kwargs: dict(board_state),
    )
    return counter


def _patch_llm_nodes(monkeypatch):
    """A3～Agent B 相依 Ollama／嵌入模型，整合測試一律以固定輸出取代。"""
    monkeypatch.setattr(
        "backend.agents.a3_anomaly_auditor.a3_anomaly_auditor",
        lambda state: {"active_errors": [], "hard_gate_triggered": False},
    )
    monkeypatch.setattr(
        "backend.agents.a4_context_manager.a4_context_manager",
        lambda state: {
            "d_state_vector": {"rainfall": {}},
            "diff_log": [],
            "evidence_chunks": [],
            "degradation_report": {"fallback_used": False},
        },
    )
    monkeypatch.setattr(
        "backend.agents.format_validation_gate.format_validation_gate",
        lambda state: {
            "format_gate_passed": True,
            "format_gate_failures": [],
            "format_gate_verdict": "PASS",
        },
    )
    monkeypatch.setattr(
        "backend.agents.a5_drafting_specialist.a5_drafting_specialist",
        lambda state: {"draft_report": {
            "title": "測試報告",
            "body": "正文不因來源政策改變",
            "generated_at": "2026-08-27T09:02:00+08:00",
        }},
    )
    monkeypatch.setattr(
        "backend.agents.agent_b_scorer.agent_b_scorer",
        lambda state: {
            "scorecard": {"verdict": "PASS", "redo_flag": False},
            "human_review_required": False,
            "retry_count": 0,
        },
    )


def _source_of(result, system):
    return next(
        (s for s in result["reportSources"] if s["source_system"] == system), None
    )


# ── 主來源正常：不得無聲被 EMIC 覆蓋 ────────────────────────────

def test_board_healthy_uses_primary_and_never_calls_emic(monkeypatch):
    counter = _patch_board(monkeypatch)
    _patch_llm_nodes(monkeypatch)

    result = rp.run_pipeline({"runId": "RUN-WP7-PRIMARY", "data": {}})

    assert result["stoppedAt"] == "complete"
    assert result["boardEnrichment"]["equipmentDispatchSource"] == "board"
    board = _source_of(result, "TTFD_BOARD_DB")
    assert board is not None and board["source_mode"] == "primary"
    assert board["workflow_run_id"] == "RUN-WP7-PRIMARY"
    assert _source_of(result, "EMIC_A3") is None
    assert counter.calls == 0  # 政策核心：主來源正常時一次都不打 EMIC
    assert result["sourceConflicts"] == []


# ── 主欄位缺漏：EMIC 補位並留完整稽核 ───────────────────────────

def test_board_missing_dispatch_falls_back_to_emic_with_full_audit(monkeypatch):
    board = {k: v for k, v in _BOARD_STATE.items() if k != "equipment_dispatch"}
    counter = _patch_board(monkeypatch, board_state=board, emic=_EMIC_TOTAL)
    _patch_llm_nodes(monkeypatch)

    result = rp.run_pipeline({"runId": "RUN-WP7-FALLBACK", "data": {}})

    assert counter.calls == 1
    assert result["boardEnrichment"]["equipmentDispatchSource"] == "emic"
    emic = _source_of(result, "EMIC_A3")
    assert emic is not None
    assert emic["source_mode"] == "fallback"
    assert "trigger=missing" in emic["fallback_reason"]
    assert emic["source_locator"].endswith("ERA2_A3.json")
    assert emic["source_record_id"].startswith("ERA2_A3#臺東縣#")
    assert emic["observation_time"].startswith("2026-08-27T09:00:00")
    assert emic["fetched_at"]
    assert emic["workflow_run_id"] == "RUN-WP7-FALLBACK"


# ── 兩來源衝突：保留主來源、另存 EMIC、要求人工複核 ──────────────

def test_conflict_keeps_board_value_and_forces_human_review(monkeypatch):
    counter = _patch_board(monkeypatch)
    _patch_llm_nodes(monkeypatch)

    result = rp.run_pipeline({
        "runId": "RUN-WP7-CONFLICT",
        "data": {},
        "emicEquipmentDispatchCountyTotal": dict(_EMIC_TOTAL),
    })

    assert counter.calls == 0  # 勾稽用的是上游帶入值，仍不主動打 EMIC
    assert result["boardEnrichment"]["equipmentDispatchSource"] == "board"
    conflict = result["sourceConflicts"][0]
    assert conflict["topic"] == "equipment_dispatch"
    assert conflict["primary_source"]["source_system"] == "TTFD_BOARD_DB"
    assert conflict["secondary_source"]["source_system"] == "EMIC_A3"
    assert conflict["requires_human_review"] is True
    # Agent B 給 PASS，仍必須因來源衝突退人工
    assert result["scorecard"]["verdict"] == "PASS"
    assert result["humanReviewRequired"] is True
    assert result["draftReport"]["body"] == "正文不因來源政策改變"


# ── 兩來源都失效：明確降級，不造假來源 ──────────────────────────

def test_both_sources_unavailable_degrades_without_fabricating(monkeypatch):
    board = {k: v for k, v in _BOARD_STATE.items() if k != "equipment_dispatch"}
    counter = _patch_board(monkeypatch, board_state=board, emic=None)
    _patch_llm_nodes(monkeypatch)

    result = rp.run_pipeline({"runId": "RUN-WP7-DOWN", "data": {}})

    assert counter.calls == 1
    assert result["boardEnrichment"]["equipmentDispatchSource"] == "none"
    assert "柒章將全 0" in result["boardEnrichment"]["warning"]
    assert _source_of(result, "EMIC_A3") is None
    degradation = result["sourceDegradations"][0]
    assert degradation["item"] == "equipment_dispatch"
    assert degradation["status"] == "no_source_available"
    assert degradation["trigger"] == "missing"


# ── 帳本：實際採用來源與降級警示都要落地並帶 run_id ────────────────

@pytest.fixture
def ledger_db(tmp_path, monkeypatch):
    path = tmp_path / "eoc.sqlite"
    monkeypatch.setenv("EOC_RUN_LEDGER", "on")
    monkeypatch.setenv("EOC_SQLITE_PATH", str(path))
    return path


def _rows(path, sql, args):
    with sqlite3.connect(str(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql, args)]


def test_ledger_records_emic_usage_with_run_id(monkeypatch, ledger_db):
    board = {k: v for k, v in _BOARD_STATE.items() if k != "equipment_dispatch"}
    _patch_board(monkeypatch, board_state=board, emic=_EMIC_TOTAL)
    _patch_llm_nodes(monkeypatch)

    rp.run_pipeline({"runId": "RUN-WP7-LEDGER", "data": {}})

    steps = _rows(
        ledger_db,
        "SELECT step_name, payload FROM run_steps WHERE run_id = ? AND step_name LIKE ?",
        ("RUN-WP7-LEDGER", "source_usage:%"),
    )
    assert steps, "EMIC 補位必須在 run_steps 留下實際來源"
    assert steps[0]["step_name"] == "source_usage:equipment_dispatch:1"
    assert "EMIC_A3" in steps[0]["payload"]
    assert "trigger=missing" in steps[0]["payload"]
    assert "RUN-WP7-LEDGER" in steps[0]["payload"]


def test_ledger_records_degradation_alarm_e011(monkeypatch, ledger_db):
    board = {k: v for k, v in _BOARD_STATE.items() if k != "equipment_dispatch"}
    _patch_board(monkeypatch, board_state=board, emic=None)
    _patch_llm_nodes(monkeypatch)

    rp.run_pipeline({"runId": "RUN-WP7-E011", "data": {}})

    alarms = _rows(
        ledger_db,
        "SELECT alarm_type, code, severity, detail FROM run_alarms WHERE run_id = ?",
        ("RUN-WP7-E011",),
    )
    codes = [a["code"] for a in alarms]
    assert "E011" in codes, f"兩來源皆失效必須落 run_alarms，實得 {codes}"
    e011 = next(a for a in alarms if a["code"] == "E011")
    assert e011["alarm_type"] == "source_degradation"
    assert e011["severity"] == "P2"
    assert "no_source_available" in e011["detail"]


def test_ledger_off_still_writes_mandatory_numeric_audit(monkeypatch, tmp_path):
    """一般流程 ledger 可關，但數值來源、檢核與發布狀態仍須強制落帳。"""
    path = tmp_path / "eoc.sqlite"
    monkeypatch.setenv("EOC_SQLITE_PATH", str(path))
    monkeypatch.delenv("EOC_RUN_LEDGER", raising=False)
    board = {k: v for k, v in _BOARD_STATE.items() if k != "equipment_dispatch"}
    _patch_board(monkeypatch, board_state=board, emic=None)
    _patch_llm_nodes(monkeypatch)

    result = rp.run_pipeline({"runId": "RUN-WP7-OFF", "data": {}})

    assert result["sourceDegradations"]  # 判定照跑
    assert path.exists()
    with sqlite3.connect(path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM reports WHERE run_id='RUN-WP7-OFF'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM report_value_checks WHERE run_id='RUN-WP7-OFF'"
        ).fetchone()[0] > 0
        # 可選的一般 workflow step ledger 仍維持關閉。
        assert conn.execute(
            "SELECT COUNT(*) FROM run_steps WHERE run_id='RUN-WP7-OFF'"
        ).fetchone()[0] == 0
