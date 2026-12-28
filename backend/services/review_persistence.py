"""人工審核決策的**雙帳本保存協定**（需求 2，2026-09-16）。

## 這個模組要解決什麼

承辦人按下「退回修正」時，系統其實同時在做三件不可分割的事：

1. 讓 LangGraph 的 checkpoint 前進（工作流上，這個決策已經生效）
2. 在**報告帳本**（`data/eoc.sqlite` 四表）記下「這一報待訂正重產」
3. 在**防竄改稽核帳本**（append-only hash chain）記下「誰、以什麼身分、
   基於什麼理由、把它從什麼狀態改成什麼狀態」

修復前只有第 1 件是可靠的。第 2、3 件寫在 `workflow_runtime._safe_finalize_report`
裡，而它①整段包在 `except Exception: logger.warning` 裡（寫不進去就吞掉）
②只在 `EOC_RUN_LEDGER=on` 時才跑 ③沒有「待訂正重產」這個業務狀態，
退回修正在帳本上與「不採用、本報作廢」長得一模一樣。

**但不能只把那個 except 刪掉。** 它跑的時候 checkpoint 已經前進了，
session 也可能已經標成審核完成——直接往外拋只會留下「工作流上生效了、
帳本上沒有、而且沒人知道要補」的殘局，跟吞掉的差別只在誰看到 traceback。

## 協定：intent → ledger_written → complete

跨兩個 SQLite 檔沒有原子交易可用，所以改用 outbox：**在 resume 之前**先把
「我打算做這個決策」寫成一列 `review_operations`（`state='intent'`），
之後逐階段推進。沒走到 `complete` 的列就是待補的證據：

    begin_operation()          → state='intent'          （resume 之前，無條件寫）
    …runtime resume…                                      （checkpoint 前進）
    record_decision_ledger()   → state='ledger_written'   （報告帳本四表，單一交易）
    append_audit_event()       → state='complete'         （稽核事件，冪等）

中斷時由 `backend/scripts/reconcile_review_decisions.py` 續做**後面的帳本步驟**，
**絕不重跑 resume**——那會把同一個決策在工作流裡套用兩次。

## 為什麼不看 `EOC_RUN_LEDGER`

比照 `report_store.record_cross_report_baseline` 與 `validate_numeric_report`：
「這個案子在等訂正重產」不是營運觀測資料，是案件本身的狀態。掛在一個預設關閉的
旗標後面的話，「有沒有記」會取決於當時旗標開了沒，那是查不出來的不一致。

## 冪等與指紋

補寫只比對 idempotency key 不夠——撞到同一個 key 只代表「有人用這個 operation_id
寫過」，不代表寫進去的是同一個決策。所以每個操作存一個 `operation_digest`
（決策關鍵欄位的 SHA-256），補寫時指紋不同就當場失敗，不得默默視為已完成。
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import sqlite3
from pathlib import Path
from typing import Any, Optional

from backend.services import db, report_store
from backend.services.runtime_persistence import iso_now

logger = logging.getLogger(__name__)


# ── 業務處置狀態（`reports.disposition`）─────────────────────────
#
# 與 `human_decision`（按了哪顆按鈕）和 `status`（runtime 跑完了沒）刻意分開：
# 那兩個欄位都回答不了「這個案子現在該怎麼辦」。
PENDING_CORRECTION = "pending_correction"    # 退回修正：回源頭訂正後**重新產一報**
NOT_ADOPTED = "not_adopted"                  # 不採用：本報作廢，沒有後續動作
MANUALLY_MODIFIED = "manually_modified"      # 人工修改後送出（階段 5 起已禁用）
AWAITING_DECISION = "awaiting_decision"      # 決策尚未做完

#: 決策值 → 業務處置狀態。`approved` 刻意不在裡面：核准走
#: `report_store.approve_report()` 那條獨立的鏈（見 W0），本模組不介入。
DISPOSITION_BY_DECISION: dict[str, str] = {
    "changes_requested": PENDING_CORRECTION,
    "rejected": NOT_ADOPTED,
    "modified": MANUALLY_MODIFIED,
    "pending": AWAITING_DECISION,
}

# ── outbox 狀態 ────────────────────────────────────────────────
STATE_INTENT = "intent"
STATE_LEDGER_WRITTEN = "ledger_written"
STATE_COMPLETE = "complete"

#: 還沒走完協定的狀態（reconcile CLI 要撿的就是這些）。
INCOMPLETE_STATES = (STATE_INTENT, STATE_LEDGER_WRITTEN)

# ── 帳本上的固定字串（測試與 CLI 直接引用，不各抄一份）──────────
CORRECTION_ALARM_TYPE = "correction_requested"
CORRECTION_ALARM_CODE = "A6-CORRECTION"
CORRECTION_ALARM_SEVERITY = "P3"
CORRECTION_ALARM_LABEL = "待訂正重產"
REVIEW_ACTION = "review_decision"
REVIEW_STEP_PREFIX = "human_review:"

#: 理由寫進帳本時的截斷長度。全文在稽核帳本的 `reason` 欄；帳本 payload 有 8KB
#: 守邊界，不該被一段長敘述撐爆。
_REASON_MAX_CHARS = 500


class ReviewOperationConflict(RuntimeError):
    """同一個 operation_id 被用在**不同的決策**上。

    這不是「重試」，是兩件事撞到同一個代號。默默覆蓋會讓帳本上的那一筆
    指向錯誤的決策，所以一律當場失敗。
    """


def disposition_for(decision: Optional[str]) -> Optional[str]:
    """決策值 → 業務處置狀態；核准與不認識的值回 `None`（＝本模組不處理）。"""
    return DISPOSITION_BY_DECISION.get((decision or "").strip().lower())


def new_operation_id() -> str:
    """產生一個人看得懂、又不會撞的操作 ID。"""
    stamp = iso_now()
    compact = "".join(ch for ch in stamp if ch.isdigit())[:14]
    return f"OP-{compact}-{secrets.token_hex(3).upper()}"


def _digest(fields: dict[str, Any]) -> str:
    canonical = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _truncate(text: Optional[str]) -> Optional[str]:
    if text is None:
        return None
    text = str(text)
    return text if len(text) <= _REASON_MAX_CHARS else text[:_REASON_MAX_CHARS] + "…"


def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[dict]:
    return dict(row) if row is not None else None


def _connect(db_path: str | Path | None):
    return db.connect(Path(db_path) if db_path is not None else db.get_db_path())


# ── 階段 1：intent ─────────────────────────────────────────────

def begin_operation(
    run_id: str,
    *,
    decision: Optional[str],
    actor: Optional[str] = None,
    actor_role: Optional[str] = None,
    reason: Optional[str] = None,
    thread_id: Optional[str] = None,
    session_id: Optional[str] = None,
    runtime_before: Optional[str] = None,
    operation_id: Optional[str] = None,
    db_path: str | Path | None = None,
) -> Optional[dict]:
    """在 **resume 之前**登記這次決策的意圖。回傳該列；不適用的決策回 `None`。

    無條件寫入（不看 `EOC_RUN_LEDGER`，理由見模組說明）。

    同一個 `operation_id` 再次呼叫：指紋相同＝重試，回既有列；
    指紋不同＝兩個決策撞到同一個代號，raise `ReviewOperationConflict`。
    """
    if not run_id:
        raise ValueError("run_id is required")
    disposition = disposition_for(decision)
    if disposition is None:
        # 核准（走 approve_report 那條鏈）與不認識的決策值不在本協定內。
        # 回 None 而不是 raise：呼叫端是通用的 resume 路徑，它不該為了「這次是核准」
        # 而長出一個分支。
        return None

    normalized = (decision or "").strip().lower()
    operation_id = operation_id or new_operation_id()
    now = iso_now()
    digest = _digest(
        {
            "runId": run_id,
            "decision": normalized,
            "disposition": disposition,
            "actor": actor,
            "actorRole": actor_role,
            "reason": reason,
            "threadId": thread_id,
            "sessionId": session_id,
        }
    )

    with _connect(db_path) as conn:
        report_store._ensure_schema(conn)
        with db.write_txn(conn):
            existing = conn.execute(
                "SELECT * FROM review_operations WHERE operation_id = ?", (operation_id,)
            ).fetchone()
            if existing is not None:
                if existing["operation_digest"] != digest:
                    raise ReviewOperationConflict(
                        f"operation_id {operation_id} 已存在且內容不同（指紋 "
                        f"{existing['operation_digest'][:12]}… vs {digest[:12]}…）"
                    )
                return _row_to_dict(existing)
            conn.execute(
                """
                INSERT INTO review_operations (
                    operation_id, run_id, thread_id, session_id, decision, disposition,
                    reason, actor, actor_role, runtime_before, state, operation_digest,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    operation_id, run_id, thread_id, session_id, normalized, disposition,
                    reason, actor, actor_role, runtime_before, STATE_INTENT, digest,
                    now, now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM review_operations WHERE operation_id = ?", (operation_id,)
            ).fetchone()
            return _row_to_dict(row)


