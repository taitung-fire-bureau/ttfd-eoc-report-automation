import pytest


def _hard_gate_session(run_id: str = "RUN-HARD-GATE-001"):
    return {
        "runId": run_id,
        "reviewType": "hard_gate",
        "status": "pending",
        "logicCheck": {
            "warnings": [
                {
                    "id": "RAIN_FLOOD_MISMATCH",
                    "severity": "high",
                    "message": "雨量與積淹水描述不一致",
                    "action": "REQUIRE_HUMAN_REVIEW",
                }
            ]
        },
        "metadata": {
            "activeErrors": [
                {
                    "id": "RAIN_FLOOD_MISMATCH",
                    "severity": "high",
                    "message": "雨量與積淹水描述不一致",
                }
            ]
        },
        "review": None,
    }


def test_hard_gate_bridge_resume_routes_to_a4():
    from backend.services.workflow_runtime import compute_bridge_resume

    result = compute_bridge_resume(_hard_gate_session(), "approved")

    assert result["nextNode"] == "a4_context_manager"
    assert result["humanDecision"] == "approved"
    assert result["hardGateTriggered"] is False
    assert result["activeErrors"][0]["resolved"] is True


def test_hard_gate_bridge_resume_stays_pending():
    from backend.services.workflow_runtime import compute_bridge_resume

    result = compute_bridge_resume(_hard_gate_session(), "pending")

    assert result["nextNode"] == "hard_gate"
    assert result["humanDecision"] == "pending"
    assert result["hardGateTriggered"] is True


@pytest.fixture(autouse=True)
def _isolate_audit_ledger(monkeypatch, tmp_path):
    """resume／核可會寫防竄改稽核帳本；不隔離就會寫進開發機的**正式**帳本。

    這不是假設性風險：`data/audit-ledger.json` 累積到 1490 筆，其中一大部分就是
    歷次跑測試灌進去的。`tests/conftest.py` 的護欄現在會擋下來，這裡補上正確做法。
    """
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))


def test_persistent_hard_gate_runtime_supports_approve_to_a4(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "sqlite")
    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(tmp_path / "langgraph.sqlite"))

    from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

    started = start_workflow_run(
        "RUN-HARD-GATE-PERSIST-001",
        trigger_type="hard_gate",
        metadata=_hard_gate_session()["metadata"],
        session_id="HITL-HARD-GATE-001",
    )

    assert started["status"] == "interrupted"
    assert started["interrupts"][0]["value"]["type"] == "hard_gate"

    resumed = resume_workflow_run(thread_id=started["threadId"], decision="approved")

    assert resumed["status"] == "completed"
    assert resumed["lastResumeResult"]["nextNode"] == "a4_context_manager"
    assert resumed["lastResumeResult"]["hardGateTriggered"] is False
