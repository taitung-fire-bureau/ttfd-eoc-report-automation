"""
Decision Service — A6 人工決策套用的純函式邏輯。

audit polish（2026-05-22）：原 `apply_human_decision` / `_normalize_decision` /
`_maybe_create_ticket` / `build_human_review_payload` 位於
`backend/agents/a6_human_coordinator.py`，造成 services 層的 `workflow_runtime`
反向 import agents 層（module_dependency.md §2 標記的最後一條 services → agents）。
本模組把這些純函式（無 LangGraph node、無 interrupt）抽到 services 層，
消除該反向依賴。

- `a6_human_coordinator.py` 仍 re-export 這些符號以維持 back-compat
  （既有 import 路徑與測試不受影響）；LangGraph node 本體（A6HumanCoordinator +
  interrupt）續留 agents 層。
- 遵循 `privacy_orchestrator` 慣例：`state` 以 plain `dict` 型別處理，
  不 import `backend.graph.state.EOCState`，避免 services → graph 循環依賴。

職責：
- 把 reviewer 的 approved / rejected / modified / 未知 決策轉為 state patch
- approved / modified 經 `privacy_orchestrator` 產出 final 雙版本
- reject / modify 在有 reviewer_id 時 opt-in 自動建 ticket（B6）
"""
from __future__ import annotations

import logging
from typing import Any

from backend.services.privacy_orchestrator import apply_privacy_to_decision

logger = logging.getLogger(__name__)

HUMAN_REVIEW_MESSAGE = "請人工決定草稿是否通過、退回，或手動修改後送出。"


def _normalize_decision(decision: Any) -> tuple[str, str | None]:
    if isinstance(decision, str):
        return decision.strip().lower(), None

    if isinstance(decision, dict):
        normalized = str(decision.get("decision", "")).strip().lower()
        modified_report = decision.get("modified_report")
        if modified_report is not None:
            modified_report = str(modified_report)
        return normalized, modified_report

    return "", None


def build_human_review_payload(state: dict) -> dict:
    # 衝突旗標（E008）：雙軌落差清單帶給複核端；高敏感主題（撤離/收容/傷亡/受災戶）
    # 任一筆 requires_human_review=True 即豎 high_sensitivity_pending，供 UI 醒目標示。
    conflicts = state.get("source_conflicts") or []
    return {
        "type": "human_review",
        "run_id": state.get("run_id"),
        "draft_report": state.get("draft_report"),
        "scorecard": state.get("scorecard"),
        "retry_count": state.get("retry_count", 0),
        "message": HUMAN_REVIEW_MESSAGE,
        "source_conflicts": conflicts,
        "high_sensitivity_pending": any(
            isinstance(c, dict) and c.get("requires_human_review") for c in conflicts
        ),
    }


def _maybe_create_ticket(
    decision: str,
    state: dict,
    reviewer_id: str | None,
    modified_report: str | None,
    *,
    reason: str | None = None,
    operation_id: str | None = None,
) -> None:
    """B6: opt-in ticket auto-creation for A6 reject/changes_requested/modify.

    僅當 reviewer_id 有提供時觸發 — 純 unit test（無 reviewer 上下文）不寫 ticket，
    dashboard / runtime 層在已知 reviewer 身份時呼叫 apply_human_decision(
    state, decision, reviewer_id=...) 啟用。

    需求 2（2026-09-16）：`changes_requested` 改開**待訂正重產**的單，並把承辦人
    填的理由與操作 ID 一起帶進去。此前它借用 `rejected` 的建單函式，工單標題是
    「A6 拒絕草稿」、理由固定「（未填）」——實際要做的事（回源頭訂正、重新產一報）
    完全沒寫在單上。
    """
    if not reviewer_id:
        return
    try:
        from backend.services.ticket_store import (
            create_ticket_from_a6_changes_requested,
            create_ticket_from_a6_modify,
            create_ticket_from_a6_reject,
        )
        run_id = state.get("run_id") or ""
        if decision == "rejected":
            create_ticket_from_a6_reject(run_id=run_id, reviewer_id=reviewer_id)
        elif decision == "changes_requested":
            create_ticket_from_a6_changes_requested(
                run_id=run_id,
                reviewer_id=reviewer_id,
                reason=reason or "",
                operation_id=operation_id or "",
            )
        elif decision == "modified":
            create_ticket_from_a6_modify(
                run_id=run_id,
                reviewer_id=reviewer_id,
                diff_summary=(modified_report or "")[:200],
            )
    except Exception as e:
        # ticket 系統失效不應阻擋 A6 決定本身
        logger.warning("[A6] ticket 自動建單失敗（吞掉）：%s", e)


