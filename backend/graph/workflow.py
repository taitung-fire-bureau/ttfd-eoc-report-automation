"""
EOC LangGraph workflow.

Current flow:
START
  -> A1 CWA agent
  -> A2 fire department scraper
  -> A3 anomaly auditor
  -> Hard Gate or A4 context manager
  -> Format Validation Gate
  -> A5 drafting specialist
  -> Agent B scorer
  -> A5 retry / A6 human coordinator
"""

import logging
from typing import Literal, Optional

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from backend.agents.a1_cwa_agent import a1_cwa_agent
from backend.agents.a2_fire_dept_scraper import a2_fire_dept_scraper
from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
from backend.agents.a4_context_manager import a4_context_manager
from backend.agents.a5_drafting_specialist import a5_drafting_specialist
from backend.agents.value_source_gate import value_source_gate
from backend.agents.a6_human_coordinator import a6_human_coordinator
from backend.agents.agent_b_scorer import agent_b_scorer
from backend.agents.format_validation_gate import format_validation_gate
from backend.graph.checkpointer import create_checkpointer
from backend.graph.state import EOCState

logger = logging.getLogger(__name__)

HARD_GATE_MESSAGE = "系統偵測到關鍵異常，請人工確認後輸入 approved 或 rejected。"


def route_after_agent_b(
    state: EOCState,
) -> Literal["a5_drafting_specialist", "a6_human_coordinator"]:
    """
    Agent B routing rules.

    - human_review_required = True -> A6
    - scorecard.redo_flag = True -> retry A5
    - otherwise -> A6 for mandatory human sign-off before formal completion
    """
    if state.get("human_review_required", False):
        logger.info("[Workflow] Agent B routed to A6 human coordinator")
        return "a6_human_coordinator"

    scorecard = state.get("scorecard")
    if scorecard and scorecard.get("redo_flag", False):
        logger.info(
            "[Workflow] Agent B requested A5 retry at retry_count=%s",
            state.get("retry_count"),
        )
        return "a5_drafting_specialist"

    logger.info("[Workflow] Agent B passed, routing to A6 human coordinator for sign-off")
    return "a6_human_coordinator"


def route_after_format_gate(state: EOCState) -> Literal["a5_drafting_specialist", "hard_gate"]:
    """
    Format Gate routing rules.

    - passed -> A5
    - failed -> Hard Gate
    """
    if state.get("format_gate_passed", False):
        logger.info("[Workflow] Format Gate passed, routing to A5")
        return "a5_drafting_specialist"

    failures = state.get("format_gate_failures", [])
    logger.warning(
        "[Workflow] Format Gate failed with %s issues, routing to Hard Gate",
        len(failures),
    )
    return "hard_gate"


def route_after_a6(state: EOCState) -> Literal["a6_human_coordinator", "__end__"]:
    """
    A6 routing rules.

    - human_review_required = True -> stay in A6
    - otherwise -> END
    """
    if state.get("human_review_required", False):
        logger.info("[Workflow] A6 still requires human review, staying in A6")
        return "a6_human_coordinator"

    logger.info("[Workflow] A6 review resolved, workflow ends")
    return "__end__"


def route_after_a3(state: EOCState) -> Literal["hard_gate", "a4_context_manager"]:
    """
    A3 routing rules.

    - hard_gate_triggered = True -> Hard Gate
    - otherwise -> A4
    """
    if state.get("hard_gate_triggered", False):
        logger.warning("[Workflow] Hard Gate triggered for run_id=%s", state.get("run_id"))
        return "hard_gate"
    return "a4_context_manager"


def hard_gate_node(state: EOCState) -> Command:
    """
    Pause the workflow for critical anomalies and wait for human approval.
    """
    active_errors = state.get("active_errors", [])
    logger.info(
        "[Workflow] Entering Hard Gate with %s active errors for run_id=%s",
        len(active_errors),
        state.get("run_id"),
    )

    human_decision: str = interrupt(
        {
            "type": "hard_gate",
            "run_id": state.get("run_id"),
            "active_errors": active_errors,
            "message": HARD_GATE_MESSAGE,
        }
    )

    if human_decision == "approved":
        logger.info("[Workflow] Hard Gate approved, resuming to A4")
        return Command(
            update={
                "hard_gate_triggered": False,
                "human_decision": "approved",
                "active_errors": [{**error, "resolved": True} for error in active_errors],
            },
            goto="a4_context_manager",
        )

    logger.warning("[Workflow] Hard Gate rejected with decision=%r", human_decision)
    return Command(
        update={"human_decision": human_decision or "rejected"},
        goto=END,
    )


