"""
Hard Gate runtime sub-graph（audit §3.2 + §3.5）。

從 backend/services/workflow_runtime.py 抽出。
這層屬於 graph 組裝層 — import LangGraph + a6 agent 合理（不是反向依賴）。

包含：
- HardGateRuntimeState typed dict
- _hard_gate_runtime_node（interrupt + decision routing）
- _route_after_hard_gate
- build_runtime_graph（雙模式：human_review / hard_gate）
- compile_runtime_graph
"""
from __future__ import annotations

from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from backend.agents.a6_human_coordinator import a6_human_coordinator
from backend.graph.state import EOCState
from backend.graph.workflow import route_after_a6

HARD_GATE_RUNTIME_MESSAGE = "系統偵測到關鍵異常，請人工確認後選擇核准、退回，或稍後再處理。"


class HardGateRuntimeState(TypedDict):
    run_id: str
    trigger_type: str
    active_errors: list[dict]
    hard_gate_triggered: bool
    human_decision: str | None


def _build_hard_gate_payload(state: dict) -> dict:
    return {
        "type": "hard_gate",
        "run_id": state.get("run_id"),
        "active_errors": state.get("active_errors", []),
        "message": HARD_GATE_RUNTIME_MESSAGE,
    }


def _route_after_hard_gate(values: dict) -> str:
    if values.get("hard_gate_triggered", False):
        return "hard_gate"
    if values.get("human_decision") == "approved":
        return "a4_context_manager"
    return "__end__"


def _hard_gate_runtime_node(state: HardGateRuntimeState) -> Command:
    decision = str(interrupt(_build_hard_gate_payload(state)) or "").strip().lower()
    active_errors = state.get("active_errors", [])

    if decision == "approved":
        return Command(
            update={
                "hard_gate_triggered": False,
                "human_decision": "approved",
                "active_errors": [{**error, "resolved": True} for error in active_errors],
            },
            goto="a4_context_manager",
        )

    if decision == "rejected":
        return Command(
            update={
                "hard_gate_triggered": False,
                "human_decision": "rejected",
            },
            goto=END,
        )

    return Command(
        update={
            "hard_gate_triggered": True,
            "human_decision": "pending",
        },
        goto="hard_gate",
    )


def _noop_context_manager(_: HardGateRuntimeState) -> dict:
    return {}


def build_runtime_graph(trigger_type: str = "human_review"):
    """組裝 runtime graph — hard_gate / human_review 雙模式。"""
    if trigger_type == "hard_gate":
        builder = StateGraph(HardGateRuntimeState)
        builder.add_node("hard_gate", _hard_gate_runtime_node)
        builder.add_node("a4_context_manager", _noop_context_manager)
        builder.add_edge(START, "hard_gate")
        builder.add_conditional_edges(
            "hard_gate",
            _route_after_hard_gate,
            {
                "hard_gate": "hard_gate",
                "a4_context_manager": "a4_context_manager",
                "__end__": END,
            },
        )
        builder.add_edge("a4_context_manager", END)
    else:
        builder = StateGraph(EOCState)
        builder.add_node("a6_human_coordinator", a6_human_coordinator)
        builder.add_edge(START, "a6_human_coordinator")
        builder.add_conditional_edges(
            "a6_human_coordinator",
            route_after_a6,
            {
                "a6_human_coordinator": "a6_human_coordinator",
                "__end__": END,
            },
        )
    return builder


def compile_runtime_graph(checkpointer, trigger_type: str = "human_review"):
    return build_runtime_graph(trigger_type=trigger_type).compile(checkpointer=checkpointer)
