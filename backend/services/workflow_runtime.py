"""
Workflow runtime service.

This module supports two execution modes:
- bridge mode: metadata-only compatibility flow
- persistent mode: minimal LangGraph checkpointed flow for HITL review nodes

audit §3.2（2026-05-16）：原 602 行；persistence 抽到 runtime_persistence.py，
hard gate sub-graph 抽到 backend/graph/runtime_hard_gate.py（解決 §3.5 反向依賴 —
a6 agent 改由 graph 層 import 而非 service 層）。
audit polish（2026-05-22）：apply_human_decision 改由 backend.services.decision_service
import，消除最後一條 services → agents 反向依賴。
"""

from __future__ import annotations

import difflib
import logging
import os
from pathlib import Path
from typing import Any

from langgraph.types import Command

from backend.utils.public_errors import public_reason
from backend.graph.checkpointer import create_checkpointer
from backend.graph.runtime_hard_gate import (
    _route_after_hard_gate,
)
from backend.graph.runtime_hard_gate import (
    compile_runtime_graph as _compile_runtime_graph,
)
from backend.graph.workflow import compile_graph, make_initial_state, route_after_a6
from backend.services.decision_service import apply_human_decision
from backend.services.runtime_persistence import (
    get_runtime_index as _get_runtime_index,
)
from backend.services.runtime_persistence import (
    iso_now as _iso_now,
)
from backend.services.runtime_persistence import (
    make_thread_id as _make_thread_id,
)
from backend.services.runtime_persistence import (
    read_runtime_runs as _read_runtime_runs,
)
from backend.services.runtime_persistence import (
    write_runtime_runs as _write_runtime_runs,
)

ROOT = Path(__file__).resolve().parents[2]
RUNTIME_CHECKPOINT_NAMESPACE = "a6-runtime"

logger = logging.getLogger(__name__)


def _record_resume_to_ledger(
    runtime_record: dict,
    decision: str,
    reviewer_id: str | None,
    modified_report: str | None,
    *,
    reviewer_role: str | None = None,
    reason: str | None = None,
    before_status: str | None = None,
    operation_id: str | None = None,
) -> None:
    """DEVLOG-005: 把這次 resume/決策追加進 append-only 防竄改稽核帳本。

    階段 6 擴充（要求 4／8）：
    - 補 `actorRole`（角色）、`reason`（核可或退回理由）、`beforeStatus`/`afterStatus`
      （修改前後狀態）——原本這三項完全沒有，稽核紀錄回答不了「誰以什麼身分、
      基於什麼理由、把它從什麼狀態改成什麼狀態」。
    - 決策事件改走 `audit_events.record_final_approval`（`event_class=final_approval`），
      人工修改另記一筆 `human_modification`。這兩類是**決定性事件**：帳本寫不進去
      就 raise，不再吞掉。理由見 `audit_events` 模組說明——「簽了字卻沒留痕」比
      「動作失敗」危險得多，這正是稽核鏈存在的意義。

    保留原本的 `type="resume"` 事件（best-effort、失敗吞掉），既有查詢
    不受影響。
    """
    from backend.services import audit_events
    from backend.utils.hash_utils import compute_sha256

    last_result = runtime_record.get("lastResumeResult") or {}
    after_status = runtime_record.get("status")
    run_id = runtime_record.get("runId")
    thread_id = runtime_record.get("threadId")

    # ① 既有 resume 事件（back-compat，失敗不阻擋）
    try:
        from backend.services.audit_ledger import record_event

        record_event(
            {
                "type": "resume",
                "threadId": thread_id,
                "runId": run_id,
                "decision": decision,
                "reviewerId": reviewer_id,
                "reviewerRole": reviewer_role,
                "resumeCount": runtime_record.get("resumeCount"),
                "status": after_status,
                "nextNode": last_result.get("nextNode"),
                "modifiedReportSha": compute_sha256(modified_report) if modified_report else None,
            }
        )
    except Exception as exc:  # noqa: BLE001 — 舊事件失效不可阻擋 A6 決策
        logger.warning("[AuditLedger] resume 事件寫入失敗（吞掉）：%s", exc)

    # ② 人工修改（決定性，strict）
    if modified_report:
        original_body = ((runtime_record.get("stateSnapshot") or {}).get("draft_report") or {}).get("body")
        audit_events.record_human_modification(
            run_id,
            actor=reviewer_id,
            actor_role=reviewer_role,
            thread_id=thread_id,
            modified_sha=compute_sha256(modified_report),
            original_len=len(original_body) if isinstance(original_body, str) else None,
            modified_len=len(modified_report),
            reason=reason,
        )

    # ③ 最終核可／退回／要求修正（決定性，strict）
    #
    # 需求 2：非核准決策有 `review_operations` 那一列在管（outbox），事件由
    # `review_persistence.append_audit_event` 寫——它會帶上 operation_id／
    # disposition／內容指紋，並在成功後把該操作標成 `complete`。兩本帳本因此
    # 對得起來，中斷也補得回來。核准仍走原本這條（那條鏈由 approve_report 收尾）。
    if operation_id:
        from backend.services import review_persistence

        review_persistence.append_audit_event(operation_id)
        return
    audit_events.record_final_approval(
        run_id,
        actor=reviewer_id,
        actor_role=reviewer_role,
        decision=decision,
        thread_id=thread_id,
        reason=reason,
        before_status=before_status,
        after_status=after_status,
    )


