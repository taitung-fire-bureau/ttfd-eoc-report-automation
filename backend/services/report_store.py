"""報告帳本 store（每一報 / 每一步驟 / 操作 log）。

定位：展示/學術用的 SQLite 帳本，由 Python 工作流寫入，滿足「資料庫能
查到每一報、每一步驟、每筆 log」的需求。

設計：
    - 沿用 `backend/services/db.py` 的 `connect()`（WAL）+ `write_txn()`（BEGIN
      IMMEDIATE 序列化寫入，防多進程 lost-update）+ `init_report_ledger_schema()`。
    - 寫入為**單列 upsert / append**，非 read-all-modify-write-all。
    - schema 與 PostgreSQL 相容，未來可無痛升級（見 docs/technical/postgres_*.md）。

主線零變更：是否寫帳本由呼叫端的 `EOC_RUN_LEDGER` 旗標決定（見 workflow_runtime）。
本模組本身永遠可用，不讀旗標——讓單元測試可直接驗證。
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from backend.services import approved_artifacts, db, draft_manifest
from backend.models.evidence import SourceDescriptor
from backend.services.runtime_persistence import iso_now
from backend.utils.hash_utils import compute_sha256

logger = logging.getLogger(__name__)

# 守邊界：reports.payload / run_steps.payload 只放「流程 metadata」，不是看板欄位
# 數字的傾倒場（看板系統本身就有那些資料）。超過大小上限 → 記 warning（不靜默吞）；
# 出現明顯看板資料頂層鍵 → 記 warning，提醒呼叫端可能走錯表。
_PAYLOAD_MAX_BYTES = 8192
_BOARD_DATA_KEYS = frozenset(
    {"rain", "wind", "eventdetail", "statusheader", "raw_evidence", "evidence_chunks"}
)


def _resolve_path(db_path: str | Path | None) -> Path:
    return Path(db_path) if db_path is not None else db.get_db_path()


def _ensure_schema(conn) -> None:
    db.init_report_ledger_schema(conn)


def _loads_payload(raw: Any) -> dict:
    """把帳本裡的 payload 讀回 dict；壞掉或不是物件一律回空 dict。

    合併用。舊列可能是 `"{}"`、NULL，也可能是歷史遺留的壞 JSON——
    讀不回來時寧可從空的開始合併，也不要讓一次 upsert 整個炸掉。
    """
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _guard_metadata_payload(payload: Optional[dict], *, where: str) -> Optional[dict]:
    """檢查 reports/run_steps 的 metadata payload 是否守住邊界，回傳原 payload。

    只記 warning、不改寫資料（避免靜默吞掉呼叫端的真實意圖）：
    - 出現看板資料頂層鍵（rain/wind/eventdetail…）→ 疑似把看板數字塞進帳本。
    - 序列化大小超過 `_PAYLOAD_MAX_BYTES` → 疑似資料傾倒。
    """
    if not isinstance(payload, dict):
        return payload
    board_keys = _BOARD_DATA_KEYS.intersection(payload.keys())
    if board_keys:
        logger.warning(
            "[ReportLedger] %s payload 含看板資料鍵 %s——帳本只記流程 metadata，"
            "看板欄位數字應留在看板系統，請確認沒走錯表。",
            where,
            sorted(board_keys),
        )
    size = len(_dumps(payload).encode("utf-8"))
    if size > _PAYLOAD_MAX_BYTES:
        logger.warning(
            "[ReportLedger] %s payload 序列化 %d bytes 超過上限 %d——疑似資料傾倒，"
            "payload 應只放流程 metadata。",
            where,
            size,
            _PAYLOAD_MAX_BYTES,
        )
    return payload


def build_source_summary(value: Any) -> Optional[dict]:
    """把節點/state 的來源壓成帳本摘要；不保存正文或看板數值。"""
    candidates: list = []
    if isinstance(value, (list, tuple)):
        candidates.extend(value)
    elif isinstance(value, dict):
        for key in ("report_sources", "raw_evidence", "evidence_chunks"):
            if isinstance(value.get(key), list):
                candidates.extend(value[key])
        draft = value.get("draft_report")
        if isinstance(draft, dict) and isinstance(draft.get("sources"), list):
            candidates.extend(draft["sources"])

    sources: list[dict] = []
    seen: set[str] = set()
    for item in candidates:
        if isinstance(item, dict) and "source" in item:
            candidate = item.get("source")
        elif isinstance(item, dict) and "source_system" in item:
            candidate = item
        else:
            continue
        source = SourceDescriptor.from_dict(candidate)
        if source is None:
            continue
        data = source.to_dict()
        canonical = json.dumps(
            data, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        if canonical not in seen:
            seen.add(canonical)
            sources.append(data)
    if not sources:
        return None

    systems: dict[str, int] = {}
    modes: dict[str, int] = {}
    for source in sources:
        system = source["source_system"]
        mode = source["source_mode"]
        systems[system] = systems.get(system, 0) + 1
        modes[mode] = modes.get(mode, 0) + 1
    canonical_sources = json.dumps(
        sources, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return {
        "source_count": len(sources),
        "source_systems": systems,
        "source_modes": modes,
        "sources_digest": compute_sha256(canonical_sources),
    }


# ── 寫入 ────────────────────────────────────────────────────────

def _raise_if_approved(conn: sqlite3.Connection, run_id: str) -> None:
    """核准後凍結該報的檢核基準，避免同 run_id 重跑改寫歷史。"""
    row = conn.execute(
        "SELECT approved_at FROM reports WHERE run_id = ?", (run_id,)
    ).fetchone()
    if row and row["approved_at"]:
        raise ValueError("approved numeric report is immutable")

# ── 報告狀態的前進階梯（W4）────────────────────────────────────
#
# 數字越大＝流程走得越遠。**只有明確傳 `status_no_regress=True` 的呼叫端**會用到它，
# 其餘呼叫端行為完全不變（後寫的贏）。
#
# 不在表內的狀態一律放行：寧可讓未知狀態寫進去，也不要讓這張表在日後新增狀態時
# 安靜地把它吞掉——被擋掉的寫入沒有任何痕跡，那才是查不出來的那種缺陷。
_STATUS_RANK: Dict[str, int] = {
    "running": 10,          # run 開始
    "stopped": 20,          # 沒跑到草稿就停了（Format Gate 擋下、A5 產不出）
    "awaiting_review": 30,  # 草稿產出、數值檢核跑完，等人工審核
    "completed": 40,        # 人工決策完成
}


def _status_regresses(current: Optional[str], incoming: Optional[str]) -> bool:
    """`incoming` 是否比 `current` 更早？兩邊都在階梯上時才判定。"""
    current_rank = _STATUS_RANK.get((current or "").strip())
    incoming_rank = _STATUS_RANK.get((incoming or "").strip())
    if current_rank is None or incoming_rank is None:
        return False
    return incoming_rank < current_rank


def upsert_report(
    run_id: str,
    *,
    event: Optional[str] = None,
    report_seq: Optional[int] = None,
    report_time: Optional[str] = None,
    status: Optional[str] = None,
    overall_score: Optional[float] = None,
    verdict: Optional[str] = None,
    human_decision: Optional[str] = None,
    created_at: Optional[str] = None,
    completed_at: Optional[str] = None,
    event_key: Optional[str] = None,
    source_snapshot_id: Optional[str] = None,
    baseline_run_id: Optional[str] = None,
    validation_status: Optional[str] = None,
    publication_blocked: Optional[bool] = None,
    approved_at: Optional[str] = None,
    disposition: Optional[str] = None,
    review_operation_id: Optional[str] = None,
    payload: Optional[dict] = None,
    status_no_regress: bool = False,
    payload_merge: bool = False,
    db_path: str | Path | None = None,
) -> None:
    """新增或更新一報（run_id 為主鍵）。

    只有「明確傳入（非 None）」的欄位會覆蓋；其餘沿用既有值（COALESCE），
    讓「開始（status=running）」與「結束（status=completed + 分數）」可分兩次寫。

    ⚠ `human_decision='approved'` **不要從這裡寫**。核准是一條要走完才算數的鏈，
    只有 `approve_report()` 那個 transaction 有資格寫它（見該函式與
    `docs/technical/20260915_approval_field_ownership.md`）。其餘 runtime 決策
    請走 `record_runtime_decision()`。

    W0 順修：`payload` 未傳時，原本送的是字面 `"{}"`，`COALESCE(excluded.payload, ...)`
    因此永遠拿到非 NULL 值——**既有 payload 會被洗成空物件**，不是「不合併」而已
    （數值檢核寫進去的 `numeric_validation` 摘要，被後面任何一次 upsert 抹掉）。
    改成新列才用 `"{}"` 補 NOT NULL，更新時傳 NULL 讓 COALESCE 真的沿用舊值。

    W4 新增 `status_no_regress`：只在既有狀態沒有走得更遠時才寫 `status`
    （見 `_STATUS_RANK`）。給 run 開始那種「我只是宣告我開跑了」的呼叫端用——
    路徑乙的 HITL 會拿**同一個 run_id** 再啟動一次 runtime，若照單全收，
    數值檢核寫好的 `awaiting_review` 會被覆寫回 `running`。預設 False＝行為不變。

    W4 另增 `payload_merge`：把傳入的鍵**併進**既有 payload，而不是整份取代。
    同一個情境的第二種資料流失——start 送的 `{"triggerType", "title"}` 會把數值檢核
    寫進去的 `{"numeric_validation": ...}` 整份蓋掉。狀態守住了、摘要還是不見。
    預設 False＝行為不變（取代語意仍是多數呼叫端要的）。
    """
    if not run_id:
        raise ValueError("run_id is required")
    created_at = created_at or iso_now()
    payload = _guard_metadata_payload(payload, where="reports")
    payload_text = _dumps(payload) if payload is not None else None
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            _raise_if_approved(conn, run_id)
            effective_status = status
            if status_no_regress and status is not None:
                # 讀在同一個 write transaction 內，避免「讀完到寫入之間有人改了狀態」。
                # 判定為倒退就把 status 換成 None，交給既有的 COALESCE 沿用舊值——
                # 不必為此另寫一條 SQL 分支。
                current = conn.execute(
                    "SELECT status FROM reports WHERE run_id = ?", (run_id,)
                ).fetchone()
                if current is not None and _status_regresses(current["status"], status):
                    effective_status = None
            if payload_merge and payload is not None:
                existing = conn.execute(
                    "SELECT payload FROM reports WHERE run_id = ?", (run_id,)
                ).fetchone()
                merged = _loads_payload(existing["payload"]) if existing is not None else {}
                merged.update(payload)
                payload_text = _dumps(merged)
            conn.execute(
                """
                INSERT INTO reports (
                    run_id, event, report_seq, report_time, status,
                    overall_score, verdict, human_decision,
                    created_at, completed_at, payload, event_key,
                    source_snapshot_id, baseline_run_id, validation_status,
                    publication_blocked, approved_at, disposition, review_operation_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    event          = COALESCE(excluded.event, reports.event),
                    report_seq     = COALESCE(excluded.report_seq, reports.report_seq),
                    report_time    = COALESCE(excluded.report_time, reports.report_time),
                    status         = COALESCE(excluded.status, reports.status),
                    overall_score  = COALESCE(excluded.overall_score, reports.overall_score),
                    verdict        = COALESCE(excluded.verdict, reports.verdict),
                    human_decision = COALESCE(excluded.human_decision, reports.human_decision),
                    completed_at   = COALESCE(excluded.completed_at, reports.completed_at),
                    payload        = COALESCE(?, reports.payload),
                    event_key      = COALESCE(excluded.event_key, reports.event_key),
                    source_snapshot_id = COALESCE(excluded.source_snapshot_id, reports.source_snapshot_id),
                    baseline_run_id = COALESCE(excluded.baseline_run_id, reports.baseline_run_id),
                    validation_status = COALESCE(excluded.validation_status, reports.validation_status),
                    publication_blocked = COALESCE(excluded.publication_blocked, reports.publication_blocked),
                    approved_at = COALESCE(excluded.approved_at, reports.approved_at),
                    disposition = COALESCE(excluded.disposition, reports.disposition),
                    review_operation_id = COALESCE(
                        excluded.review_operation_id, reports.review_operation_id
                    )
                """,
                (
                    run_id, event, report_seq, report_time, effective_status,
                    overall_score, verdict, human_decision,
                    created_at, completed_at, payload_text or "{}", event_key,
                    source_snapshot_id, baseline_run_id, validation_status,
                    None if publication_blocked is None else int(publication_blocked), approved_at,
                    disposition, review_operation_id,
                    # ↑ 到這裡是 INSERT 的 VALUES；↓ 這一個是 DO UPDATE SET 裡的
                    # `payload = COALESCE(?, reports.payload)`（位置參數依它在 SQL
                    # 文字中出現的順序綁定，DO UPDATE 在 VALUES 之後，故排最末）。
                    payload_text,
                ),
            )


#: `record_runtime_decision()` 收得下的決策。`approved` 刻意不在裡面。
RUNTIME_DECISIONS = frozenset({"rejected", "changes_requested", "modified", "pending"})


def record_runtime_decision(
    run_id: str,
    decision: Optional[str],
    *,
    completed_at: Optional[str] = None,
    db_path: str | Path | None = None,
) -> None:
    """記下 runtime resume 後的人工決策——**除了核准以外**的那些（W0）。

    ## 為什麼核准要另外走一條路

    核准不是「把一個欄位設成 approved」，是一條要走完才算數的鏈：
    session resolve → runtime resume → 寫帳本 → 綁定核可產物 → 落稽核事件。
    `approve_report()` 是唯一把最後兩步和 `approved_at` 放在**同一個 transaction**
    裡的地方，所以只有它有資格寫 `human_decision='approved'`。

    修復前 `_safe_finalize_report` 在那條鏈的第二步就先把 `approved` 寫下去，
    之後任何一步失敗都會留下 `approved` + `approved_at=NULL` 的半成品。
    發布閘擋得住它（要求兩個欄位都在），但 N-1 基準查詢在修復前擋不住——
    下一報會拿一份沒核准完的版本當基準，而且**不會有任何告警**。

    退回、要求修正、修改、待處理都不會啟動那條鏈，也不會產生發布效果，
    所以照常從這裡寫。傳入 `approved` 一律 raise：這是寫死的權責邊界，
    不是可以用參數關掉的檢查。

    見 `docs/technical/20260915_approval_field_ownership.md`。
    """
    if not run_id:
        raise ValueError("run_id is required")
    normalized = (decision or "").strip().lower()
    if not normalized:
        return
    if normalized == "approved":
        raise ValueError(
            "approved 只能由 approve_report() 在核可 transaction 內寫入；"
            "runtime finalize 不得提前代寫（否則會留下 approved_at=NULL 的半成品，"
            "污染下一報的 N-1 基準）。"
        )
    if normalized not in RUNTIME_DECISIONS:
        raise ValueError(f"unknown runtime decision: {decision!r}")
    upsert_report(
        run_id, human_decision=normalized, completed_at=completed_at, db_path=db_path,
    )


def record_step(
    run_id: str,
    step_name: str,
    *,
    status: str = "ok",
    started_at: Optional[str] = None,
    ended_at: Optional[str] = None,
    duration_ms: Optional[int] = None,
    error_code: Optional[str] = None,
    payload: Optional[dict] = None,
    seq_no: Optional[int] = None,
    operation_id: Optional[str] = None,
    db_path: str | Path | None = None,
) -> int:
    """追加一筆步驟軌跡。seq_no 未給則自動取該 run 的下一個序號。回傳新列 id。

    `operation_id`（需求 2）：把這一步綁到某次人工審核操作，讓四表可關聯查詢。
    """
    if not run_id or not step_name:
        raise ValueError("run_id and step_name are required")
    ended_at = ended_at or iso_now()
    payload = _guard_metadata_payload(payload, where="run_steps")
    payload_text = _dumps(payload) if payload is not None else None
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            if seq_no is None:
                row = conn.execute(
                    "SELECT COALESCE(MAX(seq_no), 0) + 1 AS n FROM run_steps WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
                seq_no = int(row["n"])
            cur = conn.execute(
                """
                INSERT INTO run_steps (
                    run_id, seq_no, step_name, status,
                    started_at, ended_at, duration_ms, error_code, payload,
                    operation_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id, seq_no, step_name, status,
                    started_at, ended_at, duration_ms, error_code, payload_text,
                    operation_id,
                ),
            )
            row_id = cur.lastrowid
            assert row_id is not None  # INSERT 後 lastrowid 必有值
            return row_id


