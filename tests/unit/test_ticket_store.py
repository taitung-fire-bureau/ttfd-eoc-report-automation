"""Unit tests for backend.services.ticket_store（TODO-B6）。

「異常 ticket 系統 + 修復流程正式化」之實作驗證。
"""
from __future__ import annotations

import json

import pytest

from datetime import datetime, timedelta, timezone

from backend.services.ticket_store import (
    FixAction,
    FixActionType,
    SLA_HOURS,
    Ticket,
    TicketSource,
    TicketStatus,
    TicketStore,
    compute_sla_due,
    create_ticket_from_a6_modify,
    create_ticket_from_a6_reject,
    create_ticket_from_agent_b_redo_exhausted,
    create_ticket_from_hard_gate,
    is_ticket_overdue,
)

TZ_TAIPEI = timezone(timedelta(hours=8))


# ── 基本 IO ───────────────────────────────────────────────


def test_store_creates_empty_file_on_init(tmp_path):
    p = tmp_path / "tickets.json"
    TicketStore(p)
    assert p.exists()
    assert json.loads(p.read_text(encoding="utf-8")) == []


def test_create_persists_ticket(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t = store.create(
        source=TicketSource.HARD_GATE,
        severity="P2",
        class_="A",
        title="test",
        description="desc",
        run_id="RUN-1",
    )
    assert t.id.startswith("TKT-")
    assert t.status == TicketStatus.OPEN.value
    # 重新載入應仍存在
    again = store.get(t.id)
    assert again is not None
    assert again.run_id == "RUN-1"


def test_get_unknown_returns_none(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    assert store.get("TKT-NONE") is None


def test_create_with_all_optional_fields(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t = store.create(
        source="hard_gate",   # 接受 str
        severity="P1",
        class_="A",
        title="t",
        description="d",
        error_codes=["E001", "E007"],
        evidence_ids=["EVD-1", "EVD-2"],
        assignees=["reviewer_a"],
    )
    assert t.error_codes == ["E001", "E007"]
    assert t.evidence_ids == ["EVD-1", "EVD-2"]
    assert t.assignees == ["reviewer_a"]


# ── List filters ──────────────────────────────────────────


def test_list_filters_by_status(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t1 = store.create(source=TicketSource.HARD_GATE, severity="P1", class_="A",
                      title="t1", description="d")
    store.transition(t1.id, TicketStatus.CLOSED, actor="x")
    store.create(source=TicketSource.HARD_GATE, severity="P2", class_="B",
                 title="t2", description="d")
    open_list = store.list_tickets(status=TicketStatus.OPEN)
    closed_list = store.list_tickets(status=TicketStatus.CLOSED)
    assert len(open_list) == 1
    assert len(closed_list) == 1


def test_list_filters_by_run_id_and_class(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    store.create(source=TicketSource.HARD_GATE, severity="P1", class_="A",
                 title="t1", description="d", run_id="RUN-1")
    store.create(source=TicketSource.HARD_GATE, severity="P2", class_="B",
                 title="t2", description="d", run_id="RUN-2")
    assert len(store.list_tickets(run_id="RUN-1")) == 1
    assert len(store.list_tickets(class_="B")) == 1
    assert len(store.list_tickets(run_id="RUN-1", class_="B")) == 0


def test_list_filters_by_source_accepts_enum_and_str(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    store.create(source=TicketSource.HARD_GATE, severity="P1", class_="A",
                 title="t", description="d")
    store.create(source=TicketSource.A6_REJECT, severity="P2", class_="D",
                 title="t", description="d")
    assert len(store.list_tickets(source=TicketSource.HARD_GATE)) == 1
    assert len(store.list_tickets(source="a6_reject")) == 1


# ── add_action + status 推進 ──────────────────────────────


def test_assign_action_moves_open_to_in_progress(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t = store.create(source=TicketSource.HARD_GATE, severity="P2", class_="A",
                     title="t", description="d")
    updated = store.add_action(t.id, FixAction(
        action_type=FixActionType.ASSIGN.value,
        actor="admin_chen",
        description="指派 reviewer_lin",
    ))
    assert updated.status == TicketStatus.IN_PROGRESS.value
    assert len(updated.fix_actions) == 1
    assert updated.fix_actions[0]["actor"] == "admin_chen"


def test_correct_action_moves_in_progress_to_fixed(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t = store.create(source=TicketSource.HARD_GATE, severity="P2", class_="A",
                     title="t", description="d")
    store.add_action(t.id, FixAction(
        action_type=FixActionType.ASSIGN.value, actor="x", description="指派"))
    updated = store.add_action(t.id, FixAction(
        action_type=FixActionType.CORRECT.value, actor="x", description="已修正",
        evidence_before="A123456789", evidence_after="○○○○○○○○○○"))
    assert updated.status == TicketStatus.FIXED.value


def test_verify_then_release_closes_ticket(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t = store.create(source=TicketSource.HARD_GATE, severity="P2", class_="A",
                     title="t", description="d")
    for action_type in [
        FixActionType.ASSIGN.value,
        FixActionType.CORRECT.value,
        FixActionType.VERIFY.value,
        FixActionType.RELEASE_GATE.value,
    ]:
        store.add_action(t.id, FixAction(action_type=action_type, actor="x", description=""))
    final = store.get(t.id)
    assert final.status == TicketStatus.CLOSED.value
    assert final.closed_at is not None
    assert len(final.fix_actions) == 4


def test_unknown_action_keeps_status(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t = store.create(source=TicketSource.HARD_GATE, severity="P2", class_="A",
                     title="t", description="d")
    updated = store.add_action(t.id, FixAction(
        action_type="non_standard", actor="x", description=""))
    assert updated.status == TicketStatus.OPEN.value  # 規則無對應 → 保持


def test_add_action_unknown_ticket_returns_none(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    result = store.add_action("TKT-NONE", FixAction(
        action_type="comment", actor="x", description=""))
    assert result is None


# ── transition 直接設定 ────────────────────────────────────


def test_transition_writes_comment_action(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t = store.create(source=TicketSource.HARD_GATE, severity="P2", class_="A",
                     title="t", description="d")
    updated = store.transition(t.id, TicketStatus.FIXED, actor="reviewer",
                               reason="人工已驗證")
    assert updated.status == TicketStatus.FIXED.value
    assert len(updated.fix_actions) == 1
    assert "FIXED" in updated.fix_actions[0]["description"] or "fixed" in updated.fix_actions[0]["description"]


def test_transition_to_closed_sets_closed_at(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t = store.create(source=TicketSource.HARD_GATE, severity="P2", class_="A",
                     title="t", description="d")
    updated = store.transition(t.id, TicketStatus.CLOSED, actor="x")
    assert updated.closed_at is not None


def test_transition_rejects_invalid_status(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t = store.create(source=TicketSource.HARD_GATE, severity="P2", class_="A",
                     title="t", description="d")
    with pytest.raises(ValueError):
        store.transition(t.id, "weird_status", actor="x")


# ── 自動建單輔助：Hard Gate ────────────────────────────────


def test_hard_gate_helper_picks_highest_severity(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    errors = [
        {"code": "E003", "severity": "P2", "class_": "B", "description": "時間倒置", "resolved": False},
        {"code": "E001", "severity": "P1", "class_": "A", "description": "上游連線失敗", "resolved": False},
        {"code": "E007", "severity": "P3", "class_": "A", "description": "schema drift warn", "resolved": False},
    ]
    t = create_ticket_from_hard_gate(run_id="RUN-1", active_errors=errors, store=store)
    assert t.severity == "P1"
    assert t.class_ == "A"
    assert set(t.error_codes) == {"E001", "E003", "E007"}


def test_hard_gate_helper_ignores_resolved_errors(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    errors = [
        {"code": "E001", "severity": "P1", "class_": "A", "description": "已解", "resolved": True},
        {"code": "E003", "severity": "P2", "class_": "B", "description": "未解", "resolved": False},
    ]
    t = create_ticket_from_hard_gate(run_id="RUN-1", active_errors=errors, store=store)
    assert t.severity == "P2"
    assert t.error_codes == ["E003"]


def test_hard_gate_helper_no_unresolved_returns_none(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    errors = [
        {"code": "E001", "severity": "P1", "class_": "A", "description": "已解", "resolved": True},
    ]
    result = create_ticket_from_hard_gate(run_id="RUN-1", active_errors=errors, store=store)
    assert result is None


def test_hard_gate_helper_empty_errors_returns_none(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    result = create_ticket_from_hard_gate(run_id="RUN-1", active_errors=[], store=store)
    assert result is None


# ── 自動建單輔助：A6 reject / modify / Agent B redo ──────


def test_a6_reject_helper_creates_p2_d_class(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t = create_ticket_from_a6_reject(
        run_id="RUN-1",
        reviewer_id="reviewer_lin",
        reason="撤離數據不一致",
        store=store,
    )
    assert t.severity == "P2"
    assert t.class_ == "D"
    assert t.source == TicketSource.A6_REJECT.value
    assert "reviewer_lin" in t.assignees


def test_a6_modify_helper_creates_p3_d_class(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t = create_ticket_from_a6_modify(
        run_id="RUN-1",
        reviewer_id="reviewer_chen",
        diff_summary="撤離 50→52 人",
        store=store,
    )
    assert t.severity == "P3"
    assert t.class_ == "D"


def test_agent_b_redo_helper_creates_p2_c_class(tmp_path):
    store = TicketStore(tmp_path / "tickets.json")
    t = create_ticket_from_agent_b_redo_exhausted(
        run_id="RUN-1",
        retry_count=3,
        last_score={"overall_weighted_score": 0.72},
        store=store,
    )
    assert t.severity == "P2"
    assert t.class_ == "C"
    assert "3" in t.title


# ── singleton ─────────────────────────────────────────────


def test_default_store_singleton(tmp_path, monkeypatch):
    """get_default_store 應為 process 級 singleton。"""
    from backend.services import ticket_store as ts
    monkeypatch.setattr(ts, "_DEFAULT_STORE_PATH", tmp_path / "tickets.json")
    ts.reset_default_store()
    a = ts.get_default_store()
    b = ts.get_default_store()
    assert a is b


# ── B6 §9.6 SLA ──────────────────────────────────────────


def test_sla_hours_default_values():
    assert SLA_HOURS["P1"] == 2.0
    assert SLA_HOURS["P2"] == 8.0
    assert SLA_HOURS["P3"] == 48.0
    assert SLA_HOURS["P4"] == 168.0


def test_compute_sla_due_p1_adds_2_hours():
    due = compute_sla_due("P1", "2026-05-15T10:00:00+08:00")
    assert "2026-05-15T12:00:00" in due


def test_compute_sla_due_unknown_severity_returns_none():
    assert compute_sla_due("PX", "2026-05-15T10:00:00+08:00") is None


def test_compute_sla_due_invalid_iso_returns_none():
    assert compute_sla_due("P1", "not-iso") is None


def test_is_overdue_for_open_ticket_past_sla():
    """P1 ticket 建立 3 hr 前（SLA=2hr）→ 應 overdue。"""
    created = datetime.now(TZ_TAIPEI) - timedelta(hours=3)
    ticket = {
        "status": "open",
        "severity": "P1",
        "created_at": created.isoformat(),
    }
    assert is_ticket_overdue(ticket) is True


def test_is_overdue_for_open_ticket_within_sla():
    """P1 建立 1 hr 前（SLA=2hr）→ 不 overdue。"""
    created = datetime.now(TZ_TAIPEI) - timedelta(hours=1)
    ticket = {
        "status": "open",
        "severity": "P1",
        "created_at": created.isoformat(),
    }
    assert is_ticket_overdue(ticket) is False


def test_is_overdue_for_closed_ticket_returns_false():
    """closed ticket 永不 overdue。"""
    created = datetime.now(TZ_TAIPEI) - timedelta(hours=1000)
    ticket = {
        "status": "closed",
        "severity": "P1",
        "created_at": created.isoformat(),
    }
    assert is_ticket_overdue(ticket) is False


def test_is_overdue_p3_uses_48hr():
    """P3 SLA=48hr。建立 50 hr 前 → overdue；24 hr 前 → 不 overdue。"""
    past = datetime.now(TZ_TAIPEI) - timedelta(hours=50)
    recent = datetime.now(TZ_TAIPEI) - timedelta(hours=24)
    assert is_ticket_overdue({
        "status": "in_progress", "severity": "P3",
        "created_at": past.isoformat(),
    }) is True
    assert is_ticket_overdue({
        "status": "in_progress", "severity": "P3",
        "created_at": recent.isoformat(),
    }) is False


def test_is_overdue_with_now_injection():
    """now 可注入支援測試精確時間。"""
    created = "2026-05-15T10:00:00+08:00"
    # P2 SLA=8h；模擬 now 為 12:00（未到 18:00 SLA）
    now_within = datetime(2026, 5, 15, 12, 0, tzinfo=TZ_TAIPEI)
    now_past = datetime(2026, 5, 15, 19, 0, tzinfo=TZ_TAIPEI)
    ticket = {"status": "open", "severity": "P2", "created_at": created}
    assert is_ticket_overdue(ticket, now=now_within) is False
    assert is_ticket_overdue(ticket, now=now_past) is True


def test_is_overdue_unknown_severity_returns_false():
    ticket = {"status": "open", "severity": "PX", "created_at": datetime.now(TZ_TAIPEI).isoformat()}
    assert is_ticket_overdue(ticket) is False


def test_is_overdue_missing_created_at_returns_false():
    ticket = {"status": "open", "severity": "P1"}
    assert is_ticket_overdue(ticket) is False


def test_store_list_overdue(tmp_path):
    """TicketStore.list_overdue 只回傳逾期且未結案的。"""
    store = TicketStore(tmp_path / "tickets.json")
    # 建 3 張 ticket，手動改 created_at 模擬不同年齡
    t_old = store.create(source=TicketSource.HARD_GATE, severity="P1", class_="A",
                         title="old", description="d")
    t_new = store.create(source=TicketSource.HARD_GATE, severity="P1", class_="A",
                         title="new", description="d")
    # 手動改 t_old 為 5 hr 前
    import json
    raw = json.loads((tmp_path / "tickets.json").read_text(encoding="utf-8"))
    for r in raw:
        if r["id"] == t_old.id:
            r["created_at"] = (datetime.now(TZ_TAIPEI) - timedelta(hours=5)).isoformat()
    (tmp_path / "tickets.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    overdue = store.list_overdue()
    overdue_ids = {t.id for t in overdue}
    assert t_old.id in overdue_ids
    assert t_new.id not in overdue_ids


# ── 完整 lifecycle ─────────────────────────────────────────


def test_full_lifecycle_hard_gate_to_closed(tmp_path):
    """整個 5 階段流程：open → in_progress → fixed → verified → closed。"""
    store = TicketStore(tmp_path / "tickets.json")
    errors = [{"code": "E007", "severity": "P2", "class_": "A",
               "description": "CWA schema drift", "resolved": False}]
    t = create_ticket_from_hard_gate(run_id="RUN-1", active_errors=errors, store=store)
    assert t.status == TicketStatus.OPEN.value

    store.add_action(t.id, FixAction(action_type=FixActionType.ASSIGN.value,
                                     actor="admin", description="指派 wu"))
    store.add_action(t.id, FixAction(action_type=FixActionType.REFETCH.value,
                                     actor="wu", description="重抓 CWA"))
    store.add_action(t.id, FixAction(action_type=FixActionType.CORRECT.value,
                                     actor="wu", description="更新 schema",
                                     evidence_before="舊路徑", evidence_after="新路徑"))
    after_correct = store.get(t.id)
    assert after_correct.status == TicketStatus.FIXED.value

    store.add_action(t.id, FixAction(action_type=FixActionType.VERIFY.value,
                                     actor="reviewer", description="驗證通過"))
    after_verify = store.get(t.id)
    assert after_verify.status == TicketStatus.VERIFIED.value

    store.add_action(t.id, FixAction(action_type=FixActionType.RELEASE_GATE.value,
                                     actor="reviewer", description="解 gate"))
    final = store.get(t.id)
    assert final.status == TicketStatus.CLOSED.value
    assert final.closed_at is not None
    assert len(final.fix_actions) == 5
