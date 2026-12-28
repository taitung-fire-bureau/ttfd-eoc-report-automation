"""
TDD：Audit Ledger（append-only 防竄改稽核帳本 / DEVLOG-005）
- 純函式：建鏈 / 重算指紋 / 三態驗證
- 薄持久層：record_event 接鏈落盤 + 竄改偵測
執行：pytest tests/unit/test_audit_ledger.py -v
"""

import json
import sqlite3
from pathlib import Path

import pytest

from backend.services import audit_ledger
from backend.services.audit_ledger import (
    GENESIS_HASH,
    LEDGER_BROKEN,
    LEDGER_EMPTY,
    LEDGER_OK,
    build_next_entry,
    compute_entry_hash,
    read_ledger,
    record_event,
    record_events,
    verify_ledger,
    verify_persisted_ledger,
)


def _db_path(tmp_path) -> Path:
    """AUDIT_LEDGER_STORE_PATH 指 .json 時，實際落盤的是同名 .sqlite。"""
    return tmp_path / "audit-ledger.sqlite"


def _chain(*events, ts="2026-05-24T10:00:00+08:00"):
    """用固定時間建一條 N 筆的鏈，方便斷言。"""
    ledger: list = []
    for ev in events:
        ledger.append(build_next_entry(ledger, ev, recorded_at=ts))
    return ledger


# ── TestBuildChain：建鏈正確性 ─────────────────────────────────

class TestBuildChain:

    def test_first_entry_links_to_genesis(self):
        ledger = _chain({"type": "resume", "decision": "approved"})
        assert ledger[0]["seq"] == 1
        assert ledger[0]["prev_hash"] == GENESIS_HASH

    def test_second_entry_links_to_first_hash(self):
        ledger = _chain({"decision": "approved"}, {"decision": "rejected"})
        assert ledger[1]["seq"] == 2
        assert ledger[1]["prev_hash"] == ledger[0]["entry_hash"]

    def test_entry_hash_is_deterministic(self):
        h1 = compute_entry_hash(1, "T", {"a": 1}, GENESIS_HASH)
        h2 = compute_entry_hash(1, "T", {"a": 1}, GENESIS_HASH)
        assert h1 == h2

    def test_entry_hash_changes_with_event(self):
        h1 = compute_entry_hash(1, "T", {"decision": "approved"}, GENESIS_HASH)
        h2 = compute_entry_hash(1, "T", {"decision": "rejected"}, GENESIS_HASH)
        assert h1 != h2

    def test_build_does_not_mutate_input_ledger(self):
        ledger = _chain({"decision": "approved"})
        before = len(ledger)
        build_next_entry(ledger, {"decision": "rejected"})
        assert len(ledger) == before  # build 不就地 append


# ── TestVerify：三態完整性驗證 ─────────────────────────────────

class TestVerify:

    def test_empty_ledger_is_empty(self):
        assert verify_ledger([])["status"] == LEDGER_EMPTY

    def test_well_formed_chain_is_ok(self):
        ledger = _chain({"decision": "approved"}, {"decision": "modified"}, {"decision": "rejected"})
        result = verify_ledger(ledger)
        assert result["status"] == LEDGER_OK
        assert result["length"] == 3

    def test_tampered_event_is_detected(self):
        ledger = _chain({"decision": "rejected"}, {"decision": "approved"})
        # 把第 1 筆的決策從 rejected 偷改成 approved（但不重算指紋）
        ledger[0]["event"]["decision"] = "approved"
        result = verify_ledger(ledger)
        assert result["status"] == LEDGER_BROKEN
        assert result["broken_at"] == 1

    def test_deleted_entry_breaks_chain(self):
        ledger = _chain({"decision": "approved"}, {"decision": "rejected"}, {"decision": "modified"})
        del ledger[1]  # 抽掉中間一筆 → 序號 + 鏈結都會對不上
        result = verify_ledger(ledger)
        assert result["status"] == LEDGER_BROKEN

    def test_reordered_entries_break_chain(self):
        ledger = _chain({"decision": "approved"}, {"decision": "rejected"})
        ledger[0], ledger[1] = ledger[1], ledger[0]  # 互換順序
        result = verify_ledger(ledger)
        assert result["status"] == LEDGER_BROKEN


# ── TestPersistence：落盤 + 竄改偵測 ──────────────────────────