def _record_review_start_metrics(run_id: str, trigger_type: str, metadata: dict | None) -> None:
    """階段 8：人工審核開始。**不看 `EOC_RUN_LEDGER`**（見 run_metrics 模組說明）。

    用 `ensure_run` 而非 `start_run`：這一報多半已經由路徑乙（`run_pipeline`）產過草稿
    並建立過量測列，審核端再呼叫 `start_run` 會把「開始審核」誤記成「第二次產報嘗試」。
    """
    from backend.services import run_metrics

    metadata = metadata or {}
    run_metrics.ensure_run(
        run_id,
        run_kind=run_metrics.classify_run_kind(
            run_kind=metadata.get("runKind"), source=metadata.get("source"),
        ),
        trigger_type=trigger_type,
        event=metadata.get("event"),
        report_seq=metadata.get("reportSeq") or metadata.get("report_seq"),
    )
    run_metrics.record_review_started(run_id)


#: 讓報告回到源頭重做的決策。**與「核可」分開計數**——既有的 `resumeCount` 把所有
#: resume 混在一起數，回答不了「這一報被退回幾次」。
_REJECTION_DECISIONS = frozenset({"rejected", "changes_requested"})


def _record_review_end_metrics(
    run_id: str,
    decision: str,
    *,
    original_body: str | None,
    modified_report: str | None,
) -> None:
    """階段 8：人工審核結束——決策、退回次數、修改欄位數。"""
    from backend.services import run_metrics

    if modified_report is None:
        # 階段 8 code review H-03：一般核可沒有修改稿，過去留 NULL——但「這次沒有人
        # 改任何欄位」是一個**確定的事實 0**，不是「量不到」。留 NULL 會讓
        # `modified_fields` 的樣本數永遠是 0，統計上看起來像從來沒量過這件事。
        modified_count, modified_method = 0, "no_modified_report"
    else:
        modified_count, modified_method = run_metrics.count_modified_fields(
            original_body, modified_report
        )
    run_metrics.record_review_ended(
        run_id,
        decision=decision,
        rejected=decision in _REJECTION_DECISIONS,
        modified_field_count=modified_count,
        modified_field_method=modified_method,
    )


def _run_ledger_enabled() -> bool:
    """EOC_RUN_LEDGER=on 時才寫報告帳本（reports/run_steps/action_log）。預設 off → 主線零變更。"""
    return (os.getenv("EOC_RUN_LEDGER") or "off").strip().lower() in {"on", "1", "true", "yes"}


def _safe_start_report(run_id: str, trigger_type: str, metadata: dict | None, now: str) -> None:
    """run 開始時寫 reports（status=running）+ 一筆 workflow_start log。帳本失效不阻擋主流程。

    W4：`status` 走**不倒退**寫入。路徑乙（`run_pipeline.py`）產完報後，承辦人按下審核
    會以**同一個 run_id** 啟動 runtime，而數值檢核早已把這一報寫成 `awaiting_review`。
    若照原本的 `COALESCE(excluded.status, ...)` 照單全收，狀態就會倒退回 `running`——
    帳本上看起來這一報還在跑，實際上草稿已經產好在等人審。
    """
    try:
        from backend.services import report_store

        metadata = metadata or {}
        report_store.upsert_report(
            run_id,
            event=metadata.get("event"),
            report_seq=metadata.get("reportSeq") or metadata.get("report_seq"),
            status="running",
            status_no_regress=True,
            payload_merge=True,
            created_at=now,
            payload={"triggerType": trigger_type, "title": metadata.get("title")},
        )
        report_store.append_action(
            "workflow_start", run_id=run_id, payload={"triggerType": trigger_type}
        )
    except Exception as exc:  # noqa: BLE001 — 帳本失效不可阻擋工作流
        logger.warning("[ReportLedger] start 寫入失敗（吞掉）：%s", exc)


def _safe_record_initial_alarms(run_id: str, step_name: str, initial_state: dict) -> None:
    """start 時把初始狀態裡已知的警示落 run_alarms（修 H1：hard_gate alarm 漏記）。

    hard_gate 子圖在 `interrupt()` 前不會以節點 update emit active_errors，若只靠
    `run_graph_with_step_ledger` 逐節點串流，hard_gate 觸發路徑的 alarm 會整段漏掉，
    使「哪報 / 哪 agent / 觸發什麼 alarm」查不到 hard_gate。改在 start 直接從已知的
    initial_state 補記。帳本失效不阻擋工作流。
    """
    try:
        from backend.services import report_store

        report_store.record_state_alarms(run_id, step_name, initial_state)
    except Exception as exc:  # noqa: BLE001 — 帳本失效不可阻擋工作流
        logger.warning("[ReportLedger] 初始警示寫入失敗（吞掉）：%s", exc)


