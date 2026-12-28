"""核可產物（approved artifact）——「人工核可的到底是哪一份 bytes」。

## 為什麼需要這個模組（階段 6 code review H-01）

階段 6 做完發布閘之後，外部程式審查指出一個我自己驗收時完全沒看到的漏洞：

> 發布閘只查 `workflowRunId` 對應的 DB 欄位；真正送去 renderer 的 `md` 是另一個
> 完全獨立、由 request body 提供的字串。

也就是說，我驗證的是「**有沒有**核可」，不是「核可的**是不是這一份**」。
一份已核可的 run_id 等於一張通行證，可以搭配任意 Markdown 產出正式格式公文。
更糟的是階段 6 自己的整合測試正好用「不同內容」測成功，把漏洞固定成了預期行為。

## 這個模組的定位

把「核可」從**指向一個 run**改成**指向一份不可變內容**：

- 核可時，把當下那份 canonical Markdown 原文寫進 `approved_artifacts`（append-only），
  同時把 `sha256` 與 `version` 回寫 `reports`。
- 發布時，renderer **只**從這裡讀內容。client 送來的 Markdown 只能拿來做
  一致性宣告（sha 對不上就拒絕並說明畫面內容與核可版本不同），永遠不會被輸出。

append-only 的意思是只有 INSERT：要更正內容就是重新核可、產生新的 version，
舊 version 仍在表裡。這樣「當時核可的是什麼」永遠查得回來。

## canonical 化

比對 sha 之前先做**最小限度**正規化，只處理不影響語意、卻會讓 sha 無謂變動的差異：

- 換行統一成 `\n`（Windows 前端送來的 `\r\n` 不該被當成不同內容）
- 去掉檔尾多餘空白行，保證結尾恰好一個 `\n`

刻意**不**做 trim 每行尾空白、不做 Unicode normalize、不動空白字元——
那些會改變 Markdown 語意（例如行尾兩個空白＝換行），正規化過頭等於偷改公文。
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any, Optional

from backend.services import db
from backend.services.runtime_persistence import iso_now
from backend.utils.hash_utils import compute_sha256

logger = logging.getLogger(__name__)


class ArtifactError(Exception):
    """核可產物寫入／讀取失敗。"""


def canonicalize(content: str) -> str:
    """比對與保存前的最小限度正規化（見模組說明）。"""
    if not isinstance(content, str):
        raise ArtifactError("content must be a string")
    text = content.replace("\r\n", "\n").replace("\r", "\n")
    text = text.rstrip("\n")
    if not text.strip():
        raise ArtifactError("content is empty")
    return f"{text}\n"


def content_sha256(content: str) -> str:
    """canonical 化之後的 SHA-256，發布閘與 renderer 都用這個值對帳。"""
    return compute_sha256(canonicalize(content))


def _resolve_path(db_path: str | Path | None) -> Path:
    return Path(db_path) if db_path is not None else db.get_db_path()


def _next_version(conn: sqlite3.Connection, run_id: str) -> int:
    row = conn.execute(
        "SELECT MAX(version) AS v FROM approved_artifacts WHERE run_id = ?", (run_id,)
    ).fetchone()
    current = row["v"] if row and row["v"] is not None else 0
    return int(current) + 1


def store_in_conn(
    conn: sqlite3.Connection,
    run_id: str,
    content: str,
    *,
    approved_by: str = "",
) -> dict[str, Any]:
    """在**呼叫端已開啟的 transaction 內**寫一筆核可產物，回傳 version 與 sha。

    刻意提供這個「吃現成 connection」的版本：核可（`reports` 轉 approved）與
    內容綁定必須在同一個 transaction 裡，否則會出現「已核可但查不到核可了什麼」
    的中間狀態，那正是 H-01 想消滅的東西。
    """
    if not run_id:
        raise ArtifactError("run_id is required")
    canonical = canonicalize(content)
    digest = compute_sha256(canonical)
    version = _next_version(conn, run_id)
    conn.execute(
        "INSERT INTO approved_artifacts "
        "(run_id, version, content_sha256, content, byte_size, approved_by, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            run_id, version, digest, canonical,
            len(canonical.encode("utf-8")), approved_by, iso_now(),
        ),
    )
    return {"runId": run_id, "version": version, "contentSha256": digest,
            "byteSize": len(canonical.encode("utf-8"))}


def get_artifact(
    run_id: str,
    *,
    version: Optional[int] = None,
    db_path: str | Path | None = None,
) -> Optional[dict[str, Any]]:
    """取回核可產物；`version` 未給時取最新一版。查無回 None。"""
    if not run_id:
        return None
    with db.connect(_resolve_path(db_path)) as conn:
        db.init_report_ledger_schema(conn)
        if version is None:
            row = conn.execute(
                "SELECT * FROM approved_artifacts WHERE run_id = ? "
                "ORDER BY version DESC LIMIT 1",
                (run_id,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM approved_artifacts WHERE run_id = ? AND version = ?",
                (run_id, int(version)),
            ).fetchone()
        if not row:
            return None
        record = dict(row)
        # 讀出來就地重算一次 sha：資料庫被人手動改過的話，這裡會抓到。
        actual = compute_sha256(record["content"])
        if actual != record["content_sha256"]:
            raise ArtifactError(
                f"approved artifact {run_id} v{record['version']} 內容與 SHA-256 不符"
                "（資料可能已被竄改），拒絕使用。"
            )
        return {
            "runId": record["run_id"],
            "version": int(record["version"]),
            "contentSha256": record["content_sha256"],
            "content": record["content"],
            "byteSize": int(record["byte_size"]),
            "approvedBy": record["approved_by"],
            "createdAt": record["created_at"],
        }
