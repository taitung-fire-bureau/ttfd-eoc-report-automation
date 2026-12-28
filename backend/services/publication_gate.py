"""發布閘（階段 6）——「什麼叫做正式發布版本」的唯一定義。

## 為什麼要有這個模組

階段 5 之前，系統裡有兩道獨立的守門：

1. `report_store.assert_report_publishable()` — 數值檢核有沒有過（能不能**核可**）。
2. `dashboard/pages/api/hitl/review.js` 的 fail-closed 守門 — 承辦人**核可時**的前置檢查。

兩道都是「核可前」的閘。但「核可完之後，誰能把它變成一份可以送出去的正式文件」
**從來沒有人擋**——`/api/report-docx` 只要有 editor 權限就能把任意 Markdown 轉成
範本 A 格式的 DOCX，`workflowRunId` 傳進去卻從未被驗證（階段 6 驗收查出，G2/G6）。

本模組補上那一道，並且把「正式發布版本」的判準**收斂成單一定義**，讓 Node 端、
Python CLI、未來路徑合流後的 LangGraph 節點都問同一個函式，不會各自寫一套 `if`。

## 「正式發布版本」的必要條件（全部成立才放行）

1. 帳本裡有這一報（`reports.run_id`）——沒有紀錄＝這份內容不是本系統產的，不放行。
2. `validation_status = 'passed'` —— 自動數值檢核通過。
3. `publication_blocked` **明確為整數 0** —— 沒有被 P1/P2 阻擋。
4. `human_decision = 'approved'` —— **人工核可過**。
5. `approved_at` 是可解析的 ISO 時間 —— 核可有明確發生時點。
6. `approved_content_sha256` 存在，且 `approved_artifacts` 裡查得到對應那一版的
   內容、就地重算 SHA-256 也相符 —— **核可綁到了一份具體的 bytes**。

第 4／5 條是階段 6 的落點（「AI 只能產生草稿、未經人工核可不得成為正式發布版本」）。
第 6 條是階段 6 code review 後補的 H-01：只有前五條時，「已核可」只證明了
**某一報**通過核可，不能證明**現在要送去 render 的這份內容**就是被核可的那份。

## H-06：未知一律不當成安全

第 3／5 條刻意寫得很硬：

- `publication_blocked` 是 `NULL`（舊資料、寫入中斷）→ **拒絕**，不當成 0。
  「不知道有沒有被擋」和「確定沒被擋」是兩件事，把前者降級成後者就是 fail-open。
- `approved_at` 是空白字串、或解析不出時間 → **拒絕**。有值不等於是合法時間。

## 定位：這是「引擎」不是「排版」

依 `docs/technical/20260830_pipeline_paths_map.md` 的準則，本模組屬於實際判斷邏輯
（引擎），不管未來路徑合流怎麼接線都會被留用，所以現在就該做完整；至於「哪個
節點在哪個時機呼叫它」（排版）則各路徑自行接線。
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from backend.services import approved_artifacts, db

logger = logging.getLogger(__name__)


class PublicationDenied(Exception):
    """未達發布條件。`reason_code` 供呼叫端分流，`message` 是給承辦人看的白話。"""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.message = message


# 白話訊息集中在此，Node 端只轉發、不自己另編一套說法（避免兩邊講法不一致）。
_DENIAL_MESSAGES = {
    "NOT_IN_LEDGER": (
        "這份內容在報告帳本裡查不到對應紀錄，無法確認它是本系統產製並檢核過的版本，"
        "禁止輸出正式格式文件。請重新執行產報流程。"
    ),
    "VALIDATION_NOT_PASSED": (
        "本報的自動數值檢核尚未通過，禁止發布。請回災情看板來源列訂正後重新產報；"
        "人工備註不能覆寫數值錯誤。"
    ),
    "PUBLICATION_BLOCKED": (
        "本報已被數值檢核標記為禁止發布（P1／P2 等級異常）。請回來源訂正後重新產報。"
    ),
    "NOT_APPROVED": (
        "本報尚未經人工核可，目前只是 AI 草稿，不能輸出為正式發布版本。"
        "請先由具審核權限的同仁在 A6 審核畫面完成核可。"
    ),
    # H-06：以下兩條是「資料狀態不明」，不是「業務條件未達成」。訊息要講清楚
    # 這是資料問題、要找系統管理員，不要讓承辦人以為自己少按了哪個按鈕。
    "BLOCK_FLAG_UNKNOWN": (
        "本報的「是否禁止發布」欄位是空值，系統無法確認它有沒有被檢核阻擋，"
        "一律不予發布。請聯繫系統管理員確認該報的檢核結果後重新產報。"
    ),
    "INVALID_APPROVED_AT": (
        "本報的核可時間不是合法的時間格式，無法證明核可確實發生過，一律不予發布。"
        "請聯繫系統管理員檢查報告帳本後重新走一次核可流程。"
    ),
    # H-01：核可存在，但沒綁到任何一份內容。
    "NO_APPROVED_ARTIFACT": (
        "本報雖有核可紀錄，卻沒有保存「被核可的那一份內容」，因此無法證明要輸出的"
        "文件就是當初核可的版本，一律不予發布。請重新走一次人工核可流程。"
    ),
    "ARTIFACT_MISSING": (
        "查不到本報已核可版本的內容（核可產物遺失），不予發布。"
        "請聯繫系統管理員確認報告帳本後重新走一次核可流程。"
    ),
    "ARTIFACT_CORRUPT": (
        "本報已核可版本的內容與其雜湊值不符，內容可能已被竄改，一律不予發布。"
        "請聯繫系統管理員稽核報告帳本。"
    ),
}


def _block_flag_state(raw: Any) -> str:
    """`publication_blocked` 的三態：'clear'（明確 0）／'blocked'／'unknown'。

    H-06：原本寫 `int(row.get(...) or 0)`，把 `NULL` 讀成 0，等於把「未知」
    當成「安全」。這裡改成明確列舉，任何非 0 的整數值也視為 blocked
    （出現非預期值時偏保守），只有真正的整數 0 才叫做沒被擋。
    """
    if raw is None:
        return "unknown"
    if isinstance(raw, bool):
        return "blocked" if raw else "clear"
    if isinstance(raw, int):
        return "clear" if raw == 0 else "blocked"
    # SQLite 欄位型別寬鬆，可能存進字串；能轉整數就照整數判，轉不出來就是未知。
    text = str(raw).strip()
    if not text:
        return "unknown"
    try:
        return "clear" if int(text) == 0 else "blocked"
    except (TypeError, ValueError):
        return "unknown"


def _approved_at_is_valid(raw: Any) -> bool:
    """`approved_at` 必須是解析得出來的 ISO 時間（H-06：純空白也要擋）。"""
    if not isinstance(raw, str):
        return False
    text = raw.strip()
    if not text:
        return False
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _resolve_path(db_path: str | Path | None) -> Path:
    return Path(db_path) if db_path is not None else db.get_db_path()


def _fetch_report_row(run_id: str, db_path: str | Path | None = None) -> Optional[dict]:
    with db.connect(_resolve_path(db_path)) as conn:
        db.init_report_ledger_schema(conn)
        row = conn.execute(
            "SELECT run_id, status, human_decision, approved_at, validation_status, "
            "publication_blocked, approved_content_sha256, approved_version "
            "FROM reports WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        return dict(row) if row else None


def evaluate_publication(
    run_id: str, *, db_path: str | Path | None = None
) -> dict[str, Any]:
    """回報這一報現在能不能發布，以及不能的話卡在哪一條。

    **不 raise**——給 UI／API 拿來顯示狀態用。要擋流程請用 `assert_publishable`。
    """
    if not run_id:
        return {
            "runId": run_id,
            "publishable": False,
            "reasonCode": "NOT_IN_LEDGER",
            "message": _DENIAL_MESSAGES["NOT_IN_LEDGER"],
            "contentSha256": None,
            "approvedVersion": None,
            "report": None,
        }

    row = _fetch_report_row(run_id, db_path)
    if not row:
        return {
            "runId": run_id,
            "publishable": False,
            "reasonCode": "NOT_IN_LEDGER",
            "message": _DENIAL_MESSAGES["NOT_IN_LEDGER"],
            "contentSha256": None,
            "approvedVersion": None,
            "report": None,
        }

    # 判斷順序＝「先問資料對不對，再問人有沒有簽，最後問簽的是不是這一份」。
    # 反過來的話，一份數值錯誤但被誤核可的報告會回報「已核可」，掩蓋真正的問題。
    block_state = _block_flag_state(row.get("publication_blocked"))
    sha = row.get("approved_content_sha256")
    sha = sha.strip() if isinstance(sha, str) else None

    reason_code: Optional[str] = None
    if row.get("validation_status") != "passed":
        reason_code = "VALIDATION_NOT_PASSED"
    elif block_state == "blocked":
        reason_code = "PUBLICATION_BLOCKED"
    elif block_state == "unknown":
        reason_code = "BLOCK_FLAG_UNKNOWN"
    elif row.get("human_decision") != "approved":
        reason_code = "NOT_APPROVED"
    elif not _approved_at_is_valid(row.get("approved_at")):
        # 空值一律先講「尚未核可」（那才是承辦人看得懂的狀態）；有值但格式不合法
        # 才是資料問題，訊息要分開，否則會叫人去按一個他其實已經按過的按鈕。
        reason_code = ("NOT_APPROVED" if not str(row.get("approved_at") or "").strip()
                       else "INVALID_APPROVED_AT")
    elif not sha:
        reason_code = "NO_APPROVED_ARTIFACT"

    # H-01 第 6 條：sha 欄位有值還不夠，核可產物本身要真的存在且沒被改過。
    artifact_version = row.get("approved_version")
    if reason_code is None:
        try:
            artifact = approved_artifacts.get_artifact(
                run_id, version=artifact_version, db_path=db_path,
            )
        except approved_artifacts.ArtifactError:
            artifact = None
            reason_code = "ARTIFACT_CORRUPT"
        if reason_code is None:
            if artifact is None:
                reason_code = "ARTIFACT_MISSING"
            elif artifact["contentSha256"] != sha:
                # 帳本欄位與產物表對不上＝有人動過其中一邊。
                reason_code = "ARTIFACT_CORRUPT"

    publishable = reason_code is None
    return {
        "runId": run_id,
        "publishable": publishable,
        "reasonCode": reason_code,
        "message": _DENIAL_MESSAGES.get(reason_code) if reason_code else None,
        "contentSha256": sha if publishable else None,
        "approvedVersion": (
            int(artifact_version) if publishable and artifact_version is not None else None
        ),
        "report": {
            "status": row.get("status"),
            "humanDecision": row.get("human_decision"),
            "approvedAt": row.get("approved_at"),
            "validationStatus": row.get("validation_status"),
            "publicationBlocked": block_state != "clear",
            "publicationBlockedState": block_state,
            "approvedContentSha256": sha,
            "approvedVersion": artifact_version,
        },
    }


def assert_publishable(run_id: str, *, db_path: str | Path | None = None) -> dict[str, Any]:
    """未達發布條件就 raise `PublicationDenied`。回傳通過時的評估結果。"""
    verdict = evaluate_publication(run_id, db_path=db_path)
    if not verdict["publishable"]:
        raise PublicationDenied(verdict["reasonCode"], verdict["message"])
    return verdict


def is_publishable(run_id: str, *, db_path: str | Path | None = None) -> bool:
    return bool(evaluate_publication(run_id, db_path=db_path)["publishable"])