_MODIFICATION_DIFF_MAX = 4000


def _build_modification_summary(
    original_body: str | None, modified_report: str | None
) -> dict:
    """承辦人 modify 的修改摘要：去敏截斷 diff + SHA + 長度。

    不存全文（兼顧隱私與檔案大小）；diff 讓「改了什麼」可讀，SHA 供完整內容比對，
    長度供快速判斷修改幅度。截斷超過上限時以 `diff_truncated` 標示。

    隱私（M1）：unified_diff 的變更行是**原樣明碼**，可能夾帶 L3 敏感 PII（身分證 /
    電話 / 傷亡個資 / 姓名）。寫進帳本前先以 `redact_text(..., L2_INTERNAL)` 遮蔽
    高於內部等級的 span，再截斷——讓「改了什麼」仍可讀，但敏感內容不落地。
    """
    from backend.services.privacy import PrivacyLevel, redact_text
    from backend.utils.hash_utils import compute_sha256

    original_body = original_body or ""
    modified_report = modified_report or ""
    diff_text = "\n".join(
        difflib.unified_diff(
            original_body.splitlines(),
            modified_report.splitlines(),
            fromfile="original",
            tofile="modified",
            lineterm="",
        )
    )
    diff_text = redact_text(diff_text, PrivacyLevel.L2_INTERNAL)
    return {
        "changed": True,
        "diff_summary": diff_text[:_MODIFICATION_DIFF_MAX],
        "diff_truncated": len(diff_text) > _MODIFICATION_DIFF_MAX,
        "original_len": len(original_body),
        "modified_len": len(modified_report),
        "modified_sha": compute_sha256(modified_report),
    }


def _safe_finalize_report(
    runtime_record: dict,
    resume_result: dict,
    decision: str,
    *,
    reviewer_id: str | None = None,
    modified_report: str | None = None,
    original_body: str | None = None,
) -> None:
    """resume 後更新 reports（終態/分數）+ 記一筆 resume 步驟與 log。帳本失效不阻擋主流程。

    承辦人 modify 時，action_log 記錄「誰改了什麼」：`username=reviewer_id`，payload 帶
    `modification` 區塊（截斷 diff + SHA + 長度，不存全文）。

    ## W0（2026-09-15）：這裡不再代寫 `human_decision='approved'`

    原本這個 upsert 直接把決策寫進去，包括 `approved`。問題是它跑在核可鏈的第二步
    （runtime resume 之後），而 `approved_at` 與核可產物要等最後一步的
    `approve_report()` 才寫。中間失敗就留下 `approved` + `approved_at=NULL`——
    發布閘拒絕它，N-1 基準查詢（修復前）卻接受它，下一報安靜地拿它當基準。

    改成：核准完全交給 `approve_report()`；其餘決策走
    `report_store.record_runtime_decision()`，該函式收到 `approved` 會 raise。
    """
    try:
        from backend.services import report_store

        run_id = runtime_record.get("runId")
        status = runtime_record.get("status")
        scorecard = (runtime_record.get("stateSnapshot") or {}).get("scorecard") or {}
        workflow_update = resume_result.get("workflowUpdate") or {}
        report_store.upsert_report(
            run_id,
            status="completed" if status == "completed" else None,
            overall_score=scorecard.get("overall_weighted_score"),
            verdict=scorecard.get("verdict"),
            completed_at=runtime_record.get("completedAt"),
        )
        effective_decision = workflow_update.get("human_decision") or decision
        if (effective_decision or "").strip().lower() != "approved":
            report_store.record_runtime_decision(
                run_id,
                effective_decision,
                completed_at=runtime_record.get("completedAt"),
            )
        report_store.record_step(run_id, f"resume:{resume_result.get('nextNode')}", status="ok")
        action_payload: dict = {
            "decision": decision,
            "nextNode": resume_result.get("nextNode"),
        }
        if decision == "modified" and modified_report:
            action_payload["modification"] = _build_modification_summary(
                original_body, modified_report
            )
        report_store.append_action(
            "workflow_resume",
            username=reviewer_id,
            run_id=run_id,
            payload=action_payload,
        )
    except Exception as exc:  # noqa: BLE001 — 帳本失效不可阻擋工作流
        logger.warning("[ReportLedger] finalize 寫入失敗（吞掉）：%s", exc)


def _coerce_draft_report(session: dict) -> dict | None:
    draft_report = session.get("draftReport")
    if isinstance(draft_report, dict):
        return draft_report
    if isinstance(draft_report, str):
        return {
            "title": session.get("metadata", {}).get("title") or "災害應變中心處置報告",
            "body": draft_report,
            "sources": session.get("metadata", {}).get("sources", []),
            "generated_at": session.get("metadata", {}).get("generatedAt") or _iso_now(),
        }
    return None