class TestPersistence:

    def _use_tmp_store(self, monkeypatch, tmp_path):
        monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))

    def test_record_event_appends_and_chains(self, monkeypatch, tmp_path):
        self._use_tmp_store(monkeypatch, tmp_path)
        e1 = record_event({"type": "resume", "decision": "approved"})
        e2 = record_event({"type": "resume", "decision": "rejected"})
        assert e1["seq"] == 1 and e2["seq"] == 2
        assert e2["prev_hash"] == e1["entry_hash"]
        assert len(read_ledger()) == 2

    def test_persisted_ledger_verifies_ok(self, monkeypatch, tmp_path):
        self._use_tmp_store(monkeypatch, tmp_path)
        record_event({"decision": "approved"})
        record_event({"decision": "modified"})
        assert verify_persisted_ledger()["status"] == LEDGER_OK

    def test_append_only_triggers_block_update_and_delete(self, monkeypatch, tmp_path):
        """第一層防禦：DB 自己就不接受 UPDATE／DELETE。

        這不是防有 DB 權限的攻擊者（他可以 DROP TRIGGER，見下一個測試），
        是防「程式後來被改成會就地更新」與手滑。真正的竄改偵測是 hash chain。
        """
        self._use_tmp_store(monkeypatch, tmp_path)
        record_event({"decision": "approved"})

        with sqlite3.connect(str(_db_path(tmp_path))) as conn:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE audit_ledger SET recorded_at = 'x' WHERE seq = 1")
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM audit_ledger WHERE seq = 1")

    def test_tampering_persisted_store_is_detected(self, monkeypatch, tmp_path):
        """第二層防禦：連 trigger 都被拿掉了，hash chain 仍然抓得到內容被改。"""
        self._use_tmp_store(monkeypatch, tmp_path)
        record_event({"decision": "rejected"})
        record_event({"decision": "approved"})

        with sqlite3.connect(str(_db_path(tmp_path))) as conn:
            conn.execute("DROP TRIGGER audit_ledger_no_update")
            conn.execute(
                "UPDATE audit_ledger SET event = ? WHERE seq = 1",
                (json.dumps({"decision": "approved"}, ensure_ascii=False, sort_keys=True),),
            )
            conn.commit()

        assert verify_persisted_ledger()["status"] == LEDGER_BROKEN

    def test_deleting_a_row_is_detected(self, monkeypatch, tmp_path):
        """抽掉中間一筆 → 序號不連續，驗章當場抓到（不是靜靜地少一筆）。"""
        self._use_tmp_store(monkeypatch, tmp_path)
        for decision in ("approved", "rejected", "modified"):
            record_event({"decision": decision})

        with sqlite3.connect(str(_db_path(tmp_path))) as conn:
            conn.execute("DROP TRIGGER audit_ledger_no_delete")
            conn.execute("DELETE FROM audit_ledger WHERE seq = 2")
            conn.commit()

        assert verify_persisted_ledger()["status"] == LEDGER_BROKEN


class TestIdempotency:
    """重試安全：同一個業務動作重送，帳本不得多出一筆（P0-C 的重試依賴這個）。"""

    def _use_tmp_store(self, monkeypatch, tmp_path):
        monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))

    def test_same_key_records_once(self, monkeypatch, tmp_path):
        self._use_tmp_store(monkeypatch, tmp_path)
        first = record_event({"decision": "approved"}, idempotency_key="APPROVE-RUN-1")
        second = record_event({"decision": "approved"}, idempotency_key="APPROVE-RUN-1")
        assert first["seq"] == second["seq"] == 1
        assert len(read_ledger()) == 1

    def test_different_keys_record_separately(self, monkeypatch, tmp_path):
        self._use_tmp_store(monkeypatch, tmp_path)
        record_event({"decision": "approved"}, idempotency_key="APPROVE-RUN-1")
        record_event({"decision": "approved"}, idempotency_key="APPROVE-RUN-2")
        assert len(read_ledger()) == 2

    def test_no_key_means_no_dedup(self, monkeypatch, tmp_path):
        """沒給 key 就是沒給——不得自作聰明用內容去猜是不是同一件事。"""
        self._use_tmp_store(monkeypatch, tmp_path)
        record_event({"decision": "approved"})
        record_event({"decision": "approved"})
        assert len(read_ledger()) == 2


