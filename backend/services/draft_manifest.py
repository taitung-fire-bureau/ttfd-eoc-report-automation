"""草稿清單（draft manifest）——「這份草稿真的是本系統產出的嗎」。

## 為什麼需要這個模組（階段 6 code review 第二輪 P0-A）

階段 6 的 `approved_artifacts` 把核可從「指向一個 run」改成「指向一份不可變 bytes」，
擋掉了「核可**之後**偷換內容」。但 外部第二輪審查 指出還有更深的一層：

> `POST /api/hitl/sessions` 接受 client 提供的 `runId` + `draftReport`；
> DB 二次驗證只確認**該 run 的數值狀態**，沒有確認**那份草稿是這個 run 產出的**。

reviewer 同時有建立 session 與核可的權限，於是可以拿一個合法 `passed` 的 runId
搭配自己寫的草稿去核可——**鎖裝在門上，門框卻是使用者遞進來的**。
綁定機制運作完全正常，只是綁到了一份系統從來沒產生過的內容。

## 這個模組的定位

在 pipeline **產出草稿的當下**，於伺服器端把那份 canonical Markdown 存成不可變紀錄。
之後核可時，送進來的內容必須雜湊命中這一報的某一版草稿，否則一律拒絕核可。

於是三個問題各有各的答案，不會再互相冒充：

| 問題 | 由誰回答 |
|---|---|
| 這一報的數值檢核過了嗎 | `reports.validation_status` |
| 這份內容是本系統產出的嗎 | **本模組** |
| 人核可的是哪一份 bytes | `approved_artifacts` |

## 刻意的設計選擇

- **append-only**：同一個 run 重跑會產生新的 version，舊版仍在。核可時只要命中
  任何一版即可——重跑後承辦人畫面上可能還是上一版，那份仍然是系統產出的東西，
  不該因為版本較舊就被當成偽造。
- **sha 用 `approved_artifacts.content_sha256`**：兩邊必須用同一套 canonical 化，
  否則會出現「內容明明一樣卻對不上」的假警報。
- **不看數值、不看來源**：那些是別的關卡的職責。本模組只回答「是不是這台機器吐出來的」。
"""

from __future__ import annotations

import logging
import json
import sqlite3
from pathlib import Path
from typing import Any, Optional

from backend.services import approved_artifacts, db
from backend.services.runtime_persistence import iso_now
from backend.utils.hash_utils import compute_sha256

logger = logging.getLogger(__name__)

# 核可被拒的兩種原因，供 CLI 與前端分流出不同的白話訊息。
NO_DRAFT_MANIFEST = "NO_DRAFT_MANIFEST"
DRAFT_MISMATCH = "DRAFT_MISMATCH"

DENIAL_MESSAGES = {
    NO_DRAFT_MANIFEST: (
        "這一報在系統裡沒有留下任何草稿紀錄，無法確認要核可的內容是本系統產製的，"
        "禁止核可。請重新執行產報流程後再審核。"
    ),
    DRAFT_MISMATCH: (
        "要核可的內容與系統產出的草稿不一致，禁止核可。"
        "報告內容不得在審核畫面上直接修改；如需訂正，請回災情看板來源列修正後重新產報。"
    ),
}


class DraftManifestError(Exception):
    """草稿清單寫入／讀取失敗。"""


class DraftMismatch(Exception):
    """要核可的內容不是這一報的系統產出。`reason_code` 供呼叫端分流。"""

    def __init__(self, reason_code: str, message: Optional[str] = None) -> None:
        super().__init__(message or DENIAL_MESSAGES.get(reason_code, reason_code))
        self.reason_code = reason_code
        self.message = message or DENIAL_MESSAGES.get(reason_code, reason_code)


def _resolve_path(db_path: str | Path | None) -> Path:
    return Path(db_path) if db_path is not None else db.get_db_path()


def _next_version(conn: sqlite3.Connection, run_id: str) -> int:
    row = conn.execute(
        "SELECT MAX(version) AS v FROM draft_manifests WHERE run_id = ?", (run_id,)
    ).fetchone()
    current = row["v"] if row and row["v"] is not None else 0
    return int(current) + 1