def _normalize_hard_gate_errors(session: dict) -> list[dict]:
    metadata = session.get("metadata") or {}
    active_errors = metadata.get("activeErrors") or []
    if active_errors:
        normalized = []
        for index, error in enumerate(active_errors, start=1):
            severity = str(error.get("severity", "medium")).lower()
            priority = {"high": "P1", "medium": "P2", "low": "P3"}.get(severity, "P2")
            normalized.append(
                {
                    "code": error.get("code") or error.get("id") or f"HG-{index:03d}",
                    "severity": priority,
                    "triggered_at": error.get("triggeredAt") or session.get("createdAt") or _iso_now(),
                    "description": error.get("description") or error.get("message") or "Hard Gate anomaly",
                    "resolved": bool(error.get("resolved", False)),
                }
            )
        return normalized

    warnings = (session.get("logicCheck") or {}).get("warnings") or []
    normalized = []
    for index, warning in enumerate(warnings, start=1):
        if warning.get("action") != "REQUIRE_HUMAN_REVIEW":
            continue
        severity = str(warning.get("severity", "medium")).lower()
        priority = {"high": "P1", "medium": "P2", "low": "P3"}.get(severity, "P2")
        normalized.append(
            {
                "code": warning.get("id") or f"HG-{index:03d}",
                "severity": priority,
                "triggered_at": session.get("createdAt") or _iso_now(),
                "description": warning.get("message") or "Hard Gate anomaly",
                "resolved": False,
            }
        )
    return normalized


def _build_state_from_session(session: dict) -> dict:
    review = session.get("review") or {}
    review_type = session.get("reviewType") or "human_review"
    return {
        "run_id": session.get("runId"),
        "draft_report": _coerce_draft_report(session),
        "scorecard": session.get("scorecard"),
        "retry_count": session.get("metadata", {}).get("retryCount", 0),
        "human_review_required": review_type == "human_review" and session.get("status") != "resolved",
        "human_decision": review.get("decision"),
        "human_modified_report": review.get("modifiedReport"),
        "hard_gate_triggered": review_type == "hard_gate" and session.get("status") != "resolved",
        "active_errors": _normalize_hard_gate_errors(session),
        "review_type": review_type,
    }


def _compute_hard_gate_bridge_resume(state: dict, decision: str) -> tuple[dict, dict]:
    if decision == "approved":
        workflow_update = {
            "hard_gate_triggered": False,
            "human_decision": "approved",
            "active_errors": [{**error, "resolved": True} for error in state.get("active_errors", [])],
        }
        next_node = "a4_context_manager"
    elif decision == "rejected":
        workflow_update = {
            "hard_gate_triggered": False,
            "human_decision": "rejected",
        }
        next_node = "__end__"
    else:
        workflow_update = {
            "hard_gate_triggered": True,
            "human_decision": "pending",
        }
        next_node = "hard_gate"

    merged_state = {**state, **workflow_update}
    return merged_state, {
        "success": True,
        "runId": merged_state.get("run_id"),
        "workflowUpdate": workflow_update,
        "nextNode": next_node,
        "humanDecision": merged_state.get("human_decision"),
        "humanReviewRequired": False,
        "hardGateTriggered": merged_state.get("hard_gate_triggered", False),
        "draftReport": merged_state.get("draft_report"),
        "activeErrors": merged_state.get("active_errors"),
    }


def compute_bridge_resume(
    session: dict,
    decision: str,
    modified_report: str | None = None,
    reviewer_id: str | None = None,
    reason: str | None = None,
    operation_id: str | None = None,
) -> dict:
    """bridge 模式的 resume。

    ⚠ **這是這台機器上實際在跑的那一條**：`LANGGRAPH_CHECKPOINTER` 預設 `memory`
    （`.env` 沒有設它），`_is_persistent_runtime_enabled` 只認 sqlite／postgres，
    所以承辦人按下審核時走的是這裡，不是 LangGraph 持久化子圖。
    需求 2 的理由／操作 ID 因此必須在**這裡**也接上——只接 persistent 那條
    等於沒接（實測：工單的理由仍然是「（未填）」）。
    """
    state = _build_state_from_session(session)
    if state.get("review_type") == "hard_gate":
        _, result = _compute_hard_gate_bridge_resume(state, decision)
        return result

    decision_payload: dict[str, Any] = {
        "decision": decision,
        "modified_report": modified_report,
    }
    if reason is not None:
        decision_payload["reason"] = reason
    if operation_id is not None:
        decision_payload["operation_id"] = operation_id
    workflow_update = apply_human_decision(
        state,
        decision_payload,
        reviewer_id=reviewer_id,
    )
    merged_state = {**state, **workflow_update}
    next_node = route_after_a6(merged_state)
    return {
        "success": True,
        "runId": merged_state.get("run_id"),
        "workflowUpdate": workflow_update,
        "nextNode": next_node,
        "humanDecision": merged_state.get("human_decision"),
        "humanReviewRequired": merged_state.get("human_review_required", False),
        "hardGateTriggered": merged_state.get("hard_gate_triggered", False),
        "draftReport": merged_state.get("draft_report"),
        "activeErrors": merged_state.get("active_errors"),
    }