# ── 階段 2：報告帳本四表（單一交易）────────────────────────────

def record_decision_ledger(
    operation_id: str,
    *,
    runtime_after: Optional[str] = None,
    completed_at: Optional[str] = None,
    next_node: Optional[str] = None,
    db_path: str | Path | None = None,
) -> dict:
    """把這次決策寫進報告帳本四表——**同一個交易**，四表共用 `operation_id`。

    為什麼要同一個交易：分四次寫的話，中途失敗會留下「reports 說退回了、
    action_log 沒有理由」這種半套紀錄，事後分不出「沒記」與「記了一半」。

    `run_alarms` 只在「待訂正重產」時寫——那是唯一有後續工作要做的處置
    （回源頭訂正、重新產一報）。不採用不需要提醒任何人去做事。
    alarm 是 append，既有的 P1/P2 自動檢核警示不會被清掉，也不冒用它們的代碼。
    """
    now = iso_now()
    with _connect(db_path) as conn:
        report_store._ensure_schema(conn)
        with db.write_txn(conn):
            op = conn.execute(
                "SELECT * FROM review_operations WHERE operation_id = ?", (operation_id,)
            ).fetchone()
            if op is None:
                raise LookupError(f"review operation not found: {operation_id}")
            if op["state"] in (STATE_LEDGER_WRITTEN, STATE_COMPLETE):
                # 已經寫過了。重試不該寫第二筆步驟／log／alarm。
                return _row_to_dict(op)  # type: ignore[return-value]

            run_id = op["run_id"]
            decision = op["decision"]
            disposition = op["disposition"]
            # 核准後的報是凍結的（`report_store._raise_if_approved` 同一條規則）：
            # 不能事後補一筆「退回修正」去改寫一份已核准的歷史。
            report_store._raise_if_approved(conn, run_id)

            # ① reports：業務處置狀態。`human_decision` 直接覆寫（這就是最新決策），
            #    但永遠不會是 `approved`——`disposition_for` 在階段 1 就把核准排除了。
            status = "completed" if (runtime_after or "") == "completed" else None
            conn.execute(
                """
                INSERT INTO reports (
                    run_id, created_at, payload, status, human_decision,
                    disposition, review_operation_id, completed_at
                ) VALUES (?, ?, '{}', ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    status              = COALESCE(excluded.status, reports.status),
                    human_decision      = excluded.human_decision,
                    disposition         = excluded.disposition,
                    review_operation_id = excluded.review_operation_id,
                    completed_at        = COALESCE(excluded.completed_at, reports.completed_at)
                """,
                (
                    run_id, op["created_at"] or now, status, decision,
                    disposition, operation_id, completed_at,
                ),
            )

            # ② run_steps：這一步是「人工審核」，不是 runtime 的 `resume:<node>`。
            #    單看 `resume:a6_human_coordinator` 分不出退回與不採用。
            seq_row = conn.execute(
                "SELECT COALESCE(MAX(seq_no), 0) + 1 AS n FROM run_steps WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            step_payload = {
                "operationId": operation_id,
                "disposition": disposition,
                "decision": decision,
                "nextNode": next_node,
                "reason": _truncate(op["reason"]),
            }
            conn.execute(
                """
                INSERT INTO run_steps (
                    run_id, seq_no, step_name, status, ended_at, payload, operation_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id, int(seq_row["n"]), f"{REVIEW_STEP_PREFIX}{decision}", "ok",
                    now, json.dumps(step_payload, ensure_ascii=False), operation_id,
                ),
            )

            # ③ action_log：完整理由與身分／前後狀態。`dedup_key=operation_id`
            #    有 UNIQUE 索引，所以補寫不會寫成第二筆。
            action_payload = {
                "operationId": operation_id,
                "decision": decision,
                "disposition": disposition,
                "reason": op["reason"],
                "actor": op["actor"],
                "actorRole": op["actor_role"],
                "threadId": op["thread_id"],
                "sessionId": op["session_id"],
                "runtimeStatusBefore": op["runtime_before"],
                "runtimeStatusAfter": runtime_after,
                "nextNode": next_node,
            }
            conn.execute(
                """
                INSERT OR IGNORE INTO action_log
                    (timestamp, username, action, run_id, payload, operation_id, dedup_key)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now, op["actor"], REVIEW_ACTION, run_id,
                    json.dumps(action_payload, ensure_ascii=False), operation_id,
                    f"{REVIEW_ACTION}:{operation_id}",
                ),
            )

            # ④ run_alarms：只有「待訂正重產」有後續工作要做。
            if disposition == PENDING_CORRECTION:
                detail = f"{CORRECTION_ALARM_LABEL}：{op['reason'] or '（未填理由）'}"
                conn.execute(
                    """
                    INSERT INTO run_alarms (
                        run_id, step_name, alarm_type, code, severity, detail,
                        triggered_at, operation_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id, f"{REVIEW_STEP_PREFIX}{decision}", CORRECTION_ALARM_TYPE,
                        CORRECTION_ALARM_CODE, CORRECTION_ALARM_SEVERITY, _truncate(detail),
                        now, operation_id,
                    ),
                )

            conn.execute(
                "UPDATE review_operations SET state = ?, runtime_after = ?, "
                "ledger_written_at = ?, updated_at = ?, last_error = NULL "
                "WHERE operation_id = ?",
                (STATE_LEDGER_WRITTEN, runtime_after, now, now, operation_id),
            )
            row = conn.execute(
                "SELECT * FROM review_operations WHERE operation_id = ?", (operation_id,)
            ).fetchone()
            return _row_to_dict(row)  # type: ignore[return-value]


# ── 階段 3：稽核帳本（冪等）────────────────────────────────────

def append_audit_event(
    operation_id: str,
    *,
    db_path: str | Path | None = None,
) -> dict:
    """把這次決策接上防竄改稽核帳本，然後把操作標成 `complete`。

    冪等方式是 `idempotency_key = review_op:<operation_id>`，**外加指紋比對**：
    key 撞到只代表有人用過這個代號，指紋才代表寫進去的是同一個決策。
    """
    from backend.services import audit_events

    op = get_operation(operation_id, db_path=db_path)
    if op is None:
        raise LookupError(f"review operation not found: {operation_id}")
    if op["state"] == STATE_INTENT:
        raise RuntimeError(
            f"operation {operation_id} 還沒寫報告帳本（state=intent），"
            "不能先寫稽核事件——那會讓稽核帳本宣稱一件報告帳本查不到的事"
        )
    if op["state"] == STATE_COMPLETE:
        return op

    entry = audit_events.record_final_approval(
        op["run_id"],
        actor=op["actor"],
        actor_role=op["actor_role"],
        decision=op["decision"],
        thread_id=op["thread_id"],
        reason=op["reason"],
        before_status=op["runtime_before"],
        after_status=op["runtime_after"],
        operation_id=operation_id,
        disposition=op["disposition"],
        operation_digest=op["operation_digest"],
        idempotency_key=f"review_op:{operation_id}",
    )
    stored_digest = (entry.get("event") or {}).get("operationDigest")
    if stored_digest and stored_digest != op["operation_digest"]:
        raise ReviewOperationConflict(
            f"稽核帳本已有 operation_id {operation_id} 的事件，但內容指紋不同"
            f"（帳本 {stored_digest[:12]}… vs 本次 {op['operation_digest'][:12]}…）"
        )

    now = iso_now()
    with _connect(db_path) as conn:
        report_store._ensure_schema(conn)
        with db.write_txn(conn):
            conn.execute(
                "UPDATE review_operations SET state = ?, audit_seq = ?, "
                "audit_entry_hash = ?, completed_at = ?, updated_at = ?, last_error = NULL "
                "WHERE operation_id = ?",
                (
                    STATE_COMPLETE, entry.get("seq"), entry.get("entry_hash"),
                    now, now, operation_id,
                ),
            )
    result = get_operation(operation_id, db_path=db_path)
    assert result is not None
    return result


# ── 讀取／補寫 ─────────────────────────────────────────────────

def get_operation(
    operation_id: str, *, db_path: str | Path | None = None
) -> Optional[dict]:
    with _connect(db_path) as conn:
        report_store._ensure_schema(conn)
        row = conn.execute(
            "SELECT * FROM review_operations WHERE operation_id = ?", (operation_id,)
        ).fetchone()
    return _row_to_dict(row)


def list_operations(
    *, run_id: Optional[str] = None, state: Optional[str] = None,
    db_path: str | Path | None = None,
) -> list[dict]:
    clauses: list[str] = []
    params: list[Any] = []
    if run_id:
        clauses.append("run_id = ?")
        params.append(run_id)
    if state:
        clauses.append("state = ?")
        params.append(state)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _connect(db_path) as conn:
        report_store._ensure_schema(conn)
        rows = conn.execute(
            f"SELECT * FROM review_operations {where} ORDER BY created_at, operation_id",
            params,
        ).fetchall()
    return [dict(row) for row in rows]


def list_incomplete_operations(*, db_path: str | Path | None = None) -> list[dict]:
    """沒走完協定的操作＝待補的帳本證據。reconcile CLI 的輸入。"""
    placeholders = ", ".join("?" for _ in INCOMPLETE_STATES)
    with _connect(db_path) as conn:
        report_store._ensure_schema(conn)
        rows = conn.execute(
            f"SELECT * FROM review_operations WHERE state IN ({placeholders}) "
            "ORDER BY created_at, operation_id",
            list(INCOMPLETE_STATES),
        ).fetchall()
    return [dict(row) for row in rows]


def mark_operation_error(
    operation_id: str, error: str, *, db_path: str | Path | None = None
) -> None:
    """把失敗原因留在那一列上。**不改 state**——它仍然是待補的。"""
    with _connect(db_path) as conn:
        report_store._ensure_schema(conn)
        with db.write_txn(conn):
            conn.execute(
                "UPDATE review_operations SET last_error = ?, updated_at = ? "
                "WHERE operation_id = ?",
                (_truncate(error), iso_now(), operation_id),
            )


def reconcile_operation(
    operation_id: str,
    *,
    runtime_after: Optional[str] = None,
    db_path: str | Path | None = None,
) -> dict:
    """補完一個中斷的操作的**帳本步驟**。

    ⚠ **不會重跑 runtime resume。** 這個操作在工作流上早就生效了（checkpoint
    已前進），重跑等於把同一個人工決策套用兩次。本函式只負責把帳本追上。
    """
    op = get_operation(operation_id, db_path=db_path)
    if op is None:
        raise LookupError(f"review operation not found: {operation_id}")
    if op["state"] == STATE_COMPLETE:
        return op
    if op["state"] == STATE_INTENT:
        record_decision_ledger(
            operation_id,
            runtime_after=runtime_after or op["runtime_after"],
            db_path=db_path,
        )
    return append_audit_event(operation_id, db_path=db_path)


def finalize_operation(
    operation_id: str,
    *,
    runtime_after: Optional[str] = None,
    completed_at: Optional[str] = None,
    next_node: Optional[str] = None,
    db_path: str | Path | None = None,
) -> dict:
    """階段 2 ＋ 階段 3 一次做完（正常路徑用）。"""
    record_decision_ledger(
        operation_id,
        runtime_after=runtime_after,
        completed_at=completed_at,
        next_node=next_node,
        db_path=db_path,
    )
    return append_audit_event(operation_id, db_path=db_path)