def append_action(
    action: str,
    *,
    username: Optional[str] = None,
    run_id: Optional[str] = None,
    timestamp: Optional[str] = None,
    payload: Optional[dict] = None,
    operation_id: Optional[str] = None,
    dedup_key: Optional[str] = None,
    db_path: str | Path | None = None,
) -> int:
    """追加一筆操作 log。回傳新列 id。

    `operation_id`（需求 2）：綁到某次人工審核操作。
    `dedup_key` 有 UNIQUE 索引——同一個操作重試不會寫成第二筆（撞鍵時回既有列 id，
    不 raise，因為「已經記過了」正是我們要的結果）。
    """
    if not action:
        raise ValueError("action is required")
    timestamp = timestamp or iso_now()
    payload_text = _dumps(payload if payload is not None else {})
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            if dedup_key:
                existing = conn.execute(
                    "SELECT id FROM action_log WHERE dedup_key = ?", (dedup_key,)
                ).fetchone()
                if existing is not None:
                    return int(existing["id"])
            cur = conn.execute(
                "INSERT INTO action_log "
                "(timestamp, username, action, run_id, payload, operation_id, dedup_key) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (timestamp, username, action, run_id, payload_text, operation_id, dedup_key),
            )
            row_id = cur.lastrowid
            assert row_id is not None  # INSERT 後 lastrowid 必有值
            return row_id