def _is_persistent_runtime_enabled(checkpointer_mode: str) -> bool:
    return checkpointer_mode in {"sqlite", "postgres"}


# audit §3.2：_route_after_hard_gate / _hard_gate_runtime_node / _build_runtime_graph /
# _compile_runtime_graph 已搬到 backend/graph/runtime_hard_gate.py，
# 上方已 import 兩個對外仍要用的（_route_after_hard_gate / _compile_runtime_graph）。


def _runtime_config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


def _extract_checkpoint_metadata(snapshot) -> tuple[str | None, str | None]:
    configurable = (snapshot.config or {}).get("configurable", {})
    checkpoint_ns = configurable.get("checkpoint_ns") or RUNTIME_CHECKPOINT_NAMESPACE
    checkpoint_id = configurable.get("checkpoint_id")
    return checkpoint_ns, checkpoint_id


def _serialize_interrupts(result: dict) -> list[dict]:
    serialized = []
    for item in result.get("__interrupt__", []):
        serialized.append({"id": getattr(item, "id", None), "value": getattr(item, "value", None)})
    return serialized


def _default_runtime_draft_report(run_id: str, metadata: dict | None) -> dict:
    metadata = metadata or {}
    supplied = metadata.get("draftReport")
    if isinstance(supplied, dict):
        return supplied
    if isinstance(supplied, str):
        return {
            "title": metadata.get("title") or "災害應變中心處置報告",
            "body": supplied,
            "sources": metadata.get("sources", []),
            "generated_at": metadata.get("generatedAt") or _iso_now(),
        }
    return {
        "title": metadata.get("title") or f"{run_id} 報告草稿",
        "body": metadata.get("body") or "請人工檢視目前草稿內容，並完成核准、退回或修改。",
        "sources": metadata.get("sources", []),
        "generated_at": metadata.get("generatedAt") or _iso_now(),
    }


def _failed_run_initial_state(run_id: str, metadata: dict) -> dict:
    """失敗產報的卷宗狀態：**沒有草稿就是沒有草稿**（W1）。

    不能讓 `failed_run` 落到一般人工審核分支——那裡的
    `_default_runtime_draft_report()` 會在缺 draftReport 時補一段
    「請人工檢視目前草稿內容，並完成核准、退回或修改。」的預設文字。
    對一次根本沒產出報告的 run 來說，那段文字是憑空捏造的草稿：
    畫面上看起來像有東西可審，稽核上也留下一份不存在的內容。

    這裡改成把失敗原因放進狀態，`draft_report` 留 None。
    可用的決策由 `reviewGuards.FAILED_RUN_DECISIONS` 限制成退回／要求修正，
    兩者在 `decision_service` 都不需要草稿。
    """
    return {
        "draft_report": None,
        "scorecard": None,
        "human_review_required": True,
        "failure_reason": metadata.get("failureReason") or "",
        "active_errors": metadata.get("activeErrors", []),
        "source_conflicts": metadata.get("sourceConflicts", []),
        "retry_count": metadata.get("retryCount", 0),
    }


def _make_runtime_initial_state(run_id: str, trigger_type: str, metadata: dict | None) -> dict:
    state = make_initial_state(run_id, trigger_type=trigger_type)
    metadata = metadata or {}
    if trigger_type == "failed_run":
        state.update(_failed_run_initial_state(run_id, metadata))
    elif trigger_type == "hard_gate":
        state.update(
            {
                "active_errors": metadata.get("activeErrors", []),
                "hard_gate_triggered": True,
            }
        )
    else:
        state.update(
            {
                "raw_evidence": metadata.get("rawEvidence", []),
                "draft_report": _default_runtime_draft_report(run_id, metadata),
                "scorecard": metadata.get("scorecard") or {"overall_weighted_score": 0.86, "redo_flag": False},
                "retry_count": metadata.get("retryCount", 0),
                "human_review_required": True,
                "source_conflicts": metadata.get("sourceConflicts", []),
            }
        )
    return state


def _build_resume_result_from_values(values: dict, trigger_type: str) -> dict:
    next_node = _route_after_hard_gate(values) if trigger_type == "hard_gate" else route_after_a6(values)
    return {
        "success": True,
        "runId": values.get("run_id"),
        "workflowUpdate": {
            "human_review_required": values.get("human_review_required"),
            "human_decision": values.get("human_decision"),
            "human_modified_report": values.get("human_modified_report"),
            "draft_report": values.get("draft_report"),
            "hard_gate_triggered": values.get("hard_gate_triggered"),
            "active_errors": values.get("active_errors"),
        },
        "nextNode": next_node,
        "humanDecision": values.get("human_decision"),
        "humanReviewRequired": values.get("human_review_required", False),
        "hardGateTriggered": values.get("hard_gate_triggered", False),
        "draftReport": values.get("draft_report"),
        "activeErrors": values.get("active_errors"),
    }


def _is_pending_next_node(trigger_type: str, next_node: str) -> bool:
    pending_nodes = {"human_review": "a6_human_coordinator", "hard_gate": "hard_gate"}
    return next_node == pending_nodes.get(trigger_type, "a6_human_coordinator")


