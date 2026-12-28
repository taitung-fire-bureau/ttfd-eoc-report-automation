import importlib
import os

import pytest


def _require_postgres_runtime(monkeypatch):
    dsn = os.getenv("LANGGRAPH_POSTGRES_DSN") or os.getenv("DATABASE_URL")
    if not dsn:
        pytest.skip("Postgres smoke test requires LANGGRAPH_POSTGRES_DSN or DATABASE_URL")

    try:
        importlib.import_module("langgraph.checkpoint.postgres")
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"Postgres saver is not available in this environment: {exc}")

    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "postgres")
    monkeypatch.setenv("LANGGRAPH_POSTGRES_DSN", dsn)


def _draft_metadata():
    return {
        "draftReport": {
            "title": "災害應變中心處置報告",
            "body": "待人工審核草稿",
            "sources": [],
            "generated_at": "2026-04-14T10:00:00+08:00",
        }
    }


def test_postgres_runtime_supports_start_interrupt_resume(monkeypatch, tmp_path):
    _require_postgres_runtime(monkeypatch)
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))

    from backend.services.workflow_runtime import get_workflow_run, resume_workflow_run, start_workflow_run

    started = start_workflow_run(
        "RUN-POSTGRES-001",
        trigger_type="manual",
        metadata=_draft_metadata(),
        session_id="HITL-PG-001",
    )

    assert started["runtimeMode"] == "persistent"
    assert started["checkpointerMode"] == "postgres"
    assert started["status"] == "interrupted"
    assert started["checkpointId"]

    resumed = resume_workflow_run(thread_id=started["threadId"], decision="approved")
    assert resumed["status"] == "completed"
    assert resumed["lastResumeResult"]["nextNode"] == "__end__"
    assert resumed["resumeCount"] == 1
    assert resumed["completedAt"] is not None

    persisted = get_workflow_run(started["threadId"])
    assert persisted["status"] == "completed"
    assert persisted["lastRuntimeError"] is None


def test_postgres_runtime_blocks_repeated_resume_after_completion(monkeypatch, tmp_path):
    _require_postgres_runtime(monkeypatch)
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))

    from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

    started = start_workflow_run(
        "RUN-POSTGRES-COMPLETE-001",
        trigger_type="manual",
        metadata=_draft_metadata(),
        session_id="HITL-PG-COMPLETE-001",
    )
    resume_workflow_run(thread_id=started["threadId"], decision="approved")

    with pytest.raises(RuntimeError, match="workflow thread already completed"):
        resume_workflow_run(thread_id=started["threadId"], decision="approved")
