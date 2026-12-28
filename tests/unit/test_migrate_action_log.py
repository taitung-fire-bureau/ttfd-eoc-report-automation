"""report_store.import_actions（action-log.json → action_log 表）冪等遷移單元測試。"""
from __future__ import annotations

import threading

import pytest

from backend.services import report_store


@pytest.fixture()
def db_path(tmp_path):
    return tmp_path / "eoc_test.sqlite"


def _rec(rid: str, action: str, *, username="reviewer", run_id=None, ts="2026-05-13T13:43:18.494Z"):
    details = {"sessionId": "HITL-1"}
    if run_id is not None:
        details["runId"] = run_id
    return {
        "id": rid,
        "username": username,
        "role": "reviewer",
        "action": action,
        "target": "EOC Report",
        "details": details,
        "timestamp": ts,
        "ipAddress": "::1",
    }


def test_import_maps_fields_and_runid(db_path):
    records = [_rec("100", "REVIEW", run_id="RUN-A"), _rec("101", "LOGIN", username="admin")]
    stats = report_store.import_actions(records, db_path=db_path)
    assert stats == {
        "total": 2, "would_insert": 2, "inserted": 2,
        "skipped": 0, "skipped_invalid": 0, "dry_run": False,
    }

    a = report_store.get_actions("RUN-A", db_path=db_path)
    assert len(a) == 1
    assert a[0]["action"] == "REVIEW"
    assert a[0]["username"] == "reviewer"
    assert a[0]["timestamp"] == "2026-05-13T13:43:18.494Z"
    # LOGIN 無 runId → run_id 為 NULL，不會掛在某個 run 下
    assert report_store.get_actions("RUN-A", db_path=db_path) == a


def test_import_is_idempotent_on_rerun(db_path):
    records = [_rec("100", "REVIEW", run_id="RUN-A"), _rec("101", "PUBLISH", run_id="RUN-A")]
    first = report_store.import_actions(records, db_path=db_path)
    assert first["inserted"] == 2

    # 重跑同一份：零新增、全跳過。
    second = report_store.import_actions(records, db_path=db_path)
    assert second == {
        "total": 2, "would_insert": 0, "inserted": 0,
        "skipped": 2, "skipped_invalid": 0, "dry_run": False,
    }
    assert len(report_store.get_actions("RUN-A", db_path=db_path)) == 2


def test_same_id_different_action_both_kept(db_path):
    """同毫秒兩筆動作會撞同一個前端 id；內容雜湊去重必須兩筆都留。"""
    records = [
        _rec("999", "PUBLISH", run_id="RUN-A"),
        _rec("999", "REVIEW", run_id="RUN-A"),  # 同 id、不同 action
    ]
    stats = report_store.import_actions(records, db_path=db_path)
    assert stats["inserted"] == 2
    actions = report_store.get_actions("RUN-A", db_path=db_path)
    assert sorted(a["action"] for a in actions) == ["PUBLISH", "REVIEW"]


def test_exact_duplicate_in_batch_collapsed(db_path):
    """同一批內整筆內容完全相同 → 只進一筆。"""
    rec = _rec("100", "REVIEW", run_id="RUN-A")
    stats = report_store.import_actions([rec, dict(rec)], db_path=db_path)
    assert stats["inserted"] == 1
    assert len(report_store.get_actions("RUN-A", db_path=db_path)) == 1


def test_no_id_record_idempotent_on_rerun(db_path):
    """無前端 `id` 的紀錄連跑兩次仍只進一筆（dedup_key 由內容雜湊、DB 唯一約束把關）。"""
    rec = {"action": "LOGIN", "username": "admin", "timestamp": "2026-05-13T00:00:00.000Z"}
    first = report_store.import_actions([rec], db_path=db_path)
    assert first["inserted"] == 1
    second = report_store.import_actions([dict(rec)], db_path=db_path)
    assert second["inserted"] == 0
    # 以 dry-run 全表計數驗證沒有重複
    assert report_store.import_actions([dict(rec)], db_path=db_path, dry_run=True)["would_insert"] == 0


def test_invalid_records_counted_not_written(db_path):
    """非 dict、空 dict、缺 action → 計入 skipped_invalid，不寫入。"""
    records = [
        _rec("100", "REVIEW", run_id="RUN-A"),
        "garbage", None, 42,
        {},                                   # 空 dict
        {"username": "x", "timestamp": "t"},  # 缺 action
    ]
    stats = report_store.import_actions(records, db_path=db_path)
    assert stats["total"] == 6
    assert stats["inserted"] == 1
    assert stats["skipped_invalid"] == 5
    assert len(report_store.get_actions("RUN-A", db_path=db_path)) == 1


def test_dry_run_writes_nothing(db_path):
    records = [_rec("100", "REVIEW", run_id="RUN-A")]
    stats = report_store.import_actions(records, db_path=db_path, dry_run=True)
    assert stats == {
        "total": 1, "would_insert": 1, "inserted": 0,
        "skipped": 0, "skipped_invalid": 0, "dry_run": True,
    }
    # 連 DB 檔都不該被建立（真正零副作用）
    assert not db_path.exists()


def test_dry_run_counts_existing_correctly(db_path):
    """已寫入後再 dry-run → would_insert 應為 0（看得到既有 dedup_key）。"""
    records = [_rec("100", "REVIEW", run_id="RUN-A"), _rec("101", "PUBLISH", run_id="RUN-A")]
    report_store.import_actions(records, db_path=db_path)
    dry = report_store.import_actions(records, db_path=db_path, dry_run=True)
    assert dry["would_insert"] == 0
    assert dry["skipped"] == 2


def test_import_preserves_full_record_in_payload(db_path):
    """依保存政策決定：payload 完整保留原始紀錄（含 ipAddress / sessionId）。"""
    records = [_rec("100", "REVIEW", run_id="RUN-A")]
    report_store.import_actions(records, db_path=db_path)
    actions = report_store.get_actions("RUN-A", db_path=db_path)
    payload = actions[0]["payload"]  # get_actions 已解析 JSON（與 get_steps/get_report 一致）
    assert payload["id"] == "100"
    assert payload["ipAddress"] == "::1"
    assert payload["details"]["sessionId"] == "HITL-1"


def test_concurrent_import_no_duplicates(db_path):
    """兩執行緒同時遷入同一份 → DB 唯一鍵保證不產生重複帳目。"""
    records = [_rec(str(i), "REVIEW", run_id="RUN-A") for i in range(20)]
    errors: list[BaseException] = []

    def worker():
        try:
            report_store.import_actions(records, db_path=db_path)
        except BaseException as exc:  # 確實收集背景執行緒例外，避免假綠燈
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"worker(s) raised: {errors!r}"
    actions = report_store.get_actions("RUN-A", db_path=db_path)
    assert len(actions) == 20  # 不是 40；無重複