def _start_persistent_workflow_run(
    thread_id: str,
    run_id: str,
    trigger_type: str,
    metadata: dict | None,
    checkpointer_mode: str,
) -> dict:
    checkpointer = create_checkpointer(mode=checkpointer_mode)
    app = _compile_runtime_graph(checkpointer=checkpointer, trigger_type=trigger_type)
    config = _runtime_config(thread_id)
    initial_state = _make_runtime_initial_state(run_id, trigger_type, metadata)
    if _run_ledger_enabled():
        # 旗標開啟：以 stream 跑圖並逐節點寫 run_steps（回傳結果含 __interrupt__，行為等同 invoke）
        from backend.services import report_store

        try:
            invoke_result = report_store.run_graph_with_step_ledger(
                app, initial_state, config, run_id
            )
        except Exception as exc:  # noqa: BLE001 — 串流記帳失敗則退回標準 invoke，不影響流程
            logger.warning("[ReportLedger] step 串流失敗，改用標準 invoke：%s", exc)
            invoke_result = app.invoke(initial_state, config=config)
    else:
        invoke_result = app.invoke(initial_state, config=config)
    snapshot = app.get_state(config)
    checkpoint_ns, checkpoint_id = _extract_checkpoint_metadata(snapshot)

    now = _iso_now()
    if _run_ledger_enabled():
        _safe_start_report(run_id, trigger_type, metadata, now)
        # H1：hard_gate 觸發的 active_errors 在 interrupt 前不會以節點 update 出現，
        # start 時直接從 initial_state 補記，否則 run_alarms 對 hard_gate 路徑全空。
        if trigger_type == "hard_gate":
            _safe_record_initial_alarms(run_id, trigger_type, initial_state)
    return {
        "threadId": thread_id,
        "runId": run_id,
        "triggerType": trigger_type,
        "checkpointNamespace": checkpoint_ns,
        "checkpointId": checkpoint_id,
        "runtimeMode": "persistent",
        "checkpointerMode": checkpointer_mode,
        "status": "interrupted",
        "createdAt": now,
        "updatedAt": now,
        "lastResumedAt": None,
        "completedAt": None,
        "resumeCount": 0,
        "lastRuntimeError": None,
        "metadata": metadata or {},
        "initialState": initial_state,
        "stateSnapshot": snapshot.values,
        "interrupts": _serialize_interrupts(invoke_result),
        "lastResumeResult": None,
    }


def _resume_persistent_workflow_run(
    runtime_record: dict,
    decision: str,
    modified_report: str | None = None,
    reviewer_id: str | None = None,
    reason: str | None = None,
    operation_id: str | None = None,
) -> dict:
    trigger_type = runtime_record.get("triggerType") or "human_review"
    checkpointer = create_checkpointer(mode=runtime_record["checkpointerMode"])
    app = _compile_runtime_graph(checkpointer=checkpointer, trigger_type=trigger_type)
    config = _runtime_config(runtime_record["threadId"])
    existing_snapshot = app.get_state(config)
    existing_values = getattr(existing_snapshot, "values", None) or {}
    if not existing_values or not existing_values.get("run_id"):
        raise RuntimeError(f"workflow checkpoint not found: {runtime_record['threadId']}")

    resume_payload: Any = decision
    if modified_report is not None:
        resume_payload = {"decision": decision, "modified_report": modified_report}
    # 人工審核路徑額外夾帶 reviewer_id 供 opt-in 自動建單；
    # hard_gate node 仍以字串契約消費 resume，故不改其 payload。
    # 需求 2：退回理由與操作 ID 也一起夾帶——A6 node 只看得到 resume payload，
    # 沒有它們，自動建單那張「待訂正重產」的理由永遠是「（未填）」。
    if trigger_type != "hard_gate":
        extras = {
            "reviewer_id": reviewer_id,
            "reason": reason,
            "operation_id": operation_id,
        }
        extras = {key: value for key, value in extras.items() if value is not None}
        if extras:
            if not isinstance(resume_payload, dict):
                resume_payload = {"decision": decision}
            resume_payload.update(extras)

    app.invoke(Command(resume=resume_payload), config=config)
    snapshot = app.get_state(config)
    checkpoint_ns, checkpoint_id = _extract_checkpoint_metadata(snapshot)
    resume_result = _build_resume_result_from_values(snapshot.values, trigger_type)

    runtime_record["checkpointNamespace"] = checkpoint_ns
    runtime_record["checkpointId"] = checkpoint_id
    resumed_at = _iso_now()
    runtime_record["updatedAt"] = resumed_at
    runtime_record["lastResumedAt"] = resumed_at
    runtime_record["resumeCount"] = int(runtime_record.get("resumeCount") or 0) + 1
    runtime_record["lastRuntimeError"] = None
    runtime_record["lastResumeResult"] = resume_result
    runtime_record["lastDecision"] = decision
    runtime_record["stateSnapshot"] = snapshot.values
    runtime_record["status"] = "interrupted" if _is_pending_next_node(trigger_type, resume_result["nextNode"]) else "completed"
    runtime_record["completedAt"] = resumed_at if runtime_record["status"] == "completed" else None
    if _run_ledger_enabled():
        original_body = (existing_values.get("draft_report") or {}).get("body")
        _safe_finalize_report(
            runtime_record,
            resume_result,
            decision,
            reviewer_id=reviewer_id,
            modified_report=modified_report,
            original_body=original_body,
        )
    return runtime_record


