from datetime import timedelta

from backend.isa.primitives import now_taipei
from backend.scripts.run_pipeline import run_pipeline
from backend.services import draft_manifest, report_store
from backend.services.diff_log_builder import _chunk_base
from tests.failure_injection._harness import patch_board, patch_ai_nodes, stub_a5, minimal_data
import pytest


def test_old_disaster_reaches_draft_but_needs_confirmation(monkeypatch):
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a5(monkeypatch, body="災情報告。")
    monkeypatch.setattr("backend.agents.a4_context_manager.a4_context_manager", lambda state: {
        "d_state_vector": {}, "diff_log": [],
        "evidence_chunks": [_chunk_base(e) for e in state["raw_evidence"]],
    })
    data = minimal_data()
    data["disasters"] = [{"category": "海域", "department": "海巡署", "content": "持續掌握。",
                           "timestamp": "old", "_source": {
                               "obsTime": (now_taipei() - timedelta(hours=30)).isoformat(),
                               "sourceSystem": "TTFD_BOARD_DB", "sourceMode": "primary"}}]
    result = run_pipeline({"data": data, "reportSeq": 1, "runId": "STALE-PIPE"})
    assert result["stoppedAt"] == "complete"
    assert result["formatGate"]["passed"]
    assert result["requiresHumanConfirmation"]
    assert any(r["code"] == "FMT-STALE-DISASTER" for r in result["humanConfirmationReasons"])
    body = result["draftReport"]["body"]
    assert "現況待人工確認" in body
    assert draft_manifest.get_draft("STALE-PIPE")["content"] == body
    with pytest.raises(draft_manifest.DraftMismatch):
        report_store.approve_report("STALE-PIPE", content=body)
    report_store.approve_report("STALE-PIPE", content=body, actor="tester", notes="已查證海巡署，狀況無變化")
