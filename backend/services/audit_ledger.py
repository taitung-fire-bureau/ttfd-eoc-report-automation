"""
Audit Ledger — append-only 防竄改稽核帳本（DEVLOG-005）

問題：A6 的每一次 resume / 人工決策（approved / rejected / modified / pending）是政府系統
最敏感的稽核點。現況雖然會把「最後一次決策」寫進 runtime record，但那是**可被覆寫**的欄位——
若有人事後改掉 `lastDecision` 或 `lastResumeResult`，從紀錄本身看不出來。資安可稽核頁
需要的是「**任何一筆過去紀錄被改動，都能當場被偵測**」。

做法（靈感來自 ARS 的 append-only audit trail；雜湊鏈手法與 DEVLOG-002/004 的 SHA-256 指紋同源）：
- 帳本是「只增不改」(append-only) 的事件序列。
- 每一筆 entry 都把「前一筆的 entry_hash」一起算進自己的 entry_hash（hash chain）：
  entry_hash = SHA256({seq, recorded_at, event, prev_hash})
- 第一筆的 prev_hash = GENESIS_HASH（創世指紋）。
- 驗證時從頭走一遍鏈：任何一筆的內容、順序、或鏈結被動過，往後的指紋都對不上 → 立刻抓到。

本模組同時提供：
1. **純函式**（建鏈 + 驗證）：不碰儲存、好測、行為可預測。
2. **薄持久層**：把帳本存進 sqlite 的 append-only 資料表。

⚠ 2026-08-31（階段 7 P0-D）持久層從 JSON 改為 sqlite。原因是 JSON 版的
「讀 → 接鏈 → 全量原子寫回」在多行程並行下會 lost-update：實測 8 個 writer 同時寫，
最後只剩 5 筆，而 `verify_ledger()` 仍然回 OK——活下來的那條鏈是完整的，消失的幾筆
從未被寫進去，所以驗章看不出異常。在人工核可鏈上這是驗收條件本身，不是技術債。
舊的 JSON 帳本會在第一次存取時自動、無損地遷移（保留原始 seq 與指紋），
原檔改名為 `*.json.migrated` 留存。詳見 `get_ledger_db_path` 與 `_migrate_legacy_json`。
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from backend.services import db
from backend.utils.hash_utils import compute_sha256
from backend.utils.safe_path import env_path

ROOT = Path(__file__).resolve().parents[2]

# 創世指紋：第一筆 entry 的 prev_hash（64 個 0，與 SHA-256 hex 長度一致）
GENESIS_HASH = "0" * 64

# 驗證結果狀態
LEDGER_OK = "OK"        # 整條鏈完好
LEDGER_BROKEN = "BROKEN"  # 某筆內容/順序/鏈結被動過
LEDGER_EMPTY = "EMPTY"    # 帳本為空（尚無事件）


def _now_iso() -> str:
    """目前時刻 ISO 8601（含時區）。獨立實作，避免與 runtime 層互相依賴。"""
    return datetime.now().astimezone().isoformat()


# ── 純函式：建鏈 + 驗證 ────────────────────────────────────────

def compute_entry_hash(seq: int, recorded_at: str, event: Dict[str, Any], prev_hash: str) -> str:
    """算一筆 entry 的指紋：把序號、時間、事件、前一筆指紋一起雜湊。

    prev_hash 進入雜湊 = 把「這筆接在哪筆後面」也綁進指紋，形成不可重排的鏈。
    """
    return compute_sha256(
        {
            "seq": seq,
            "recorded_at": recorded_at,
            "event": event,
            "prev_hash": prev_hash,
        }
    )


def build_next_entry(
    ledger: List[Dict[str, Any]],
    event: Dict[str, Any],
    recorded_at: Optional[str] = None,
) -> Dict[str, Any]:
    """依現有帳本接出「下一筆」entry（不修改傳入的 ledger）。

    - seq 從 1 遞增。
    - prev_hash 取上一筆的 entry_hash；空帳本則為 GENESIS_HASH。
    """
    if ledger:
        last = ledger[-1]
        seq = int(last.get("seq", len(ledger))) + 1
        prev_hash = str(last.get("entry_hash", GENESIS_HASH))
    else:
        seq = 1
        prev_hash = GENESIS_HASH

    stamp = recorded_at or _now_iso()
    entry_hash = compute_entry_hash(seq, stamp, event, prev_hash)
    return {
        "seq": seq,
        "recorded_at": stamp,
        "event": event,
        "prev_hash": prev_hash,
        "entry_hash": entry_hash,
    }


def verify_ledger(ledger: List[Dict[str, Any]]) -> Dict[str, Any]:
    """從頭走一遍鏈，回報完整性。

    回傳 dict：
        status     OK | BROKEN | EMPTY
        length     entry 筆數
        broken_at  第一筆出問題的 seq（BROKEN 時）
        reason     白話原因（BROKEN 時）
    """
    if not ledger:
        return {"status": LEDGER_EMPTY, "length": 0, "broken_at": None, "reason": None}

    expected_prev = GENESIS_HASH
    for index, entry in enumerate(ledger):
        seq = entry.get("seq")
        recorded_at = entry.get("recorded_at")
        event = entry.get("event")
        prev_hash = entry.get("prev_hash")
        entry_hash = entry.get("entry_hash")

        # 1) 序號必須從 1 連續遞增（擋刪除/重排）
        if seq != index + 1:
            return _broken(seq if isinstance(seq, int) else index + 1,
                           f"序號不連續：第 {index + 1} 筆 seq={seq!r}")

        # 2) 鏈結必須接上上一筆指紋（擋抽換/重排）
        if prev_hash != expected_prev:
            return _broken(seq, f"prev_hash 對不上：seq={seq} 應接 {expected_prev[:12]}…，實際 {str(prev_hash)[:12]}…")

        # 3) 重算指紋必須吻合（擋內容被竄改）
        if not isinstance(event, dict) or not isinstance(recorded_at, str):
            return _broken(seq, f"entry 結構不完整：seq={seq}")
        recomputed = compute_entry_hash(seq, recorded_at, event, prev_hash)
        if recomputed != entry_hash:
            return _broken(seq, f"entry_hash 不符（內容被竄改）：seq={seq}")

        expected_prev = str(entry_hash)

    return {"status": LEDGER_OK, "length": len(ledger), "broken_at": None, "reason": None}


def _broken(seq: Any, reason: str) -> Dict[str, Any]:
    return {"status": LEDGER_BROKEN, "broken_at": seq, "reason": reason}


# ── 薄持久層：sqlite append-only table（階段 7 P0-D）───────────
#
# DEVLOG-005 原本存 append-only JSON：讀 → 接鏈 → 全量原子寫回。原子寫保證不會留下
# 寫一半的破檔，但**不保證兩個行程不互相覆蓋**——實測 8 個並行 writer 最後只剩 5 筆，
# 而 `verify_ledger()` 仍然回 OK（活下來的那條鏈本身是完整的，消失的幾筆從未被寫進去）。
# 在人工核可鏈上，「稽核紀錄安靜消失、驗章卻說一切正常」是驗收條件本身，不是技術債。
#
# 改法：單筆 INSERT + `BEGIN IMMEDIATE`。seq 與 prev_hash 在同一個寫鎖內決定，
# 並行寫被序列化；即使有人繞過鎖，`seq` 是 PRIMARY KEY、`entry_hash` 有 UNIQUE，
# 搶同一個位置會直接被 DB 擋下，不會靜默覆蓋。


def get_ledger_store_path() -> Path:
    """帳本的**設定路徑**（env override 優先）。

    ⚠ 這不一定是實際落盤的檔案。DEVLOG-005 存 JSON，階段 7 P0-D 改存 sqlite
    （見 `get_ledger_db_path`）。本函式保留原語意，供遷移判斷與既有呼叫端相容。
    """
    configured = env_path("AUDIT_LEDGER_STORE_PATH")  # 值須通過 safe_path 的字元白名單
    if configured is not None:
        return configured
    return ROOT / "data" / "audit-ledger.json"


def get_ledger_db_path() -> Path:
    """實際落盤的 sqlite 檔。

    規則只有一條：設定路徑副檔名是 `.json` 就換成同目錄同名的 `.sqlite`，否則原樣使用。
    這讓既有把 `AUDIT_LEDGER_STORE_PATH` 指到 `<tmp>/audit-ledger.json` 的測試與部署
    設定**完全不必改**就能拿到隔離的帳本；同時不會把一個副檔名叫 `.json` 的檔案
    偷偷變成二進位 sqlite（那會讓任何 cat 它的人一頭霧水）。
    """
    configured = get_ledger_store_path()
    if configured.suffix.lower() == ".json":
        return configured.with_suffix(".sqlite")
    return configured


def _row_to_entry(row: Any) -> Dict[str, Any]:
    return {
        "seq": int(row["seq"]),
        "recorded_at": row["recorded_at"],
        "event": json.loads(row["event"]),
        "prev_hash": row["prev_hash"],
        "entry_hash": row["entry_hash"],
    }


def _serialize_event(event: Dict[str, Any]) -> str:
    # sort_keys 與 compute_sha256 的序列化一致，讓 round-trip 後重算指紋必定相同。
    return json.dumps(event, ensure_ascii=False, sort_keys=True)


def _migrate_legacy_json(conn: Any, legacy: Path) -> None:
    """把 DEVLOG-005 的 JSON 帳本一次性搬進 DB。

    冪等（表非空即跳過）、**保留原始 seq/recorded_at/prev_hash/entry_hash**——
    重算會改寫歷史指紋，等於把「舊帳本有沒有被動過」這個問題永遠洗掉。
    搬完把原檔改名成 .migrated，避免下次又被當成待遷移，也留給稽核當物證。
    """
    row = conn.execute("SELECT COUNT(*) AS n FROM audit_ledger").fetchone()
    if row and int(row["n"]) > 0:
        return
    try:
        entries = json.loads(legacy.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"audit ledger legacy store is unreadable: {legacy}") from exc
    if not isinstance(entries, list):
        raise RuntimeError(f"audit ledger legacy store is not a list: {legacy}")
    if entries:
        conn.executemany(
            "INSERT OR IGNORE INTO audit_ledger "
            "(seq, recorded_at, event, prev_hash, entry_hash) VALUES (?, ?, ?, ?, ?)",
            [
                (
                    int(entry["seq"]),
                    entry["recorded_at"],
                    _serialize_event(entry["event"]),
                    entry["prev_hash"],
                    entry["entry_hash"],
                )
                for entry in entries
            ],
        )
    try:
        legacy.rename(legacy.with_name(legacy.name + ".migrated"))
    except OSError:
        # 改名失敗（檔案被鎖／權限）不影響正確性：表已非空，下次會直接跳過遷移。
        pass


@contextmanager
def _ledger_conn() -> Iterator[Any]:
    """開帳本連線並確保 schema 就緒；必要時順手做一次 JSON→DB 遷移。"""
    with db.connect(get_ledger_db_path()) as conn:
        db.init_audit_ledger_schema(conn)
        legacy = get_ledger_store_path()
        if legacy.suffix.lower() == ".json" and legacy.exists():
            with db.write_txn(conn):
                _migrate_legacy_json(conn, legacy)
        yield conn


def read_ledger() -> List[Dict[str, Any]]:
    with _ledger_conn() as conn:
        rows = conn.execute(
            "SELECT seq, recorded_at, event, prev_hash, entry_hash "
            "FROM audit_ledger ORDER BY seq"
        ).fetchall()
    return [_row_to_entry(row) for row in rows]


def _lookup_by_keys(conn: Any, keys: List[Optional[str]]) -> Optional[List[Dict[str, Any]]]:
    """冪等查詢：任何一個 idempotency_key 已存在 → 這批視為寫過，回既有列。"""
    present = [key for key in keys if key]
    if not present:
        return None
    placeholders = ", ".join("?" for _ in present)
    rows = conn.execute(
        "SELECT seq, recorded_at, event, prev_hash, entry_hash FROM audit_ledger "
        f"WHERE idempotency_key IN ({placeholders}) ORDER BY seq",
        present,
    ).fetchall()
    if not rows:
        return None
    return [_row_to_entry(row) for row in rows]


def record_events(
    events: List[Dict[str, Any]],
    recorded_at: Optional[str] = None,
    *,
    idempotency_keys: Optional[List[Optional[str]]] = None,
) -> List[Dict[str, Any]]:
    """把 N 筆事件在**同一個交易**內接上帳本，回傳新增（或既有）的 entries。

    為什麼要有 batch：同一個業務動作可能要寫多筆事件（例如核可同時寫 final_approval
    與 publication）。分兩次交易寫的話，中間失敗會留下只有一半的稽核，事後分不出
    「沒做」與「做了沒記完」。

    idempotency_keys 讓重試安全：任何一個 key 已在帳本裡，整批就回既有列、不重寫。
    """
    if not events:
        return []
    keys: List[Optional[str]] = list(idempotency_keys or [None] * len(events))
    if len(keys) != len(events):
        raise ValueError("idempotency_keys 長度必須與 events 相同")
    # 半有半無的 key 語意不明（查到一半算寫過還是沒寫過？），直接擋掉而不是猜。
    if any(keys) and not all(keys):
        raise ValueError("idempotency_keys 必須全部提供或全部省略，不得混用")

    with _ledger_conn() as conn:
        with db.write_txn(conn):
            existing = _lookup_by_keys(conn, keys)
            if existing is not None:
                return existing

            last = conn.execute(
                "SELECT seq, entry_hash FROM audit_ledger ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            seq = int(last["seq"]) + 1 if last else 1
            prev_hash = str(last["entry_hash"]) if last else GENESIS_HASH

            written: List[Dict[str, Any]] = []
            for event, key in zip(events, keys, strict=True):
                stamp = recorded_at or _now_iso()
                entry_hash = compute_entry_hash(seq, stamp, event, prev_hash)
                conn.execute(
                    "INSERT INTO audit_ledger "
                    "(seq, recorded_at, event, prev_hash, entry_hash, idempotency_key) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (seq, stamp, _serialize_event(event), prev_hash, entry_hash, key),
                )
                written.append(
                    {
                        "seq": seq,
                        "recorded_at": stamp,
                        "event": event,
                        "prev_hash": prev_hash,
                        "entry_hash": entry_hash,
                    }
                )
                prev_hash = entry_hash
                seq += 1
            return written


def record_event(
    event: Dict[str, Any],
    recorded_at: Optional[str] = None,
    *,
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """把一筆事件以 append-only 方式接上帳本並落盤，回傳新增的 entry。"""
    return record_events(
        [event],
        recorded_at=recorded_at,
        idempotency_keys=None if idempotency_key is None else [idempotency_key],
    )[0]


def verify_persisted_ledger() -> Dict[str, Any]:
    """驗證落盤帳本的完整性（供稽核頁 / CLI 呼叫）。"""
    return verify_ledger(read_ledger())