def _mark_runtime_error(runtime_record: dict, error: Exception) -> dict:
    errored_at = _iso_now()
    runtime_record["updatedAt"] = errored_at
    runtime_record["lastRuntimeError"] = public_reason(error)
    runtime_record["status"] = "error"
    return runtime_record


def start_workflow_run(
    run_id: str,
    trigger_type: str = "manual",
    metadata: dict | None = None,
    session_id: str | None = None,
) -> dict:
    if not run_id:
        raise RuntimeError("run_id is required")

    checkpointer_mode = os.getenv("LANGGRAPH_CHECKPOINTER", "memory").strip().lower()
    runtime_mode = "persistent" if _is_persistent_runtime_enabled(checkpointer_mode) else "bridge"
    thread_id = _make_thread_id(run_id, session_id=session_id)

    if runtime_mode == "persistent":
        record = _start_persistent_workflow_run(
            thread_id=thread_id,
            run_id=run_id,
            trigger_type=trigger_type,
            metadata=metadata,
            checkpointer_mode=checkpointer_mode,
        )
    else:
        checkpointer = create_checkpointer(mode=checkpointer_mode)
        compile_graph(checkpointer=checkpointer)

        now = _iso_now()
        record = {
            "threadId": thread_id,
            "runId": run_id,
            "triggerType": trigger_type,
            "checkpointNamespace": "main",
            "checkpointId": None,
            "runtimeMode": runtime_mode,
            "checkpointerMode": checkpointer_mode,
            "status": "started",
            "createdAt": now,
            "updatedAt": now,
            "lastResumedAt": None,
            "completedAt": None,
            "resumeCount": 0,
            "lastRuntimeError": None,
            "metadata": metadata or {},
            "initialState": make_initial_state(run_id, trigger_type=trigger_type),
            "lastResumeResult": None,
        }

    # 階段 8：人工審核開始時間。建立 HITL session 就等於把這一報交到承辦人手上。
    _record_review_start_metrics(run_id, trigger_type, metadata)

    runs = _read_runtime_runs()
    if any(run["threadId"] == thread_id for run in runs):
        raise RuntimeError(f"workflow thread already exists: {thread_id}")
    runs.insert(0, record)
    _write_runtime_runs(runs)
    return record