class TestBatchAtomicity:
    """同一業務動作的多筆事件要嘛全進、要嘛全不進。"""

    def _use_tmp_store(self, monkeypatch, tmp_path):
        monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))

    def test_batch_writes_all_and_chains(self, monkeypatch, tmp_path):
        self._use_tmp_store(monkeypatch, tmp_path)
        written = record_events(
            [{"event_class": "final_approval"}, {"event_class": "publication"}]
        )
        assert [entry["seq"] for entry in written] == [1, 2]
        assert written[1]["prev_hash"] == written[0]["entry_hash"]
        assert verify_persisted_ledger()["status"] == LEDGER_OK

    def test_failed_batch_writes_nothing(self, monkeypatch, tmp_path):
        """第二筆寫入途中炸掉時，第一筆也不能留下——半套稽核比沒有更難查。"""
        self._use_tmp_store(monkeypatch, tmp_path)
        record_event({"decision": "approved"})
        before = len(read_ledger())

        real_hash = audit_ledger.compute_entry_hash
        calls = {"n": 0}

        def exploding_hash(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("boom mid-batch")
            return real_hash(*args, **kwargs)

        monkeypatch.setattr(audit_ledger, "compute_entry_hash", exploding_hash)

        with pytest.raises(RuntimeError, match="boom mid-batch"):
            record_events([{"a": 1}, {"b": 2}])

        # 只還原這一個 patch；monkeypatch.undo() 會連 env 隔離一起還原（踩過）。
        monkeypatch.setattr(audit_ledger, "compute_entry_hash", real_hash)
        assert len(read_ledger()) == before
        assert verify_persisted_ledger()["status"] == LEDGER_OK

    def test_mismatched_key_length_is_rejected(self, monkeypatch, tmp_path):
        self._use_tmp_store(monkeypatch, tmp_path)
        with pytest.raises(ValueError):
            record_events([{"a": 1}, {"b": 2}], idempotency_keys=["only-one"])

    def test_partially_supplied_keys_are_rejected(self, monkeypatch, tmp_path):
        """半有半無的 key 語意不明，寧可吵也不要猜。"""
        self._use_tmp_store(monkeypatch, tmp_path)
        with pytest.raises(ValueError, match="不得混用"):
            record_events([{"a": 1}, {"b": 2}], idempotency_keys=[None, "K1"])


class TestLegacyJsonMigration:
    """DEVLOG-005 的 JSON 帳本要能一次性搬進 DB，且不得改寫歷史指紋。"""

    def test_existing_json_ledger_is_migrated_intact(self, monkeypatch, tmp_path):
        legacy = tmp_path / "audit-ledger.json"
        ledger = _chain({"decision": "approved"}, {"decision": "rejected"})
        legacy.write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(legacy))

        migrated = read_ledger()
        assert [entry["entry_hash"] for entry in migrated] == [
            entry["entry_hash"] for entry in ledger
        ]
        assert verify_persisted_ledger()["status"] == LEDGER_OK

    def test_migration_is_idempotent_and_appends_after(self, monkeypatch, tmp_path):
        legacy = tmp_path / "audit-ledger.json"
        ledger = _chain({"decision": "approved"})
        legacy.write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(legacy))

        read_ledger()
        read_ledger()
        appended = record_event({"decision": "rejected"})

        assert appended["seq"] == 2
        assert appended["prev_hash"] == ledger[0]["entry_hash"]
        assert len(read_ledger()) == 2
        assert not legacy.exists()  # 搬完改名，不會被重複遷移
        assert (tmp_path / "audit-ledger.json.migrated").exists()

    def test_corrupt_json_is_not_silently_dropped(self, monkeypatch, tmp_path):
        """壞掉的舊帳本要吵，不能當成空帳本開新的一條鏈。"""
        legacy = tmp_path / "audit-ledger.json"
        legacy.write_text("{not json", encoding="utf-8")
        monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(legacy))
        with pytest.raises(RuntimeError):
            read_ledger()


# ── TestConcurrentWriters：跨行程並行寫（階段 6 code review H-04 / P0-D）──
#
# 為什麼要用「行程」而不是「執行緒」：帳本的真實使用場景是 Next server、
# run_pipeline.py 子行程、CLI 腳本三者各自獨立的 OS 行程同時寫。舊實作是
# 「全量讀 → append → 原子寫回」，原子寫只保證不留半個破檔，**不保證不互相覆蓋**；
# 外部審查實測 8 個 writer 同時寫最後只剩 1 筆，而 verify_ledger() 仍然回 OK
# ——「稽核紀錄安靜地消失，而驗章說一切正常」在核可鏈上是驗收條件本身，不是技術債。

_WRITER_SCRIPT = '''
import sys
sys.path.insert(0, sys.argv[1])
from backend.services.audit_ledger import record_event
record_event({"type": "concurrency-probe", "worker": sys.argv[2]})
'''


def _spawn_parallel_writers(tmp_path, count: int) -> None:
    """同時開 `count` 個獨立 python 行程，各寫一筆事件。"""
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = str(Path(__file__).resolve().parents[2])
    script = tmp_path / "_writer.py"
    script.write_text(_WRITER_SCRIPT, encoding="utf-8")

    env = os.environ.copy()
    env["AUDIT_LEDGER_STORE_PATH"] = str(tmp_path / "audit-ledger.json")

    procs = [
        subprocess.Popen(
            [sys.executable, str(script), root, f"w{i}"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        for i in range(count)
    ]
    for proc in procs:
        out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err.decode("utf-8", errors="replace")


class TestConcurrentWriters:

    def test_eight_parallel_writers_all_survive(self, monkeypatch, tmp_path):
        monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
        _spawn_parallel_writers(tmp_path, 8)

        ledger = read_ledger()
        workers = {
            entry["event"].get("worker")
            for entry in ledger
            if entry["event"].get("type") == "concurrency-probe"
        }
        assert workers == {f"w{i}" for i in range(8)}, (
            f"並行寫入遺失：只剩 {sorted(workers)}（共 {len(ledger)} 筆）"
        )

    def test_chain_stays_continuous_after_parallel_writes(self, monkeypatch, tmp_path):
        monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
        _spawn_parallel_writers(tmp_path, 8)

        ledger = read_ledger()
        assert [entry["seq"] for entry in ledger] == list(range(1, len(ledger) + 1))
        assert verify_ledger(ledger)["status"] == LEDGER_OK
