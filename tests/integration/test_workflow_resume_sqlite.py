import os

import pytest


def _start_sqlite_runtime(monkeypatch, tmp_path, run_id: str):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "sqlite")
    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(tmp_path / "langgraph.sqlite"))

    from backend.services.workflow_runtime import start_workflow_run

    started = start_workflow_run(
        run_id,
        trigger_type="manual",
        metadata={
            "draftReport": {
                "title": "災害應變中心處置報告",
                "body": "待人工審核草稿",
                "sources": [],
                "generated_at": "2026-04-14T10:00:00+08:00",
            }
        },
    )
    assert started["status"] == "interrupted"
    assert os.path.exists(os.environ["LANGGRAPH_SQLITE_PATH"])
    return started


def test_sqlite_runtime_supports_start_interrupt_resume(monkeypatch, tmp_path):
    from backend.services.workflow_runtime import get_workflow_run, resume_workflow_run

    started = _start_sqlite_runtime(monkeypatch, tmp_path, "RUN-SQLITE-001")
    resumed = resume_workflow_run(thread_id=started["threadId"], decision="approved")

    assert resumed["status"] == "completed"
    assert resumed["resumeCount"] == 1
    assert resumed["completedAt"] is not None
    assert resumed["lastResumeResult"]["humanDecision"] == "approved"
    assert resumed["lastResumeResult"]["nextNode"] == "__end__"

    persisted = get_workflow_run(started["threadId"])
    assert persisted["status"] == "completed"
    assert persisted["resumeCount"] == 1
    assert persisted["completedAt"] is not None
    assert persisted["checkpointId"]


def test_sqlite_checkpoint_round_trip_preserves_source_descriptor(monkeypatch, tmp_path):
    from backend.services.workflow_runtime import get_workflow_run, resume_workflow_run, start_workflow_run

    source = {
        "source_system": "MANUAL",
        "source_mode": "manual",
        "source_locator": "人工輸入表單",
        "source_field": "evacuation_count",
        "source_record_id": "MANUAL-001",
        "observation_time": "2026-08-26T09:00:00+08:00",
        "fetched_at": "2026-08-26T09:01:00+08:00",
        "fallback_reason": None,
        "workflow_run_id": "RUN-SQLITE-SOURCE",
    }
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "sqlite")
    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(tmp_path / "langgraph.sqlite"))
    started = start_workflow_run(
        "RUN-SQLITE-SOURCE",
        trigger_type="manual",
        metadata={
            "rawEvidence": [{"source": source}],
            "draftReport": {
                "title": "來源保存測試",
                "body": "待人工審核草稿",
                "sources": [{"evidence_id": "EVD-1", "source_path": "manual", "summary": "人工", "source": source}],
                "generated_at": "2026-08-26T09:02:00+08:00",
            },
        },
    )

    assert started["stateSnapshot"]["raw_evidence"][0]["source"] == source
    resume_workflow_run(thread_id=started["threadId"], decision="approved")
    persisted = get_workflow_run(started["threadId"])

    assert persisted["stateSnapshot"]["raw_evidence"][0]["source"] == source
    assert persisted["stateSnapshot"]["draft_report"]["sources"][0]["source"] == source


def test_sqlite_resume_appends_tamper_evident_ledger_entry(monkeypatch, tmp_path):
    """DEVLOG-005 + 階段 6：每次 resume/決策都追加 append-only 帳本，且鏈完整。

    階段 6 起一次核可會寫**兩筆**：既有的 `type="resume"`（back-compat，既有查詢
    與 DEVLOG-005 的說法不變），以及新的 `event_class="final_approval"`（要求 8 的
    「最終核可」類別，帶角色／理由／前後狀態）。這裡兩筆都驗，避免任一方被改掉。
    """
    from backend.services.audit_ledger import LEDGER_OK, read_ledger, verify_persisted_ledger
    from backend.services.workflow_runtime import resume_workflow_run

    started = _start_sqlite_runtime(monkeypatch, tmp_path, "RUN-SQLITE-LEDGER")
    resume_workflow_run(thread_id=started["threadId"], decision="approved")

    ledger = read_ledger()
    assert len(ledger) == 2

    resume_entries = [e for e in ledger if e["event"].get("type") == "resume"]
    assert len(resume_entries) == 1
    resume_event = resume_entries[0]["event"]
    assert resume_event["decision"] == "approved"
    assert resume_event["threadId"] == started["threadId"]

    approval_entries = [
        e for e in ledger if e["event"].get("event_class") == "final_approval"
    ]
    assert len(approval_entries) == 1
    approval_event = approval_entries[0]["event"]
    assert approval_event["decision"] == "approved"
    assert approval_event["threadId"] == started["threadId"]
    assert approval_event["afterStatus"] == "completed"

    # 鏈完整 → 可稽核
    assert verify_persisted_ledger()["status"] == LEDGER_OK


@pytest.mark.parametrize(
    ("decision", "modified_report", "expected_status", "expected_next_node", "expected_body"),
    [
        ("modified", "人工修改後版本", "completed", "__end__", "人工修改後版本"),
        ("rejected", None, "completed", "__end__", "待人工審核草稿"),
        ("pending", None, "interrupted", "a6_human_coordinator", "待人工審核草稿"),
    ],
)
def test_sqlite_runtime_supports_all_a6_outcomes(
    monkeypatch,
    tmp_path,
    decision,
    modified_report,
    expected_status,
    expected_next_node,
    expected_body,
):
    from backend.services.workflow_runtime import get_workflow_run, resume_workflow_run

    started = _start_sqlite_runtime(monkeypatch, tmp_path, f"RUN-SQLITE-{decision.upper()}")
    resumed = resume_workflow_run(
        thread_id=started["threadId"],
        decision=decision,
        modified_report=modified_report,
    )

    assert resumed["status"] == expected_status
    assert resumed["resumeCount"] == 1
    assert resumed["lastResumeResult"]["humanDecision"] == decision
    assert resumed["lastResumeResult"]["nextNode"] == expected_next_node
    assert resumed["lastResumeResult"]["draftReport"]["body"] == expected_body
    if expected_status == "interrupted":
        assert resumed["completedAt"] is None
    else:
        assert resumed["completedAt"] is not None

    persisted = get_workflow_run(started["threadId"])
    assert persisted["status"] == expected_status
    assert persisted["resumeCount"] == 1
    assert persisted["lastResumeResult"]["nextNode"] == expected_next_node
    if expected_status == "interrupted":
        assert persisted["completedAt"] is None
    else:
        assert persisted["completedAt"] is not None