def build_graph() -> StateGraph:
    """Build the workflow graph without compiling it."""
    builder = StateGraph(EOCState)

    builder.add_node("a1_cwa_agent", a1_cwa_agent)
    builder.add_node("a2_fire_dept_scraper", a2_fire_dept_scraper)
    builder.add_node("a3_anomaly_auditor", a3_anomaly_auditor)
    builder.add_node("hard_gate", hard_gate_node)
    builder.add_node("a4_context_manager", a4_context_manager)
    builder.add_node("format_validation_gate", format_validation_gate)
    builder.add_node("a5_drafting_specialist", a5_drafting_specialist)
    # 階段 5（DEVLOG-061）：數值來源檢核排在 A5 之後、Agent B 之前——
    # 「草稿的每個數字說不說得出從哪裡來」必須等草稿組出來才驗得了，
    # 但一定要趕在人工簽名之前。
    builder.add_node("value_source_gate", value_source_gate)
    builder.add_node("agent_b_scorer", agent_b_scorer)
    builder.add_node("a6_human_coordinator", a6_human_coordinator)

    builder.add_edge(START, "a1_cwa_agent")
    builder.add_edge(START, "a2_fire_dept_scraper")

    builder.add_edge("a1_cwa_agent", "a3_anomaly_auditor")
    builder.add_edge("a2_fire_dept_scraper", "a3_anomaly_auditor")

    builder.add_conditional_edges(
        "a3_anomaly_auditor",
        route_after_a3,
        {
            "hard_gate": "hard_gate",
            "a4_context_manager": "a4_context_manager",
        },
    )

    builder.add_edge("a4_context_manager", "format_validation_gate")
    builder.add_conditional_edges(
        "format_validation_gate",
        route_after_format_gate,
        {
            "a5_drafting_specialist": "a5_drafting_specialist",
            "hard_gate": "hard_gate",
        },
    )

    builder.add_edge("a5_drafting_specialist", "value_source_gate")
    builder.add_edge("value_source_gate", "agent_b_scorer")
    builder.add_conditional_edges(
        "agent_b_scorer",
        route_after_agent_b,
        {
            "a5_drafting_specialist": "a5_drafting_specialist",
            "a6_human_coordinator": "a6_human_coordinator",
        },
    )

    builder.add_conditional_edges(
        "a6_human_coordinator",
        route_after_a6,
        {
            "a6_human_coordinator": "a6_human_coordinator",
            "__end__": END,
        },
    )
    return builder


def compile_graph(checkpointer=None):
    """
    Compile the workflow graph.

    Defaults to MemorySaver for local development and tests.
    """
    if checkpointer is None:
        checkpointer = create_checkpointer()
    return build_graph().compile(checkpointer=checkpointer)


def make_initial_state(
    run_id: str,
    trigger_type: str = "manual",
    previous_d_state: Optional[dict] = None,
    report_seq: Optional[int] = None,
    emergency_response_level: Optional[str] = None,
    event_name: Optional[str] = None,
    cross_report_overrides: Optional[list] = None,
    manual_value_entries: Optional[list] = None,
) -> dict:
    """Create the initial workflow state."""
    return {
        "run_id": run_id,
        "trigger_type": trigger_type,
        "raw_evidence": [],
        "evidence_chunks": [],
        "active_errors": [],
        "hard_gate_triggered": False,
        "previous_d_state": previous_d_state,
        "diff_log": [],
        "format_gate_passed": None,
        "format_gate_failures": [],
        "format_gate_verdict": None,
        "draft_report": None,
        "report_sources": [],
        "retry_count": 0,
        "scorecard": None,
        "frozen_rubric_hash": None,
        "human_review_required": False,
        "human_decision": None,
        "human_modified_report": None,
        "final_report_internal": None,
        "final_report_external": None,
        "privacy_classification": None,
        "report_time": None,
        "d_state_vector": None,
        "degradation_report": None,
        "report_seq": report_seq,
        "emergency_response_level": emergency_response_level,
        # DEVLOG-060：跨報比對需要事件識別（判事件切換）與承辦人的資料訂正註記
        "event_name": event_name,
        "cross_report_overrides": list(cross_report_overrides or []),
        "logic_check_results": [],
        "value_trace": [],
        "value_provenance": [],
        # DEVLOG-061：人工補入數值（六欄齊全才算有來源，見 value_provenance）
        "manual_value_entries": list(manual_value_entries or []),
        "cross_report_skips": [],
        "format_gate_warnings": [],
        "format_gate_violations": [],
    }