def resume_workflow_run(
    thread_id: str,
    decision: str,
    modified_report: str | None = None,
    session: dict | None = None,
) -> dict:
    if not thread_id:
        raise RuntimeError("thread_id is required")

    runs = _read_runtime_runs()
    runtime_index = _get_runtime_index(runs, thread_id)
    runtime_record = runs[runtime_index]

    session_run_id = session.get("runId") if session else None
    runtime_run_id = runtime_record.get("runId")
    if session_run_id and runtime_run_id and session_run_id != runtime_run_id:
        raise RuntimeError(
            f"session run_id does not match workflow thread: {session_run_id} != {runtime_run_id}"
        )

    runtime_status = runtime_record.get("status")
    if runtime_status == "completed":
        raise RuntimeError(f"workflow thread already completed: {thread_id}")
    if runtime_status == "error":
        raise RuntimeError(f"workflow thread is in error state: {thread_id}")

    # reviewer 身份（供 A6 reject/modify opt-in 自動建單）— 由 resolved session 取得
    review_block = (session or {}).get("review") or {}
    reviewed_by = review_block.get("reviewedBy") or {}
    reviewer_id = reviewed_by.get("id") or None
    # 階段 6 要求 4：角色與理由要進稽核紀錄。角色取 session 上人工審核當下的角色快照，
    # 不回頭查使用者表——事後改權限不該改寫歷史紀錄裡「當時是以什麼身分簽的」。
    reviewer_role = reviewed_by.get("role") or None
    review_reason = review_block.get("notes") or None
    before_status = runtime_status
    # 階段 8：原稿要在 resume **之前**取——`stateSnapshot` 會被 resume 後的狀態覆蓋，
    # 事後再取就變成拿修改後的內容跟自己比，修改欄位數永遠是 0。
    pre_resume_body = (
        (runtime_record.get("stateSnapshot") or {}).get("draft_report") or {}
    ).get("body")

    # ── 需求 2：雙帳本保存協定的階段 1（intent）──────────────────────
    #
    # 刻意排在 resume **之前**，而且**不看 `EOC_RUN_LEDGER`**：
    # resume 一跑，checkpoint 就前進了，那個決策在工作流上已經生效。若此時帳本上
    # 沒有任何一列記著「有人打算做這個決策」，中斷後就分不出「承辦人沒按」與
    # 「按了但沒記完」——而後者是要補的，前者不是。
    #
    # 這裡失敗就 raise，什麼都還沒動（fail-closed）。核准決策回 None：那條鏈由
    # `approve_report()` 收尾，不走本協定（見 review_persistence 模組說明）。
    from backend.services import review_persistence

    review_operation = review_persistence.begin_operation(
        runtime_run_id,
        decision=decision,
        actor=reviewer_id,
        actor_role=reviewer_role,
        reason=review_reason,
        thread_id=thread_id,
        session_id=(session or {}).get("id"),
        runtime_before=before_status,
    )
    review_operation_id = (review_operation or {}).get("operation_id")

    try:
        if runtime_record.get("runtimeMode") == "persistent":
            runtime_record = _resume_persistent_workflow_run(
                runtime_record=runtime_record,
                decision=decision,
                modified_report=modified_report,
                reviewer_id=reviewer_id,
                reason=review_reason,
                operation_id=review_operation_id,
            )
        else:
            if not session:
                raise RuntimeError("session payload is required for bridge resume mode")

            resume_result = compute_bridge_resume(
                session=session,
                decision=decision,
                modified_report=modified_report,
                reviewer_id=reviewer_id,
                reason=review_reason,
                operation_id=review_operation_id,
            )

            resumed_at = _iso_now()
            runtime_record["updatedAt"] = resumed_at
            runtime_record["lastResumedAt"] = resumed_at
            runtime_record["resumeCount"] = int(runtime_record.get("resumeCount") or 0) + 1
            runtime_record["lastRuntimeError"] = None
            runtime_record["lastResumeResult"] = resume_result
            runtime_record["lastDecision"] = decision
            trigger_type = runtime_record.get("triggerType") or "human_review"
            runtime_record["status"] = "interrupted" if _is_pending_next_node(trigger_type, resume_result["nextNode"]) else "completed"
            runtime_record["completedAt"] = resumed_at if runtime_record["status"] == "completed" else None
    except Exception as exc:
        if review_operation_id:
            review_persistence.mark_operation_error(
                review_operation_id, public_reason(exc)
            )
        runtime_record = _mark_runtime_error(runtime_record, exc)
        runs[runtime_index] = runtime_record
        _write_runtime_runs(runs)
        raise

    # ── 需求 2：階段 2（報告帳本四表，單一交易）──────────────────────
    #
    # 也不看旗標。寫不進去就跟稽核帳本寫不進去一樣處理：把 thread 標成 error、
    # 落盤、往外拋。**不吞掉**——但 intent 那一列還在，所以這不是死路：
    # `backend/scripts/reconcile_review_decisions.py` 可以只補帳本、不重跑 resume。
    if review_operation_id:
        try:
            review_persistence.record_decision_ledger(
                review_operation_id,
                runtime_after=runtime_record.get("status"),
                completed_at=runtime_record.get("completedAt"),
                next_node=(runtime_record.get("lastResumeResult") or {}).get("nextNode"),
            )
        except Exception as exc:
            review_persistence.mark_operation_error(
                review_operation_id, public_reason(exc)
            )
            runtime_record = _mark_runtime_error(runtime_record, exc)
            runs[runtime_index] = runtime_record
            _write_runtime_runs(runs)
            raise

    # DEVLOG-005 / 階段 6：追加 append-only 稽核帳本（hash chain 防竄改）。
    #
    # 順序刻意排在 `_write_runtime_runs` **之前**：核可、退回、要求修正、人工修改
    # 這幾筆是決定性事件，帳本寫不下來就不該讓決策落盤看起來成功。寫失敗時把 thread
    # 標成 error 並落盤後 re-raise——thread 進入不可再 resume 的狀態，要求人工介入，
    # 這是稽核鏈斷裂時唯一誠實的處置（`review.js` 的 `approve_report` 排在 resume
    # 成功之後，所以這裡失敗＝該報不會被標成已核准，也就不會變成可發布版本）。
    try:
        _record_resume_to_ledger(
            runtime_record, decision, reviewer_id, modified_report,
            reviewer_role=reviewer_role,
            reason=review_reason,
            before_status=before_status,
            operation_id=review_operation_id,
        )
    except Exception as exc:
        if review_operation_id:
            review_persistence.mark_operation_error(
                review_operation_id, public_reason(exc)
            )
        runtime_record = _mark_runtime_error(runtime_record, exc)
        runs[runtime_index] = runtime_record
        _write_runtime_runs(runs)
        raise

    # 階段 8：審核結束。排在稽核帳本之後——帳本失敗會 re-raise 並把 thread 標成 error，
    # 那種情況下這次審核並沒有真的完成，不該在成效報表上留下一筆「已完成審核」。
    _record_review_end_metrics(
        runtime_record.get("runId"),
        decision,
        original_body=pre_resume_body,
        modified_report=modified_report,
    )

    runs[runtime_index] = runtime_record
    _write_runtime_runs(runs)
    return runtime_record


def get_workflow_run(thread_id: str) -> dict:
    runs = _read_runtime_runs()
    runtime_index = _get_runtime_index(runs, thread_id)
    return runs[runtime_index]
