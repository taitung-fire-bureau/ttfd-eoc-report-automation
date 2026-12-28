"""TicketStore 的 sqlite 後端測試（R2 #2 — Python 端）。

驗證 backend="sqlite" 的 CRUD 與 status 推進，且**並行 add_action 不丟更新**
（read-modify-write 改為單筆 row + BEGIN IMMEDIATE 交易）。
"""
from __future__ import annotations

import threading

from backend.services.ticket_store import (
    FixAction,
    FixActionType,
    TicketSource,
    TicketStatus,
    TicketStore,
)


def _store(tmp_path):
    return TicketStore(tmp_path / "eoc.sqlite", backend="sqlite")


def test_sqlite_create_and_get(tmp_path):
    store = _store(tmp_path)
    t = store.create(source=TicketSource.HARD_GATE, severity="P1", class_="A",
                     title="t", description="d", notify=False)
    got = store.get(t.id)
    assert got is not None
    assert got.id == t.id
    assert got.severity == "P1"
    assert got.status == TicketStatus.OPEN.value


def test_sqlite_list_and_filter(tmp_path):
    store = _store(tmp_path)
    store.create(source=TicketSource.HARD_GATE, severity="P1", class_="A",
                 title="a", description="d", notify=False)
    store.create(source=TicketSource.HARD_GATE, severity="P2", class_="B",
                 title="b", description="d", notify=False)
    assert len(store.list_tickets()) == 2
    assert len(store.list_tickets(class_="A")) == 1
    assert len(store.list_tickets(status=TicketStatus.OPEN)) == 2


def test_sqlite_add_action_advances_status(tmp_path):
    store = _store(tmp_path)
    t = store.create(source=TicketSource.HARD_GATE, severity="P2", class_="A",
                     title="t", description="d", notify=False)
    updated = store.add_action(t.id, FixAction(
        action_type=FixActionType.ASSIGN.value, actor="admin", description="指派"))
    assert updated is not None
    assert updated.status == TicketStatus.IN_PROGRESS.value
    assert len(updated.fix_actions) == 1


def test_sqlite_concurrent_add_action_no_lost_update(tmp_path):
    """並行對同一 ticket add_action，所有動作都應保留（sqlite 交易序列化 → 無 lost-update）。"""
    store = _store(tmp_path)
    t = store.create(source=TicketSource.HARD_GATE, severity="P2", class_="A",
                     title="t", description="d", notify=False)
    n = 12

    def worker(i: int):
        store.add_action(t.id, FixAction(
            action_type=FixActionType.COMMENT.value, actor=f"w{i}", description=f"c{i}"))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    final = store.get(t.id)
    assert final is not None
    assert len(final.fix_actions) == n, f"期望 {n} 筆動作全保留，實得 {len(final.fix_actions)}"