def store_in_conn(
    conn: sqlite3.Connection,
    run_id: str,
    content: str,
    *,
    report_seq: Optional[int] = None,
    event: Optional[str] = None,
    sources: Any = None,
    value_summary: Any = None,
    freshness_warnings: Any = None,
) -> dict[str, Any]:
    """在呼叫端已開啟的 transaction 內寫一筆草稿清單。"""
    if not run_id:
        raise DraftManifestError("run_id is required")
    canonical = approved_artifacts.canonicalize(content)
    digest = compute_sha256(canonical)
    if freshness_warnings:
        conn.execute("INSERT OR IGNORE INTO draft_freshness_reviews VALUES (?, ?, ?)",
                     (run_id, digest, json.dumps(freshness_warnings, ensure_ascii=False)))

    # 已經有一模一樣的內容就不再寫新版：pipeline 重跑但草稿沒變時，
    # 沒必要讓 version 一直長，否則稽核看到的是雜訊不是事件。
    existing = conn.execute(
        "SELECT version FROM draft_manifests WHERE run_id = ? AND content_sha256 = ?",
        (run_id, digest),
    ).fetchone()
    if existing:
        return {"runId": run_id, "version": int(existing["version"]),
                "contentSha256": digest, "created": False}

    version = _next_version(conn, run_id)
    conn.execute(
        "INSERT INTO draft_manifests "
        "(run_id, version, content_sha256, content, byte_size, report_seq, event, "
        " sources_digest, value_digest, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run_id,
            version,
            digest,
            canonical,
            len(canonical.encode("utf-8")),
            int(report_seq) if report_seq is not None else None,
            event,
            compute_sha256(sources) if isinstance(sources, dict) else (
                compute_sha256({"items": sources}) if sources else None
            ),
            compute_sha256(value_summary) if isinstance(value_summary, dict) else None,
            iso_now(),
        ),
    )
    return {"runId": run_id, "version": version, "contentSha256": digest, "created": True}


def record_draft(
    run_id: str,
    content: str,
    *,
    report_seq: Optional[int] = None,
    event: Optional[str] = None,
    sources: Any = None,
    value_summary: Any = None,
    freshness_warnings: Any = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """把 pipeline 剛產出的草稿存成不可變紀錄（自行開 transaction）。"""
    with db.connect(_resolve_path(db_path)) as conn:
        db.init_report_ledger_schema(conn)
        with db.write_txn(conn):
            return store_in_conn(
                conn, run_id, content,
                report_seq=report_seq, event=event,
                sources=sources, value_summary=value_summary,
                freshness_warnings=freshness_warnings,
            )


def get_draft(
    run_id: str,
    *,
    version: Optional[int] = None,
    db_path: str | Path | None = None,
) -> Optional[dict[str, Any]]:
    """取回草稿清單；`version` 未給時取最新一版。查無回 None。"""
    if not run_id:
        return None
    with db.connect(_resolve_path(db_path)) as conn:
        db.init_report_ledger_schema(conn)
        if version is None:
            row = conn.execute(
                "SELECT * FROM draft_manifests WHERE run_id = ? ORDER BY version DESC LIMIT 1",
                (run_id,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM draft_manifests WHERE run_id = ? AND version = ?",
                (run_id, int(version)),
            ).fetchone()
    if not row:
        return None
    record = dict(row)
    actual = compute_sha256(record["content"])
    if actual != record["content_sha256"]:
        raise DraftManifestError(
            f"draft manifest {run_id} v{record['version']} 內容與 SHA-256 不符"
            "（資料可能已被竄改），拒絕使用。"
        )
    return {
        "runId": record["run_id"],
        "version": int(record["version"]),
        "contentSha256": record["content_sha256"],
        "content": record["content"],
        "byteSize": int(record["byte_size"]),
        "reportSeq": record["report_seq"],
        "event": record["event"],
        "createdAt": record["created_at"],
    }


def assert_is_pipeline_output(
    conn: sqlite3.Connection, run_id: str, content: str
) -> dict[str, Any]:
    """在核可的 transaction 內確認 `content` 是這一報的系統產出。

    命中任何一版即可（見模組說明的「append-only」段落）。不命中就 raise——
    這裡刻意**不**提供「找不到就放行」的選項：不知道內容從哪來，就不該蓋章。
    """
    rows = conn.execute(
        "SELECT version, content_sha256 FROM draft_manifests WHERE run_id = ? ORDER BY version",
        (run_id,),
    ).fetchall()
    if not rows:
        raise DraftMismatch(NO_DRAFT_MANIFEST)

    digest = approved_artifacts.content_sha256(content)
    for row in rows:
        if row["content_sha256"] == digest:
            return {"runId": run_id, "version": int(row["version"]), "contentSha256": digest}
    raise DraftMismatch(DRAFT_MISMATCH)


def verify_draft_provenance(
    run_id: str, content: str, *, db_path: str | Path | None = None
) -> dict[str, Any]:
    """唯讀版的出處驗證：自行開連線，不寫任何東西。

    給核可流程的「唯讀階段」用。真正綁定時 `approve_report` 會在 transaction 內
    再驗一次（`assert_is_pipeline_output`）——兩次驗證不是重複：這一次是為了在
    還沒寫任何東西前就拒絕，另一次是為了防止兩次之間有人插隊改資料。
    """
    with db.connect(_resolve_path(db_path)) as conn:
        db.init_report_ledger_schema(conn)
        return assert_is_pipeline_output(conn, run_id, content)
