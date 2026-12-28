"""
Unit tests for workflow routing and graph setup.
"""

import pytest


def make_state(hard_gate_triggered=False, run_id="RUN-TEST-001", active_errors=None):
    return {
        "run_id": run_id,
        "hard_gate_triggered": hard_gate_triggered,
        "active_errors": active_errors or [],
        "raw_evidence": [],
        "trigger_type": "manual",
    }


class TestRouteAfterA3:

    def test_routes_to_a4_when_no_hard_gate(self):
        from backend.graph.workflow import route_after_a3

        state = make_state(hard_gate_triggered=False)
        assert route_after_a3(state) == "a4_context_manager"

    def test_routes_to_hard_gate_when_triggered(self):
        from backend.graph.workflow import route_after_a3

        state = make_state(hard_gate_triggered=True)
        assert route_after_a3(state) == "hard_gate"

    def test_routes_to_a4_when_key_missing(self):
        from backend.graph.workflow import route_after_a3

        state = {"run_id": "RUN-001"}
        assert route_after_a3(state) == "a4_context_manager"

    def test_return_value_is_string(self):
        from backend.graph.workflow import route_after_a3

        result = route_after_a3(make_state())
        assert isinstance(result, str)


class TestMakeInitialState:

    def test_contains_run_id(self):
        from backend.graph.workflow import make_initial_state

        state = make_initial_state("RUN-20260326-ABCDEF")
        assert state["run_id"] == "RUN-20260326-ABCDEF"

    def test_raw_evidence_is_empty(self):
        from backend.graph.workflow import make_initial_state

        state = make_initial_state("RUN-001")
        assert state["raw_evidence"] == []

    def test_hard_gate_is_false(self):
        from backend.graph.workflow import make_initial_state

        state = make_initial_state("RUN-001")
        assert state["hard_gate_triggered"] is False

    def test_trigger_type_default_manual(self):
        from backend.graph.workflow import make_initial_state

        state = make_initial_state("RUN-001")
        assert state["trigger_type"] == "manual"

    def test_trigger_type_scheduled(self):
        from backend.graph.workflow import make_initial_state

        state = make_initial_state("RUN-001", trigger_type="scheduled")
        assert state["trigger_type"] == "scheduled"

    def test_all_required_keys_present(self):
        from backend.graph.workflow import make_initial_state

        state = make_initial_state("RUN-001")
        required_keys = [
            "run_id",
            "trigger_type",
            "raw_evidence",
            "evidence_chunks",
            "active_errors",
            "hard_gate_triggered",
            "previous_d_state",
            "diff_log",
            "draft_report",
            "retry_count",
        ]
        for key in required_keys:
            assert key in state, f"missing key: {key}"


class TestRouteAfterAgentB:

    def _make_state(self, human_review_required=False, redo_flag=False, retry_count=0, scorecard=None):
        sc = scorecard
        if sc is None and redo_flag:
            sc = {"redo_flag": True, "overall_weighted_score": 0.70}
        elif sc is None and not redo_flag and not human_review_required:
            sc = {"redo_flag": False, "overall_weighted_score": 0.90}
        return {
            "human_review_required": human_review_required,
            "scorecard": sc,
            "retry_count": retry_count,
        }

    def test_passing_score_routes_to_a6_for_formal_signoff(self):
        from backend.graph.workflow import route_after_agent_b

        state = self._make_state(human_review_required=False, redo_flag=False)
        assert route_after_agent_b(state) == "a6_human_coordinator"

    def test_redo_flag_routes_to_a5(self):
        from backend.graph.workflow import route_after_agent_b

        state = self._make_state(human_review_required=False, redo_flag=True)
        assert route_after_agent_b(state) == "a5_drafting_specialist"

    def test_human_review_required_routes_to_a6(self):
        from backend.graph.workflow import route_after_agent_b

        state = self._make_state(human_review_required=True, redo_flag=False)
        assert route_after_agent_b(state) == "a6_human_coordinator"

    def test_human_review_takes_priority_over_redo(self):
        from backend.graph.workflow import route_after_agent_b

        state = self._make_state(human_review_required=True, redo_flag=True)
        assert route_after_agent_b(state) == "a6_human_coordinator"

    def test_none_scorecard_with_human_review_routes_to_a6(self):
        from backend.graph.workflow import route_after_agent_b

        state = {"human_review_required": True, "scorecard": None, "retry_count": 0}
        assert route_after_agent_b(state) == "a6_human_coordinator"

    def test_return_value_is_string(self):
        from backend.graph.workflow import route_after_agent_b

        state = self._make_state()
        assert isinstance(route_after_agent_b(state), str)


class TestRouteAfterA6:

    def test_pending_review_stays_in_a6(self):
        from backend.graph.workflow import route_after_a6

        state = {"human_review_required": True}
        assert route_after_a6(state) == "a6_human_coordinator"

    def test_resolved_review_routes_to_end(self):
        from backend.graph.workflow import route_after_a6

        state = {"human_review_required": False, "human_decision": "approved"}
        assert route_after_a6(state) == "__end__"


