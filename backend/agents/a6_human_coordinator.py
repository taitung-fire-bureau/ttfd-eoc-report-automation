"""
A6 Human Coordinator (LangGraph node).

This node pauses the workflow and waits for a human decision after Agent B
requests review.

audit polish（2026-05-22）：純決策邏輯（`apply_human_decision` /
`build_human_review_payload` / `_normalize_decision` / `_maybe_create_ticket` /
`HUMAN_REVIEW_MESSAGE`）已抽到 `backend/services/decision_service.py`，
消除 services 層 `workflow_runtime` 對本 agents 模組的反向依賴。
本檔保留 LangGraph node 本體（interrupt + node 實例），並 re-export 上述符號
以維持既有 import 路徑與測試的 back-compat。
"""

from __future__ import annotations

import logging

from langgraph.types import interrupt

from backend.agents.base import BaseAgent
from backend.graph.state import EOCState
from backend.services.decision_service import (
    HUMAN_REVIEW_MESSAGE,
    apply_human_decision,
    build_human_review_payload,
)

logger = logging.getLogger(__name__)

# back-compat re-export：既有 import（含 tests）仍可從本模組取用這些符號。
__all__ = [
    "HUMAN_REVIEW_MESSAGE",
    "apply_human_decision",
    "build_human_review_payload",
    "A6HumanCoordinator",
    "a6_human_coordinator",
]


class A6HumanCoordinator:
    name = "a6_human_coordinator"

    def __call__(self, state: EOCState) -> dict:
        logger.info("[A6] Entering human review for run_id=%s", state.get("run_id"))
        decision = interrupt(build_human_review_payload(state))
        return apply_human_decision(state, decision)


a6_human_coordinator: BaseAgent = A6HumanCoordinator()
