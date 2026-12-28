"""驗證 A6 對 ticket_store 的 opt-in hook（TODO-B6 wiring）。

reviewer_id 提供時自動建單；未提供時保持原本行為（用於既有 unit tests 不破壞）。
"""
from __future__ import annotations

from pathlib import Path

from backend.agents.a6_human_coordinator import apply_human_decision
from backend.services import ticket_store as ts
from backend.services.ticket_store import TicketSource, TicketStore


def _isolated_store(tmp_path: Path) -> TicketStore:
    """每個測試獨立目錄 — 避免污染預設 store 路徑。"""
    return ts.reset_default_store(tmp_path / "tickets.json")


def test_rejected_with_reviewer_creates_ticket(tmp_path):
    store = _isolated_store(tmp_path)
    state = {"run_id": "RUN-1", "draft_report": {"body": "草稿"}}
    patch = apply_human_decision(state, "rejected", reviewer_id="reviewer_chen")
    assert patch["human_decision"] == "rejected"
    tickets = store.list_tickets(source=TicketSource.A6_REJECT)
    assert len(tickets) == 1
    assert tickets[0].run_id == "RUN-1"
    assert "reviewer_chen" in tickets[0].assignees
    ts.reset_default_store()  # cleanup singleton


def test_modified_with_reviewer_creates_ticket(tmp_path):
    store = _isolated_store(tmp_path)
    state = {"run_id": "RUN-2", "draft_report": {"body": "原"}}
    apply_human_decision(
        state,
        {"decision": "modified", "modified_report": "改"},
        reviewer_id="reviewer_lin",
    )
    tickets = store.list_tickets(source=TicketSource.A6_MODIFY)
    assert len(tickets) == 1
    assert tickets[0].class_ == "D"
    ts.reset_default_store()


def test_rejected_without_reviewer_does_not_create_ticket(tmp_path):
    store = _isolated_store(tmp_path)
    state = {"run_id": "RUN-3", "draft_report": {"body": "草稿"}}
    apply_human_decision(state, "rejected")
    assert store.list_tickets() == []
    ts.reset_default_store()


def test_approved_does_not_create_ticket(tmp_path):
    """approved 不該建 reject/modify ticket（屬正常流）。"""
    store = _isolated_store(tmp_path)
    state = {"run_id": "RUN-4", "draft_report": {"body": "ok"}}
    apply_human_decision(state, "approved", reviewer_id="reviewer_lin")
    assert store.list_tickets() == []
    ts.reset_default_store()


def test_ticket_failure_does_not_block_a6_decision(tmp_path, monkeypatch):
    """ticket 系統壞掉時 A6 決定仍應正常回傳。"""
    _isolated_store(tmp_path)

    def _boom(*a, **kw):
        raise RuntimeError("disk full")
    monkeypatch.setattr(
        "backend.services.ticket_store.create_ticket_from_a6_reject", _boom
    )
    state = {"run_id": "RUN-5", "draft_report": {"body": "x"}}
    patch = apply_human_decision(state, "rejected", reviewer_id="reviewer_x")
    assert patch["human_decision"] == "rejected"
    ts.reset_default_store()