class TestRouteAfterFormatGate:

    def test_passed_format_gate_routes_to_a5(self):
        from backend.graph.workflow import route_after_format_gate

        state = {"format_gate_passed": True, "format_gate_failures": []}
        assert route_after_format_gate(state) == "a5_drafting_specialist"

    def test_failed_format_gate_routes_to_hard_gate(self):
        from backend.graph.workflow import route_after_format_gate

        state = {
            "format_gate_passed": False,
            "format_gate_failures": ["缺少必填章節"],
        }
        assert route_after_format_gate(state) == "hard_gate"

    def test_missing_format_gate_result_routes_to_hard_gate(self):
        from backend.graph.workflow import route_after_format_gate

        state = {}
        assert route_after_format_gate(state) == "hard_gate"


class TestHardGateNode:

    def test_interrupt_payload_uses_readable_message(self):
        from unittest.mock import patch

        from backend.graph.workflow import HARD_GATE_MESSAGE, hard_gate_node

        state = {
            "run_id": "RUN-TEST-001",
            "active_errors": [{"code": "E003"}],
        }

        with patch("backend.graph.workflow.interrupt", return_value="approved") as mock_interrupt:
            hard_gate_node(state)

        payload = mock_interrupt.call_args.args[0]
        assert payload["message"] == HARD_GATE_MESSAGE

    def test_approved_decision_resumes_to_a4_and_resolves_errors(self):
        from unittest.mock import patch

        from backend.graph.workflow import hard_gate_node

        state = {
            "run_id": "RUN-TEST-001",
            "active_errors": [{"code": "E003", "resolved": False}],
        }

        with patch("backend.graph.workflow.interrupt", return_value="approved"):
            command = hard_gate_node(state)

        assert command.goto == "a4_context_manager"
        assert command.update["hard_gate_triggered"] is False
        assert command.update["human_decision"] == "approved"
        assert command.update["active_errors"][0]["resolved"] is True

    def test_rejected_decision_routes_to_end(self):
        from unittest.mock import patch

        from backend.graph.workflow import hard_gate_node

        state = {
            "run_id": "RUN-TEST-001",
            "active_errors": [{"code": "E003"}],
        }

        with patch("backend.graph.workflow.interrupt", return_value="rejected"):
            command = hard_gate_node(state)

        assert command.goto == "__end__"
        assert command.update["human_decision"] == "rejected"


class TestBuildGraph:

    def test_graph_compiles_without_error(self):
        try:
            from backend.graph.workflow import compile_graph

            app = compile_graph()
            assert app is not None
        except ImportError as exc:
            pytest.skip(f"langgraph not installed: {exc}")

    def test_build_graph_returns_state_graph(self):
        try:
            from backend.graph.workflow import build_graph
            from langgraph.graph import StateGraph

            builder = build_graph()
            assert isinstance(builder, StateGraph)
        except ImportError as exc:
            pytest.skip(f"langgraph not installed: {exc}")


class TestWorkflowGraphRouting:

    def test_agent_b_pass_interrupts_at_a6_for_formal_signoff(self, monkeypatch):
        try:
            from langgraph.checkpoint.memory import MemorySaver
            from langgraph.types import interrupt

            import backend.graph.workflow as workflow
        except ImportError as exc:
            pytest.skip(f"langgraph not installed: {exc}")

        def pass_node(_state):
            return {}

        def a3_passes(_state):
            return {"hard_gate_triggered": False}

        def a4_passes(_state):
            return {
                "format_gate_passed": True,
                "evidence_chunks": [{"content_summary": "測試證據"}],
            }

        def format_gate_passes(_state):
            return {"format_gate_passed": True, "format_gate_failures": []}

        def a5_drafts(_state):
            return {
                "draft_report": {
                    "title": "測試報告",
                    "body": "測試報告內容",
                }
            }

        def agent_b_passes(_state):
            return {
                "scorecard": {
                    "redo_flag": False,
                    "overall_weighted_score": 0.95,
                    "verdict": "PASS",
                },
                "human_review_required": False,
            }

        def a6_interrupts(state):
            decision = interrupt(
                {
                    "type": "human_review",
                    "run_id": state.get("run_id"),
                    "draft_report": state.get("draft_report"),
                }
            )
            return {"human_decision": decision, "human_review_required": False}

        monkeypatch.setattr(workflow, "a1_cwa_agent", pass_node)
        monkeypatch.setattr(workflow, "a2_fire_dept_scraper", pass_node)
        monkeypatch.setattr(workflow, "a3_anomaly_auditor", a3_passes)
        monkeypatch.setattr(workflow, "a4_context_manager", a4_passes)
        monkeypatch.setattr(workflow, "format_validation_gate", format_gate_passes)
        monkeypatch.setattr(workflow, "a5_drafting_specialist", a5_drafts)
        monkeypatch.setattr(workflow, "agent_b_scorer", agent_b_passes)
        monkeypatch.setattr(workflow, "a6_human_coordinator", a6_interrupts)

        app = workflow.build_graph().compile(checkpointer=MemorySaver())
        config = {"configurable": {"thread_id": "unit-agent-b-pass-a6"}}
        state = workflow.make_initial_state("RUN-UNIT-A6-SIGNOFF")

        chunks = list(app.stream(state, config=config))

        interrupts = [chunk["__interrupt__"] for chunk in chunks if "__interrupt__" in chunk]
        assert interrupts, "Agent B passing path should interrupt at A6"
        assert interrupts[0][0].value["type"] == "human_review"
        assert interrupts[0][0].value["run_id"] == "RUN-UNIT-A6-SIGNOFF"
