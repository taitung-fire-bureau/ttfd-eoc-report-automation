"""A6 核准後，把已通過數值檢核的 ledger report 標記為 approved。

stdin 一行 JSON：
    {"runId": "...", "action": "check"}                 只查 DB 現況，不寫入
    {"runId": "...", "action": "approve", "actor": "...",
     "content": "<核可當下的處置報告 Markdown 原文>"}    核可並綁定內容

## `content` 為什麼是核可的一部分（code review H-01）

核可的對象是**一份內容**，不是一個 run_id。沒有 `content`，DB 只會留下
「這報被核可了」，之後任何一份 Markdown 都能拿這個 run_id 當通行證去產正式公文。
帶了 `content`，`approve_report()` 會在同一個 transaction 內把它寫成不可變的
核可產物並回寫 SHA-256；發布時 renderer 只讀那份 bytes。

`content` 允許不帶（舊 CLI 相容），但那樣核可出來的報**發布閘不會放行**
（`NO_APPROVED_ARTIFACT`）——寧可讓人多走一次核可，也不要發出一份沒人能證明
內容的正式公文。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.services.draft_manifest import (  # noqa: E402
    DraftMismatch,
    verify_draft_provenance,
)
from backend.services.report_store import approve_report, assert_report_publishable, check_report_replacement  # noqa: E402


def main() -> int:
    payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    run_id = str(payload.get("runId") or "")
    if payload.get("action") == "check":
        assert_report_publishable(run_id)
        # 帶了 content 就順便做**唯讀**的草稿出處驗證。
        # 為什麼要在 check 就做：真正的綁定發生在 approve（第 7 步），那時 session
        # 已 resolve、runtime 已 resume，這時才拒絕會留下「畫面顯示已核可、DB 沒核可」
        # 的殘局。出處不對是唯讀就能判定的事，就該在還沒寫任何東西時判定。
        content = payload.get("content")
        if isinstance(content, str) and content.strip():
            try:
                verify_draft_provenance(run_id, content)
                from backend.services import db
                from backend.services.freshness_review import assert_confirmed
                with db.connect(db.get_db_path()) as conn:
                    check_report_replacement(conn, run_id, payload.get("replacementRunId"))
                    assert_confirmed(conn, run_id, content, payload.get("notes"))
                    from backend.services.revision_validation import assert_revision_confirmed
                    assert_revision_confirmed(conn, run_id, content, payload.get("notes"))
            except DraftMismatch as exc:
                sys.stdout.write(json.dumps(
                    {"ok": False, "action": "check", "runId": run_id,
                     "reasonCode": exc.reason_code, "errorType": "business", "errorCode": "VALIDATION_ERROR", "error": exc.message,
                     "replacement": getattr(exc, "replacement", None)},
                    ensure_ascii=False))
                return 0
        sys.stdout.write(json.dumps({"ok": True, "action": "check", "runId": run_id},
                                    ensure_ascii=False))
        return 0

    content = payload.get("content")
    try:
        result = approve_report(
            run_id,
            actor=str(payload.get("actor") or ""),
            notes=str(payload.get("notes") or ""),
            replacement_run_id=payload.get("replacementRunId"),
            content=content if isinstance(content, str) and content.strip() else None,
        )
    except DraftMismatch as exc:
        # 這是業務拒絕（承辦人看得懂、也知道怎麼處理），不是程式錯誤：
        # 用 exit 0 + ok=false 回報，讓 Node 端能回 409 與白話說明，
        # 而不是把它變成一句「腳本掛了」的 500。
        sys.stdout.write(json.dumps(
            {"ok": False, "action": "approve", "runId": run_id,
             "reasonCode": exc.reason_code, "errorType": "business", "errorCode": "VALIDATION_ERROR", "error": exc.message,
                     "replacement": getattr(exc, "replacement", None)},
            ensure_ascii=False))
        return 0
    sys.stdout.write(json.dumps(
        {"ok": True, "action": "approve", "runId": run_id,
         "contentSha256": result.get("contentSha256"),
         "approvedVersion": result.get("version")},
        ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