def record_alarm(
    run_id: str,
    step_name: str,
    alarm_type: str,
    *,
    code: Optional[str] = None,
    severity: Optional[str] = None,
    detail: Optional[str] = None,
    triggered_at: Optional[str] = None,
    operation_id: Optional[str] = None,
    db_path: str | Path | None = None,
) -> int:
    """追加一筆 agent 警示（A3 異常 / Hard Gate / Format Gate / Agent B FAIL）。回傳新列 id。

    讓「哪報 / 哪 agent / 觸發什麼 alarm」可直接查詢，不必從 run_steps.error_code 反推。
    """
    if not run_id or not alarm_type:
        raise ValueError("run_id and alarm_type are required")
    triggered_at = triggered_at or iso_now()
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            cur = conn.execute(
                """
                INSERT INTO run_alarms (
                    run_id, step_name, alarm_type, code, severity, detail, triggered_at,
                    operation_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id, step_name, alarm_type, code, severity, detail, triggered_at,
                    operation_id,
                ),
            )
            row_id = cur.lastrowid
            assert row_id is not None  # INSERT 後 lastrowid 必有值
            return row_id


def _first_match(record: dict) -> dict:
    """取精確 report token 命中的來源（新契約下一個 token 至多一筆）。"""
    matches = record.get("matches") or []
    return matches[0] if isinstance(matches, list) and matches and isinstance(matches[0], dict) else {}


def record_values(
    run_id: str,
    records: Sequence[dict],
    *,
    db_path: str | Path | None = None,
) -> int:
    """把一份草稿的逐一數值來源寫進 `report_values`（DEVLOG-061）。回傳寫入筆數。

    同一 run_id 重跑會先清掉舊列再寫，避免重試後同一個 provenance_id 出現兩份。
    """
    if not run_id:
        raise ValueError("run_id is required")
    rows = []
    for record in records or []:
        if not isinstance(record, dict):
            continue
        match = _first_match(record)
        source = match.get("source") if isinstance(match.get("source"), dict) else {}
        rows.append((
            run_id,
            record.get("provenance_id"),
            record.get("rendered"),
            record.get("value"),
            record.get("status"),
            record.get("admin_category"),
            record.get("chapter"),
            record.get("line_no"),
            match.get("table_id"),
            match.get("column"),
            match.get("row_label"),
            match.get("field"),
            match.get("derivation"),
            source.get("source_system"),
            source.get("source_mode"),
            source.get("source_record_id") or source.get("state_key"),
            match.get("actor"),
            match.get("reason"),
            match.get("recorded_at"),
            record.get("section"),
            record.get("start"),
            record.get("end"),
            record.get("location_id"),
            match.get("block_type") or record.get("block_type"),
            match.get("row_index"),
            match.get("column_index"),
            match.get("docx_bookmark"),
            match.get("canonical_key"),
            match.get("field_class"),
            source.get("source_locator"),
            source.get("source_field"),
            source.get("source_record_id"),
            _dumps(source) if source else None,
        ))
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            _raise_if_approved(conn, run_id)
            conn.execute("DELETE FROM report_values WHERE run_id = ?", (run_id,))
            if not rows:
                # W4：原本 `if not rows: return 0` 擋在 DELETE **之前**，於是「重跑時一個
                # 數值都抽不到」會讓上一輪的數字留在帳本裡，外觀還完全正常。那等同於拿
                # 舊資料冒充本報的來源，與階段 5「查無資料不得冒充資料庫值」直接相牴觸。
                # 清掉之後回 0＝這一報確實沒有可追溯的數值，不是「沒寫成功」。
                return 0
            conn.executemany(
                """
                INSERT INTO report_values (
                    run_id, provenance_id, rendered, value, status, admin_category,
                    chapter, line_no, table_id, column_name, row_label, field,
                    derivation, source_system, source_mode, source_ref,
                    actor, reason, recorded_at, section_name, start_offset,
                    end_offset, location_id, block_type, row_index, column_index,
                    docx_bookmark, canonical_key, field_class, source_locator,
                    source_field, source_record_id, source_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
    return len(rows)


def get_values(
    run_id: str,
    *,
    status: Optional[str] = None,
    provenance_id: Optional[str] = None,
    db_path: str | Path | None = None,
) -> List[dict]:
    """回查某報的數值來源；可依狀態或 provenance_id 過濾（第 7 項要求的回查入口）。"""
    sql = "SELECT * FROM report_values WHERE run_id = ?"
    params: list = [run_id]
    if status:
        sql += " AND status = ?"
        params.append(status)
    if provenance_id:
        sql += " AND provenance_id = ?"
        params.append(provenance_id)
    sql += " ORDER BY id"
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def record_source_snapshot(
    snapshot_id: str, run_id: str, event_key: str, report_seq: int,
    source_digest: str, payload: dict, *, db_path: str | Path | None = None,
) -> None:
    """寫入不可變來源快照；同 snapshot_id 內容不同時拒絕覆寫。"""
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        _raise_if_approved(conn, run_id)
        existing = conn.execute(
            "SELECT source_digest FROM source_snapshots WHERE snapshot_id = ?",
            (snapshot_id,),
        ).fetchone()
        if existing:
            if existing["source_digest"] != source_digest:
                raise ValueError("source snapshot id collision: immutable snapshot differs")
            return
        with db.write_txn(conn):
            conn.execute(
                "INSERT INTO source_snapshots "
                "(snapshot_id, run_id, event_key, report_seq, source_digest, created_at, payload) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (snapshot_id, run_id, event_key, report_seq, source_digest, iso_now(), _dumps(payload)),
            )


def record_value_checks(
    run_id: str, checks: Sequence[dict], *, baseline_run_id: Optional[str] = None,
    db_path: str | Path | None = None,
) -> int:
    """保存當報來源檢核、跨報檢核及表內公式檢核的逐規則結果。"""
    rows = []
    for check in checks or []:
        if not isinstance(check, dict):
            continue
        rows.append((
            run_id, check.get("scope") or "unknown", check.get("rule_id") or "unknown",
            check.get("severity"), check.get("status") or "not_checked",
            check.get("canonical_key"), baseline_run_id, check.get("message"),
            _dumps(check), iso_now(),
        ))
    if not rows:
        return 0
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            _raise_if_approved(conn, run_id)
            conn.execute("DELETE FROM report_value_checks WHERE run_id = ?", (run_id,))
            conn.executemany(
                "INSERT INTO report_value_checks "
                "(run_id, check_scope, rule_id, severity, status, canonical_key, "
                "baseline_run_id, message, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
    return len(rows)


def get_exact_approved_baseline(
    event_key: str, report_seq: int, *, db_path: str | Path | None = None,
) -> Optional[dict]:
    """只取同事件、精確 N-1、**核准真正完成**且自動檢核通過的報；絕不往更舊報次 fallback。

    ## 五個條件，缺一不可（W0，2026-09-15 收緊）

    原本只有前三條，而三條都可以在「核准其實沒走完」的情況下成立：

    - `approved_at IS NOT NULL`——`human_decision='approved'` 只代表**有人按了核准**。
      核准是一條鏈（session resolve → runtime resume → 寫帳本 → 綁定產物），
      中途失敗會留下 `approved` + `approved_at=NULL` 的半成品。發布閘拒絕它，
      這裡在修復前卻接受它，於是下一報拿沒核准完的版本當基準**且不會有任何告警**。
    - `approved_content_sha256 IS NOT NULL`——核可了「一個 run_id」不等於核可了
      「一份內容」。沒有綁定產物的核可，發布閘以 `NO_APPROVED_ARTIFACT` 拒絕放行；
      基準查詢必須用同一把尺，否則兩道守門對「什麼叫已核准」各說各話。
    - `publication_blocked = 0`（原為 `COALESCE(publication_blocked, 0) = 0`）——
      `NULL` 是「從來沒跑過數值檢核」（`_safe_start_report`、看板回溯產報建出來的列），
      不是「沒有被阻擋」。把未知當成通過，正是 fail-open。

    挑不中時回 `None`，由呼叫端落成 `NV-B001`（找不到合格基準，**標示本報未做跨報比對**，
    W3 起不因此阻擋發布——原本阻擋會造成「第一報沒核可 → 第二報永遠發不出去」的死結）——
    這是刻意的：寧可讓承辦人看到「沒有基準可比」，也不要拿髒資料安靜地比完。
    """
    target_seq = int(report_seq) - 1
    if target_seq < 1:
        return None
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        row = conn.execute(
            """
            SELECT * FROM reports
            WHERE event_key = ? AND report_seq = ?
              AND human_decision = 'approved'
              AND validation_status = 'passed'
              AND publication_blocked = 0
              AND approved_at IS NOT NULL
              AND approved_content_sha256 IS NOT NULL
            ORDER BY approved_at DESC, rowid DESC
            LIMIT 1
            """,
            (event_key, target_seq),
        ).fetchone()
        if not row:
            return None
        report = _report_row_to_dict(row)
        values = conn.execute(
            "SELECT * FROM report_values WHERE run_id = ? AND canonical_key IS NOT NULL ORDER BY id",
            (report["run_id"],),
        ).fetchall()
        report["values"] = [dict(value) for value in values]
        return report


def assert_report_publishable(
    run_id: str, *, db_path: str | Path | None = None,
) -> None:
    """DB 層發布前置條件；供 A6 resolve 前先查，避免只相信 session JSON。"""
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        row = conn.execute(
            "SELECT validation_status, publication_blocked FROM reports WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if not row:
            raise ValueError("report ledger row not found")
        if row["validation_status"] != "passed" or int(row["publication_blocked"] or 0):
            raise ValueError("numeric validation has not passed; publication is blocked")



def _existing_approval(run_id: str, *, db_path: str | Path | None = None) -> Optional[dict]:
    """這一報是否已經核可過？回既有的綁定結果（供 P0-C 的重試判斷）。"""
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        row = conn.execute(
            "SELECT approved_at, approved_content_sha256, approved_version "
            "FROM reports WHERE run_id = ?",
            (run_id,),
        ).fetchone()
    if not row or not row["approved_at"]:
        return None
    return {
        "runId": run_id,
        "version": row["approved_version"],
        "contentSha256": row["approved_content_sha256"],
    }


def check_report_replacement(conn, run_id, replacement_run_id=None):
    """Compare the acknowledged current edition inside the approval transaction."""
    current = conn.execute("SELECT event_key, report_seq, approved_at FROM reports WHERE run_id=?", (run_id,)).fetchone()
    if not current or current["approved_at"]:
        return None  # An idempotent retry is not another edition.
    old = conn.execute("""SELECT run_id, approved_at FROM reports
        WHERE event_key=? AND report_seq=? AND run_id<>?
        AND human_decision='approved' AND validation_status='passed'
        AND publication_blocked=0 AND approved_at IS NOT NULL
        AND approved_content_sha256 IS NOT NULL
        ORDER BY approved_at DESC, rowid DESC LIMIT 1""",
        (current["event_key"], current["report_seq"], run_id)).fetchone()
    actual = old["run_id"] if old else None
    if actual != replacement_run_id:
        info = {"runId": actual, "reportSeq": current["report_seq"],
                "approvedAt": old["approved_at"] if old else None}
        message = (f"同一事件第 {current['report_seq']} 報已有核准版本。再次核准將更新後續跨報比對的基準；舊版及既有報告的基準紀錄仍保留。"
                   if old else "原核准版本狀態已變更，請重新確認後再送出。")
        error = draft_manifest.DraftMismatch("REPORT_REPLACEMENT_CONFIRMATION", message)
        error.replacement = info
        raise error
    return dict(old) if old else None


def approve_report(
    run_id: str,
    *,
    actor: str = "",
    content: Optional[str] = None,
    notes: str = "",
    replacement_run_id: Optional[str] = None,
    db_path: str | Path | None = None,
) -> dict:
    """A6 發布核准：只有未阻擋且 validation_status=passed 的報可轉 approved。

    `content` 是**這次核可的那份 Markdown 原文**。給了就在同一個 transaction 內
    寫進 `approved_artifacts`（append-only）並把 sha/version 綁回本列——之後
    `/api/report-docx` 只會 render 這份 bytes，不會 render 呼叫端另外傳來的字串
    （階段 6 code review H-01：核可的是「一份內容」，不是「一個 run_id」）。

    不給 `content` 仍可核可（既有 CLI／舊資料相容），但那樣的核可**發布閘不放行**
    （`NO_APPROVED_ARTIFACT`）：沒有綁定內容的核可無法證明發出去的是被核可的東西。
    """
    # 階段 7 P0-C：核可流程的第 7 步失敗時，前面幾步（session resolve、runtime resume）
    # 已經寫入且無法回滾，承辦人重按一次是完全合理的動作。同一份內容重試必須回既有
    # 結果、不得 raise——否則「重試」會變成「永遠卡住」，正是 H-03 描述的殘局。
    #
    # 用**內容雜湊**判斷是不是同一次核可，不是用時間或次數：換了內容就不是重試，
    # 是另一次核可，必須擋下。
    already = _existing_approval(run_id, db_path=db_path)
    if already is not None:
        if content is None:
            retry_matches = already["contentSha256"] is None
        else:
            retry_matches = (
                already["contentSha256"] == approved_artifacts.content_sha256(content)
            )
        if retry_matches:
            return {**already, "idempotent": True}
        raise ValueError(
            "approved numeric report is immutable: 本報已核可並綁定另一份內容，"
            "不得以不同內容重複核可。"
        )

    assert_report_publishable(run_id, db_path=db_path)
    artifact = None
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            _raise_if_approved(conn, run_id)
            replaced = check_report_replacement(conn, run_id, replacement_run_id)
            from backend.services.freshness_review import assert_confirmed
            freshness_warnings = assert_confirmed(conn, run_id, content, notes)
            from backend.services.revision_validation import assert_revision_confirmed
            assert_revision_confirmed(conn, run_id, content, notes)
            if content is not None:
                # 階段 7 P0-A：核可之前先確認這份內容真的是本系統為這一報產出的。
                # 少了這一關，「綁定內容」只證明綁到了某份 bytes，不證明那份 bytes
                # 是 pipeline 吐出來的——reviewer 可以拿合法 run_id 配自寫草稿蓋章。
                draft_manifest.assert_is_pipeline_output(conn, run_id, content)
                artifact = approved_artifacts.store_in_conn(
                    conn, run_id, content, approved_by=actor,
                )
            conn.execute(
                "UPDATE reports SET human_decision='approved', approved_at=?, status='approved', "
                "approved_content_sha256=?, approved_version=? WHERE run_id=?",
                (
                    iso_now(),
                    artifact["contentSha256"] if artifact else None,
                    artifact["version"] if artifact else None,
                    run_id,
                ),
            )
            conn.execute(
                "INSERT INTO action_log (timestamp, username, action, run_id, payload) "
                "VALUES (?, ?, 'NUMERIC_VALIDATION_APPROVE', ?, ?)",
                (iso_now(), actor, run_id,
                 _dumps({"actor": actor, "freshnessWarnings": freshness_warnings,
                         "confirmationNotes": notes, "replacedReport": replaced,
                         "contentSha256": artifact["contentSha256"] if artifact else None,
                         "approvedVersion": artifact["version"] if artifact else None})),
            )
    return artifact or {"runId": run_id, "version": None, "contentSha256": None}


# ── 一次性遷移：action-log.json → action_log 表 ──────────────────

def _action_record_hash(record: Any) -> str:
    """整筆操作紀錄的內容雜湊，當作遷移的冪等鍵。

    刻意**不**用前端產生的 `id`：它來自 `Date.now()`，同一毫秒內的兩筆動作
    （例如 PUBLISH 與 REVIEW）會撞同一個 id；用 id 去重會默默漏掉合法紀錄。
    內容雜湊對 JSON-native 紀錄做 json round-trip 後仍穩定，重跑可正確比對。
    """
    return hashlib.sha256(
        json.dumps(record, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()


def _is_valid_action_record(rec: Any) -> bool:
    """遷移可接受的紀錄：必須是 dict 且有非空 `action`（缺 timestamp 可補）。"""
    return isinstance(rec, dict) and bool(rec.get("action"))


def _backfill_dedup_keys(conn: sqlite3.Connection) -> None:
    """為既有遷移列（payload 含 'id' 但 dedup_key 仍 NULL）回算雜湊補上（冪等）。

    讓「舊版遷入、尚無 dedup_key」的列也納入唯一約束，重跑才不會重複。
    runtime `append_action` 寫入的列 payload 無 'id' → 維持 NULL、不受唯一約束。
    須在呼叫端的 write_txn 內執行。
    """
    rows = conn.execute(
        "SELECT id, payload FROM action_log WHERE dedup_key IS NULL"
    ).fetchall()
    for row in rows:
        try:
            stored = json.loads(row["payload"])
        except (TypeError, json.JSONDecodeError):
            continue
        if not (isinstance(stored, dict) and "id" in stored):
            continue
        try:
            conn.execute(
                "UPDATE action_log SET dedup_key = ? WHERE id = ?",
                (_action_record_hash(stored), row["id"]),
            )
        except sqlite3.IntegrityError:
            # 既有資料本身已有重複內容 → 留一筆有 key、其餘維持 NULL，不中斷。
            continue


def _read_existing_dedup_keys_readonly(path: Path) -> set[str]:
    """唯讀取得既有 dedup_key 集合（供 dry-run）；**不建檔、不寫 WAL、不建 schema**。

    對「尚未 backfill」的舊遷移列（dedup_key NULL 但 payload 含 'id'）由 payload
    回算雜湊，使 dry-run 計數在 backfill 前後都準確。
    """
    if not path.exists():
        return set()
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        keys: set[str] = set()
        try:
            rows = conn.execute("SELECT payload, dedup_key FROM action_log").fetchall()
        except sqlite3.OperationalError:
            return set()  # 表還不存在
        for r in rows:
            if r["dedup_key"]:
                keys.add(r["dedup_key"])
                continue
            try:
                stored = json.loads(r["payload"])
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(stored, dict) and "id" in stored:
                keys.add(_action_record_hash(stored))
        return keys
    finally:
        conn.close()


def import_actions(
    records: Iterable[dict],
    *,
    db_path: str | Path | None = None,
    dry_run: bool = False,
) -> dict:
    """把 dashboard 的 `action-log.json` 紀錄冪等地遷入 action_log 表。

    - 冪等鍵＝整筆紀錄的內容雜湊（見 `_action_record_hash`），寫入 `dedup_key` 欄並由
      DB 唯一索引把關：以 `INSERT ... ON CONFLICT(dedup_key) DO NOTHING` 原子去重，
      不受讀取時序影響（無 TOCTOU 競態），且**不分有無前端 `id`** 都冪等。
    - 欄位對應：timestamp/username/action 取同名欄；run_id 取 `details.runId`；
      payload 存原始整筆紀錄（保留完整稽核脈絡，依保存政策決定完整保留）。
    - 輸入驗證：非 dict、缺 `action`、空 dict 一律計入 `skipped_invalid`、**不寫入**。
    - 整批在單一 `write_txn` 內寫入；先 backfill 既有列的 dedup_key 再插入。
    - `dry_run=True`：唯讀統計，**不建立/不修改任何檔案**。

    回傳：`{total, would_insert, inserted, skipped, skipped_invalid, dry_run}`。
    """
    records = list(records)
    skipped_invalid = sum(1 for r in records if not _is_valid_action_record(r))

    # 預先算 dedup_key；同批重複先收斂（保留首見），讓計數準確。
    keyed: list[tuple[str, dict]] = []
    batch_seen: set[str] = set()
    for rec in records:
        if not _is_valid_action_record(rec):
            continue
        key = _action_record_hash(rec)
        if key in batch_seen:
            continue
        batch_seen.add(key)
        keyed.append((key, rec))

    path = _resolve_path(db_path)

    if dry_run:
        existing = _read_existing_dedup_keys_readonly(path)
        would_insert = sum(1 for key, _ in keyed if key not in existing)
        return {
            "total": len(records),
            "would_insert": would_insert,
            "inserted": 0,
            "skipped": len(records) - skipped_invalid - would_insert,
            "skipped_invalid": skipped_invalid,
            "dry_run": True,
        }

    inserted = 0
    with db.connect(path) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            _backfill_dedup_keys(conn)
            for key, rec in keyed:
                details = rec.get("details")
                run_id = details.get("runId") if isinstance(details, dict) else None
                cur = conn.execute(
                    "INSERT INTO action_log (timestamp, username, action, run_id, payload, dedup_key) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(dedup_key) DO NOTHING",
                    (
                        rec.get("timestamp") or iso_now(),
                        rec.get("username"),
                        rec.get("action"),
                        run_id,
                        _dumps(rec),
                        key,
                    ),
                )
                if cur.rowcount and cur.rowcount > 0:
                    inserted += 1

    return {
        "total": len(records),
        "would_insert": inserted,
        "inserted": inserted,
        "skipped": len(records) - skipped_invalid - inserted,
        "skipped_invalid": skipped_invalid,
        "dry_run": False,
    }


# ── 讀取 ────────────────────────────────────────────────────────

def _report_row_to_dict(row) -> dict:
    d = dict(row)
    try:
        d["payload"] = json.loads(d.get("payload") or "{}")
    except (TypeError, json.JSONDecodeError):
        d["payload"] = {}
    return d


def record_cross_report_baseline(
    run_id: str, d_state: Optional[Mapping[str, Any]], *,
    db_path: str | Path | None = None,
) -> bool:
    """把本報的累計快照與觀測時間存進帳本，供**下一報**的 X1／X2 當基準（W3）。

    為什麼要存：X1／X2 原本吃前端送來的 `previousDState`，而它的寫入端
    `saveDStateSnapshot`（`dashboard/pages/index.js:307`）定義之後從未被呼叫，
    所以正式路徑上這兩道規則永遠拿到 `None`、永遠 skip。基準改由伺服器端
    向帳本要，寫入端就得是伺服器自己。

    **無條件寫入**，不看 `EOC_RUN_LEDGER`——比照 `validate_numeric_report`：
    這不是營運觀測資料，是下一報能不能做跨報比對的前提。旗標關著就不寫的話，
    「下一報有沒有比對過」會取決於當時旗標開了沒，那是查不出來的不一致。

    只挑 X1／X2 真正會用到的兩個鍵，不整份 d_state 倒進 payload：
    d_state 含雨量等大量逐站資料，整份存會讓 payload 膨脹，而且日後改了
    d_state 結構就會靜靜影響基準。回傳是否寫入成功。
    """
    if not isinstance(d_state, Mapping):
        return False
    cumulative = d_state.get("cumulative")
    observation_time = d_state.get("report_observation_time")
    if not isinstance(cumulative, Mapping) and not observation_time:
        return False
    baseline = {
        "cumulative": dict(cumulative) if isinstance(cumulative, Mapping) else None,
        "report_observation_time": observation_time,
    }
    # payload_merge=True：W4（commit 06c2dc6）的教訓——不 merge 就會把
    # `numeric_validation` 摘要整份蓋掉，狀態守住了、摘要還是不見。
    upsert_report(run_id, payload={"cross_report_baseline": baseline},
                  payload_merge=True, db_path=db_path)
    return True


def get_approved_cross_report_baseline(
    event_key: str, report_seq: int, *, db_path: str | Path | None = None,
) -> Optional[dict]:
    """取同事件第 N-1 報、**已核准**版本存下來的跨報基準。

    合格條件完全沿用 `get_exact_approved_baseline`（需求 3 已成立，不另立一把尺）：
    找不到合格報、或該報是 W3 之前產的（payload 沒有這個鍵）都回 `None`，
    由呼叫端落成明確 skip——「沒比」要說得出是哪一種沒比。
    """
    baseline = get_exact_approved_baseline(event_key, report_seq, db_path=db_path)
    if not baseline:
        return None
    stored = (baseline.get("payload") or {}).get("cross_report_baseline")
    if not isinstance(stored, dict):
        return None
    return {**stored, "baseline_run_id": baseline.get("run_id")}


def get_report(run_id: str, *, db_path: str | Path | None = None) -> Optional[dict]:
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        row = conn.execute("SELECT * FROM reports WHERE run_id = ?", (run_id,)).fetchone()
        return _report_row_to_dict(row) if row else None


def list_reports(
    event: Optional[str] = None, *, db_path: str | Path | None = None
) -> list[dict]:
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        if event:
            rows = conn.execute(
                "SELECT * FROM reports WHERE event = ? ORDER BY report_seq, created_at",
                (event,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM reports ORDER BY created_at DESC"
            ).fetchall()
        return [_report_row_to_dict(r) for r in rows]


def get_steps(run_id: str, *, db_path: str | Path | None = None) -> list[dict]:
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT * FROM run_steps WHERE run_id = ? ORDER BY seq_no, id",
            (run_id,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if d.get("payload"):
                try:
                    d["payload"] = json.loads(d["payload"])
                except (TypeError, json.JSONDecodeError):
                    pass
            out.append(d)
        return out


def get_actions(run_id: str, *, db_path: str | Path | None = None) -> list[dict]:
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT * FROM action_log WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if d.get("payload"):
                try:
                    d["payload"] = json.loads(d["payload"])
                except (TypeError, json.JSONDecodeError):
                    pass
            out.append(d)
        return out


def get_alarms(run_id: str, *, db_path: str | Path | None = None) -> list[dict]:
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT * FROM run_alarms WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
        return [dict(r) for r in rows]


# ── 跑圖即記步驟（給 workflow_runtime 用，可選） ───────────────────

def _extract_error_code(state_update: Any) -> Optional[str]:
    """從節點輸出取第一個 active_error 代碼（若有）。"""
    if not isinstance(state_update, dict):
        return None
    errors = state_update.get("active_errors")
    if isinstance(errors, list) and errors:
        first = errors[0]
        if isinstance(first, dict):
            return first.get("code")
    return None


def _extract_alarms(node_name: str, state_update: Any) -> list[dict]:
    """從單一節點輸出萃取所有警示，供 run_alarms 落帳（alarm 變一等公民）。

    來源皆為既有 state 欄位（見 backend/graph/state.py）：
    - `active_errors`：A3 異常 / Hard Gate / E004 逾時等（**全部**，非只第一筆）。
    - `format_gate_*`：Format Gate 失敗（verdict=FAIL 或 passed=False）。
    - `source_conflicts`：跨來源雙值衝突（E008）。
    - `source_degradations`：來源降級；`status=fallback_used` 為已自動切備援（E012／P3），
      其餘（過期備援／主備皆不可用）為 E011／P2。
    - `scorecard.verdict == "FAIL"`：Agent B 整體未過（detail 帶 failed_reasons + 分數）。
    - `scorecard.verdict == "NOT_ASSESSED"`：AI 品質提示不可用（E015／P3）——
      **與 agent_b_fail 分開記**，否則「AI 停擺」會被稽核當成「品質不合格」計數（DEVLOG-060）。
    - `cross_report_skips`：跨報比對「因故沒比」的可稽核記錄（P4，僅記錄）。
    - `logic_check_results`：邏輯自洽規則中 status=skip 者（P4，僅記錄）。
    """
    if not isinstance(state_update, dict):
        return []
    alarms: list[dict] = []

    errors = state_update.get("active_errors")
    if isinstance(errors, list):
        for err in errors:
            if not isinstance(err, dict):
                continue
            alarms.append(
                {
                    "alarm_type": "active_error",
                    "code": err.get("code"),
                    "severity": err.get("severity"),
                    "detail": err.get("description"),
                }
            )

    fg_verdict = state_update.get("format_gate_verdict")
    fg_passed = state_update.get("format_gate_passed")
    if fg_verdict == "FAIL" or fg_passed is False:
        failures = state_update.get("format_gate_failures") or []
        alarms.append(
            {
                "alarm_type": "format_gate",
                "code": "FORMAT_GATE_FAIL",
                "severity": "P2",
                "detail": "; ".join(str(f) for f in failures) if failures else None,
            }
        )

    # 衝突旗標（E008）：任何節點 emit `source_conflicts` 即自動落帳，
    # detail 存整筆結構化旗標 JSON（雙值+建議+理由+人工確認旗標），供後台稽核查詢。
    conflicts = state_update.get("source_conflicts")
    if isinstance(conflicts, list):
        for c in conflicts:
            if not isinstance(c, dict):
                continue
            alarms.append(
                {
                    "alarm_type": "source_conflict",
                    "code": "E008",
                    "severity": c.get("severity") or "P2",
                    "detail": _dumps(c),
                }
            )

    # 降級旗標（DEVLOG-058／059）：任何節點 emit `source_degradations` 即自動落帳。
    # 依 status 分兩碼，**不要合併**——「已自動切到備援、報告照樣出得來」與「主備皆失效、
    # 只能轉人工」是兩種完全不同的營運事件，混同一碼會讓稽核無法用 alarm 直接計數：
    #   fallback_used → E012 / P3（記錄不阻擋）
    #   其餘（fallback_stale / no_source_available）→ E011 / P2
    degradations = state_update.get("source_degradations")
    if isinstance(degradations, list):
        for d in degradations:
            if not isinstance(d, dict):
                continue
            used_fallback = d.get("status") == "fallback_used"
            alarms.append(
                {
                    "alarm_type": "source_fallback" if used_fallback else "source_degradation",
                    "code": "E012" if used_fallback else "E011",
                    "severity": d.get("severity") or ("P3" if used_fallback else "P2"),
                    "detail": _dumps(d),
                }
            )

    # 跨報比對 skip（DEVLOG-060）：原本所有 skip 都只 logger.warning，
    # 「因缺鍵／事件切換／合法歸零而沒比」對稽核完全不可見。P4＝僅記錄，不是異常。
    cross_skips = state_update.get("cross_report_skips")
    if isinstance(cross_skips, list):
        for sk in cross_skips:
            if not isinstance(sk, dict):
                continue
            alarms.append(
                {
                    "alarm_type": "cross_report_skip",
                    "code": sk.get("reason"),
                    "severity": "P4",
                    "detail": _dumps(sk),
                }
            )

    # 邏輯自洽規則的 skip（DEVLOG-060）：哪幾條規則因缺基準資料而沒跑，必須查得到。
    logic_results = state_update.get("logic_check_results")
    if isinstance(logic_results, list):
        for res in logic_results:
            if not isinstance(res, dict) or res.get("status") != "skip":
                continue
            alarms.append(
                {
                    "alarm_type": "logic_check_skip",
                    "code": res.get("rule_id"),
                    "severity": "P4",
                    "detail": res.get("skip_reason"),
                }
            )

    scorecard = state_update.get("scorecard")
    if isinstance(scorecard, dict) and scorecard.get("verdict") == "NOT_ASSESSED":
        alarms.append(
            {
                "alarm_type": "ai_quality_unavailable",
                "code": "E015",
                "severity": "P3",
                "detail": scorecard.get("ai_quality_detail")
                or "AI 品質提示未執行，前三道固定檢查不受影響",
            }
        )

    # DEVLOG-061：數值來源檢核。unsourced（有數字對不到來源）與 not_checked（檢核跑不動）
    # 分開記——「查出問題」與「根本沒查」在稽核上是兩件事，不可混為一談。
    value_summary = state_update.get("value_provenance_summary")
    if isinstance(value_summary, dict):
        if value_summary.get("status") == "not_checked":
            alarms.append({
                "alarm_type": "value_provenance_not_checked",
                "code": "E016",
                "severity": "P2",
                "detail": value_summary.get("note") or "數值來源檢核未能執行",
            })
        elif value_summary.get("unsourced_count"):
            samples = value_summary.get("unsourced") or []
            alarms.append({
                "alarm_type": "unsourced_value",
                "code": "E016",
                "severity": "P2",
                "detail": json.dumps({
                    "unsourced_count": value_summary.get("unsourced_count"),
                    "total": value_summary.get("total"),
                    "digest": value_summary.get("digest"),
                    "samples": samples[:10],
                }, ensure_ascii=False),
            })

    if isinstance(scorecard, dict) and scorecard.get("verdict") == "FAIL":
        reasons = scorecard.get("failed_reasons") or []
        score = scorecard.get("overall_weighted_score")
        threshold = scorecard.get("passing_threshold")
        detail = "; ".join(str(r) for r in reasons) if reasons else None
        if score is not None:
            detail = f"score={score} threshold={threshold}" + (f"; {detail}" if detail else "")
        alarms.append(
            {
                "alarm_type": "agent_b_fail",
                "code": "AGENT_B_FAIL",
                "severity": "P2",
                "detail": detail,
            }
        )

    return alarms


def record_state_alarms(
    run_id: str,
    step_name: str,
    state: Any,
    *,
    triggered_at: Optional[str] = None,
    db_path: str | Path | None = None,
) -> int:
    """從單一狀態萃取所有警示並逐筆落 run_alarms，回傳寫入筆數。

    兩處共用：
    - 跑圖時逐節點記（`run_graph_with_step_ledger`）。
    - **start 時記 hard_gate 觸發的 active_errors**：hard_gate 子圖在 `interrupt()`
      前不會以節點 update emit active_errors，若只靠逐節點串流，hard_gate 觸發路徑
      的 alarm 會整段漏記（見 workflow_runtime._safe_record_initial_alarms）。
    """
    alarms = _extract_alarms(step_name, state)
    triggered_at = triggered_at or iso_now()
    for alarm in alarms:
        record_alarm(
            run_id,
            step_name,
            alarm["alarm_type"],
            code=alarm.get("code"),
            severity=alarm.get("severity"),
            detail=alarm.get("detail"),
            triggered_at=triggered_at,
            db_path=db_path,
        )
    return len(alarms)


def run_graph_with_step_ledger(app, input_state, config, run_id: str) -> dict:
    """以 stream(updates) 跑圖並逐節點寫 run_steps。

    回傳與 `app.invoke` 相容的結果 dict（含 `__interrupt__` 清單），讓呼叫端沿用
    既有 interrupt 解析；最終狀態仍由呼叫端 `app.get_state(config)` 取得。
    """
    interrupts: list = []
    prev_end = iso_now()
    for chunk in app.stream(input_state, config=config, stream_mode="updates"):
        if not isinstance(chunk, dict):
            continue
        now = iso_now()
        for node_name, state_update in chunk.items():
            if node_name == "__interrupt__":
                # stream 的中斷事件值為 Interrupt tuple/list
                if isinstance(state_update, (list, tuple)):
                    interrupts.extend(state_update)
                else:
                    interrupts.append(state_update)
                continue
            if node_name.startswith("__"):  # 其他非節點事件
                continue
            record_step(
                run_id,
                node_name,
                status="ok",
                started_at=prev_end,
                ended_at=now,
                error_code=_extract_error_code(state_update),
                payload=build_source_summary(state_update),
            )
            # alarm 變一等公民：每個節點的所有警示另落 run_alarms（可直接查詢）。
            record_state_alarms(run_id, node_name, state_update, triggered_at=now)
        prev_end = now
    return {"__interrupt__": interrupts}
