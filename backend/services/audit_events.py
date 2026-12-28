"""稽核事件語彙（階段 6）——把五類必記事件接上 append-only 防竄改帳本。

## 問題

`backend/services/audit_ledger.py` 的 hash chain 帳本從 DEVLOG-005 就存在，機制完整
（append-only、prev_hash 串鏈、驗章 CLI/API 齊全），但**全專案只有一個生產呼叫端**
（`workflow_runtime._record_resume_to_ledger`），而且只記 `type="resume"` 一種事件。

階段 6 要求帳本必須涵蓋五類：

| 類別 | 常數 | 誰在什麼時候寫 |
|---|---|---|
| 資料來源切換 | `SOURCE_SWITCH` | `run_pipeline`：A1/A2 採集後，`state["source_degradations"]` 有內容時 |
| 規則攔截 | `RULE_BLOCK` | `run_pipeline`：A3／Format Gate／數值來源檢核／跨報數值檢核 各自攔下時 |
| AI 提示 | `AI_HINT` | `run_pipeline`：Agent B 評分後（含「AI 未評分」的降級狀態） |
| 人工修改 | `HUMAN_MODIFICATION` | `workflow_runtime`：resume 帶 modified_report 時 |
| 最終核可 | `FINAL_APPROVAL` | `workflow_runtime`：decision=approved 時 |

外加一類階段 6 新增的 `PUBLICATION`（正式文件輸出），因為「發布」是本階段第一次
存在的獨立動作，不記等於稽核鏈在最後一哩斷掉。

## 失敗處理：刻意分成兩種，不一視同仁

- **決定性事件**（`FINAL_APPROVAL` / `PUBLICATION` / `HUMAN_MODIFICATION`）→ `strict=True`，
  帳本寫不進去就 **raise**。理由：這幾筆就是「誰簽的字」，簽了卻沒留痕＝稽核鏈斷了，
  這種情況下讓動作成功比讓它失敗更危險。
- **觀測性事件**（`SOURCE_SWITCH` / `RULE_BLOCK` / `AI_HINT`）→ `strict=False`，
  寫不進去**不阻擋產報**，但一律 `logger.error` 並回傳 `None`，呼叫端可據此標記。
  刻意不用 `logger.warning`：靜默降級正是本專案一再踩到的坑。

## 隱私

事件內容一律是**指標與代號**（數量、規則編號、SHA、狀態），不放報告全文、不放
災民個資。人工修改只記 SHA 與長度差，diff 明碼仍走既有的 `report_store.append_action`
（那邊已套 `redact_text(L2_INTERNAL)`）。
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Optional, Sequence

from backend.services.audit_ledger import record_event

logger = logging.getLogger(__name__)

# 事件類別常數（`event_class` 欄位）——查詢與驗收都以這組字串為準。
SOURCE_SWITCH = "source_switch"
RULE_BLOCK = "rule_block"
AI_HINT = "ai_hint"
HUMAN_MODIFICATION = "human_modification"
FINAL_APPROVAL = "final_approval"
PUBLICATION = "publication"

#: 階段 6 要求帳本必須涵蓋的類別（驗收測試直接引用這個集合，避免測試自己另抄一份）。
REQUIRED_EVENT_CLASSES = frozenset(
    {SOURCE_SWITCH, RULE_BLOCK, AI_HINT, HUMAN_MODIFICATION, FINAL_APPROVAL}
)


def _emit(
    event: dict[str, Any], *, strict: bool, idempotency_key: Optional[str] = None
) -> Optional[dict]:
    """寫一筆事件。strict=True 失敗即 raise；strict=False 失敗記 error 回 None。

    `idempotency_key`（需求 2）：同一個業務操作重試不會在帳本上寫成兩筆；
    key 已存在時 `record_event` 回既有列，呼叫端可以比對內容指紋確認是同一件事。
    """
    try:
        return record_event(event, idempotency_key=idempotency_key)
    except Exception as exc:  # noqa: BLE001
        if strict:
            raise
        logger.error(
            "[AuditLedger] %s 事件寫入失敗（不阻擋流程，但稽核鏈此筆缺漏）：%s",
            event.get("event_class"),
            exc,
        )
        return None


def _base(event_class: str, run_id: Optional[str], **fields: Any) -> dict[str, Any]:
    event: dict[str, Any] = {"event_class": event_class, "runId": run_id}
    event.update({key: value for key, value in fields.items() if value is not None})
    return event


# ── 觀測性事件（strict=False）────────────────────────────────────

def record_source_switch(
    run_id: str,
    degradations: Sequence[dict],
    *,
    stage: str = "collection",
) -> Optional[dict]:
    """資料來源切換／降級。`degradations` 即 `state["source_degradations"]`。

    只留每筆的「哪個項目、切到哪、為什麼、資料多舊」——足以回答「這份報告的某個
    數字當時是從哪來的」，不複製整包氣象或看板資料。
    """
    if not degradations:
        return None
    items = [
        {
            "item": item.get("item"),
            "status": item.get("status"),
            "sourceSystem": item.get("source_system"),
            "reason": item.get("reason") or item.get("fallback_reason"),
            "observationTime": item.get("observation_time"),
        }
        for item in degradations
        if isinstance(item, dict)
    ]
    return _emit(
        _base(SOURCE_SWITCH, run_id, stage=stage, switchCount=len(items), switches=items),
        strict=False,
    )


def record_rule_check(
    run_id: str,
    stage: str,
    errors: Iterable[dict],
    *,
    blocked: bool,
) -> Optional[dict]:
    """固定規則的執行結果：A3／Format Gate／數值來源檢核／跨報數值檢核。

    **每次執行都寫一筆，包含「跑了但沒攔到」**。刻意不做「沒攔到就不記」的最佳化：

    - 沒有這筆的話，帳本無法分辨「規則跑了，判定通過」與「規則根本沒跑」。對政府
      系統的稽核而言這是兩件完全不同的事，而後者正是本專案一再擔心的失敗模式
      （`logic_checks` 的 LC001/002/005 缺基準資料時要落 skip 理由，也是同一個道理：
      **不假裝有檢查**）。
    - `blocked` 明確帶出「這次有沒有真的擋住」；P3 警告會進 `errors` 但不擋人，
      靠這個布林值分辨，不必從有無 error 反推。
    """
    normalized = [
        {
            "code": error.get("code") or error.get("rule_id") or error.get("id"),
            "severity": error.get("severity"),
            "description": (error.get("description") or error.get("message") or "")[:300],
        }
        for error in (errors or [])
        if isinstance(error, dict)
    ]
    return _emit(
        _base(
            RULE_BLOCK,
            run_id,
            stage=stage,
            blocked=bool(blocked),
            violationCount=len(normalized),
            violations=normalized,
        ),
        strict=False,
    )


#: 舊名別名。階段 6 開發途中一度叫 `record_rule_block`，語意在「只記攔截」改成
#: 「每次執行都記」之後不再貼切，但保留別名避免外部呼叫端斷掉。
record_rule_block = record_rule_check


def record_ai_hint(run_id: str, scorecard: Optional[dict]) -> Optional[dict]:
    """AI 品質提示（Agent B）。

    刻意連「AI 沒評成」也記（`aiQualityStatus=AI_QUALITY_UNAVAILABLE`、分數 None）：
    DEVLOG-060 的教訓是「AI 停擺」不可以在下游被讀成「品質不合格」，帳本要能分辨
    這兩者，就必須把未評分本身也當成一筆事件記下來。
    """
    scorecard = scorecard or {}
    return _emit(
        _base(
            AI_HINT,
            run_id,
            aiQualityStatus=scorecard.get("ai_quality_status"),
            verdict=scorecard.get("verdict"),
            overallScore=scorecard.get("overall_weighted_score"),
            ruleViolationCount=len(scorecard.get("rule_violations") or []),
        ),
        strict=False,
    )


# ── 決定性事件（strict=True）────────────────────────────────────

def record_human_modification(
    run_id: str,
    *,
    actor: Optional[str],
    actor_role: Optional[str],
    thread_id: Optional[str] = None,
    modified_sha: Optional[str] = None,
    original_len: Optional[int] = None,
    modified_len: Optional[int] = None,
    reason: Optional[str] = None,
) -> dict:
    """人工修改報告內容。帳本寫不進去即 raise（簽了字卻沒留痕比失敗更危險）。"""
    entry = _emit(
        _base(
            HUMAN_MODIFICATION,
            run_id,
            threadId=thread_id,
            actor=actor,
            actorRole=actor_role,
            modifiedReportSha=modified_sha,
            originalLen=original_len,
            modifiedLen=modified_len,
            reason=(reason or None),
        ),
        strict=True,
    )
    assert entry is not None  # strict=True 時只會回 entry 或 raise
    return entry


def record_final_approval(
    run_id: str,
    *,
    actor: Optional[str],
    actor_role: Optional[str],
    decision: str,
    thread_id: Optional[str] = None,
    reason: Optional[str] = None,
    before_status: Optional[str] = None,
    after_status: Optional[str] = None,
    operation_id: Optional[str] = None,
    disposition: Optional[str] = None,
    operation_digest: Optional[str] = None,
    idempotency_key: Optional[str] = None,
) -> dict:
    """最終核可／退回／要求修正。含階段 6 要求的「修改前後狀態」與「理由」。

    需求 2 新增三欄，刻意**不另造第七類事件**（中文按鈕換了名字不代表稽核上
    多了一種事件）：

    - `operationId`：與報告帳本四表共用的操作 ID，兩本帳本因此對得起來。
    - `disposition`：業務處置（如 `pending_correction`＝待訂正重產）。
      `afterStatus` 記的是 runtime 狀態（通常 `completed`），它回答不了
      「這個案子還在等訂正」。
    - `operationDigest`：決策內容指紋，供補寫時判斷「撞到同一個 key」是不是
      真的同一個決策。
    """
    entry = _emit(
        _base(
            FINAL_APPROVAL,
            run_id,
            threadId=thread_id,
            actor=actor,
            actorRole=actor_role,
            decision=decision,
            reason=(reason or None),
            beforeStatus=before_status,
            afterStatus=after_status,
            operationId=operation_id,
            disposition=disposition,
            operationDigest=operation_digest,
        ),
        strict=True,
        idempotency_key=idempotency_key,
    )
    assert entry is not None
    return entry


def record_publication(
    run_id: str,
    *,
    actor: Optional[str],
    actor_role: Optional[str],
    artifact: str,
    artifact_path: Optional[str] = None,
    content_sha256: Optional[str] = None,
    approved_version: Optional[int] = None,
    artifact_sha256: Optional[str] = None,
) -> dict:
    """正式發布版本輸出（DOCX 等）。稽核鏈的最後一哩。

    code review H-01 後補三個欄位。原本只記 actor 與 artifact 種類，事後看到一份
    DOCX 完全無法證明它就是當時發出去的那份：

    - `content_sha256`／`approved_version`：**核可內容**的指紋與版本。發布閘放行時
      回報的就是它們，記進來才能把「核可了什麼」與「發布了什麼」串成同一條鏈。
    - `artifact_sha256`：實際輸出檔案的指紋（呼叫端算好傳入）。有它才能回答
      「硬碟上這個檔跟當時發的是不是同一份」。
    """
    entry = _emit(
        _base(
            PUBLICATION,
            run_id,
            actor=actor,
            actorRole=actor_role,
            artifact=artifact,
            artifactPath=artifact_path,
            contentSha256=content_sha256,
            approvedVersion=approved_version,
            artifactSha256=artifact_sha256,
        ),
        strict=True,
    )
    assert entry is not None
    return entry


def summarize_coverage(ledger: Sequence[dict], run_id: Optional[str] = None) -> dict:
    """帳本涵蓋度：五類必記事件各有幾筆、缺哪幾類。供驗收測試與稽核頁使用。"""
    counts: dict[str, int] = {name: 0 for name in sorted(REQUIRED_EVENT_CLASSES)}
    counts[PUBLICATION] = 0
    for entry in ledger or []:
        event = entry.get("event") if isinstance(entry, dict) else None
        if not isinstance(event, dict):
            continue
        if run_id and event.get("runId") != run_id:
            continue
        event_class = event.get("event_class")
        if event_class in counts:
            counts[event_class] += 1
    missing = sorted(name for name in REQUIRED_EVENT_CLASSES if counts[name] == 0)
    return {"counts": counts, "missing": missing, "complete": not missing}