def apply_human_decision(
    state: dict,
    decision: Any,
    reviewer_id: str | None = None,
) -> dict:
    normalized_decision, modified_report = _normalize_decision(decision)
    # reviewer_id 可由 decision dict 夾帶（runtime resume 經 Command(resume=...) 注入時，
    # A6 node 只拿得到 decision payload；此 fallback 讓 reject/modify 仍能 opt-in 自動建單）。
    if reviewer_id is None and isinstance(decision, dict):
        reviewer_id = decision.get("reviewer_id")
    # 需求 2：退回理由與操作 ID 走同一條夾帶路徑。理由本來只存在 session JSON 與
    # 稽核帳本裡，工單拿不到，所以那張單的理由永遠是「（未填）」。
    review_reason = decision.get("reason") if isinstance(decision, dict) else None
    review_operation_id = decision.get("operation_id") if isinstance(decision, dict) else None

    if normalized_decision == "approved":
        patch = {
            "human_review_required": False,
            "human_decision": "approved",
        }
        return apply_privacy_to_decision(patch, state)

    if normalized_decision == "rejected":
        _maybe_create_ticket("rejected", state, reviewer_id, None)
        return {
            "human_review_required": False,
            "human_decision": "rejected",
        }

    if normalized_decision == "changes_requested":
        # 階段 6：「要求修正」是要求裡明列、但系統一直沒有的第四個動作。
        #
        # 為什麼不能沿用既有的兩個：
        # - `rejected`＝這一報整份不採用、本次產報結束。
        # - `modified`＝承辦人自己動手改內容——階段 5 已全面禁止（改了會使報告座標
        #   與來源快照失效），Node 與 Python 兩層都擋。
        # 所以「這報有問題，請回源頭訂正後重產」在階段 6 之前**沒有對應的決策值**，
        # 承辦人只能勉強按「退回」，讓「不採用」與「請重做」兩種語意混在同一格。
        #
        # 語意上與 rejected 同樣終止本次 run（不會讓 AI 自己重寫），差別在帳本與
        # ticket 記的是「待訂正重產」，下一報的 N-1 基準也不會誤取這一版。
        _maybe_create_ticket(
            "changes_requested", state, reviewer_id, None,
            reason=review_reason, operation_id=review_operation_id,
        )
        return {
            "human_review_required": False,
            "human_decision": "changes_requested",
        }

    if normalized_decision == "modified":
        # DEVLOG-061 階段 5 驗收（2026-08-30）：`dashboard/pages/api/hitl/review.js`
        # 已擋 modified 決策，但那道守門只在走 Node API 時生效——直接呼叫
        # `backend/scripts/workflow_resume.py`（或其他直接呼叫本函式的路徑）會繞過去，
        # 覆寫 draft_report.body 卻不重跑數值檢核、不要求六欄人工補值紀錄、不發 E016。
        # 這裡在 Python 層再擋一次，兩層守門獨立生效，不依賴 Node 那道有沒有被繞過。
        if state.get("numeric_validation") or state.get("value_provenance_summary"):
            raise ValueError(
                "人工修改會使報告座標與來源快照失效。"
                "請回來源資料訂正並重新產報、重新檢核。"
            )
        updates = {
            "human_review_required": False,
            "human_decision": "modified",
            "human_modified_report": modified_report,
        }
        if modified_report and state.get("draft_report"):
            updates["draft_report"] = {
                **state["draft_report"],
                "body": modified_report,
            }
        _maybe_create_ticket("modified", state, reviewer_id, modified_report)
        return apply_privacy_to_decision(updates, state)

    logger.warning("[A6] Unknown human decision %r, keeping review pending", decision)
    return {
        "human_review_required": True,
        "human_decision": "pending",
    }
