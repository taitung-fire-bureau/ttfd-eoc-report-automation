import pytest


def _make_session(run_id: str = "RUN-RUNTIME-001"):
    return {
        "runId": run_id,
        "draftReport": {
            "title": "災害應變中心處置報告",
            "body": "測試草稿內容",
            "sources": [],
            "generated_at": "2026-04-14T10:00:00+08:00",
        },
        "scorecard": {"overall_weighted_score": 0.81, "redo_flag": False},
        "status": "resolved",
        "metadata": {"retryCount": 1},
        "review": None,
    }


@pytest.fixture(autouse=True)
def _isolate_audit_ledger(monkeypatch, tmp_path):
    """resume／核可會寫防竄改稽核帳本；不隔離就會寫進開發機的**正式**帳本。

    這不是假設性風險：`data/audit-ledger.json` 累積到 1490 筆，其中一大部分就是
    歷次跑測試灌進去的。`tests/conftest.py` 的護欄現在會擋下來，這裡補上正確做法。
    """
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))


def test_start_workflow_run_creates_thread_record(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import start_workflow_run

    result = start_workflow_run("RUN-RUNTIME-001", trigger_type="manual")
    assert result["threadId"] == "THREAD-RUN-RUNTIME-001"
    assert result["runId"] == "RUN-RUNTIME-001"
    assert result["status"] == "started"
    assert result["runtimeMode"] == "bridge"
    assert result["lastResumedAt"] is None
    assert result["resumeCount"] == 0
    assert result["completedAt"] is None
    assert result["lastRuntimeError"] is None


def test_start_workflow_run_uses_session_aware_thread_id(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import start_workflow_run

    result = start_workflow_run(
        "RUN-RUNTIME-SESSION-001",
        trigger_type="manual",
        session_id="HITL-123",
    )

    assert result["threadId"] == "THREAD-RUN-RUNTIME-SESSION-001-HITL-123"


def test_start_workflow_run_rejects_duplicate_thread_id(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import start_workflow_run

    start_workflow_run("RUN-RUNTIME-DUP-001", trigger_type="manual", session_id="HITL-1")
    with pytest.raises(RuntimeError, match="workflow thread already exists"):
        start_workflow_run("RUN-RUNTIME-DUP-001", trigger_type="manual", session_id="HITL-1")


def test_resume_workflow_run_updates_runtime_record(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

    start_workflow_run("RUN-RUNTIME-001", trigger_type="manual")
    result = resume_workflow_run(
        thread_id="THREAD-RUN-RUNTIME-001",
        decision="approved",
        session=_make_session(),
    )

    assert result["status"] == "completed"
    assert result["lastResumeResult"]["humanDecision"] == "approved"
    assert result["lastResumeResult"]["nextNode"] == "__end__"
    assert result["lastResumedAt"] is not None


def test_sqlite_start_creates_persistent_interrupt_record(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "sqlite")
    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(tmp_path / "langgraph.sqlite"))

    from backend.services.workflow_runtime import start_workflow_run

    result = start_workflow_run("RUN-RUNTIME-SQLITE-001", trigger_type="manual")

    assert result["runtimeMode"] == "persistent"
    assert result["status"] == "interrupted"
    assert result["checkpointId"]
    assert result["interrupts"][0]["value"]["type"] == "human_review"
    assert result["resumeCount"] == 0
    assert result["completedAt"] is None
    assert result["lastRuntimeError"] is None


def test_resume_workflow_run_tracks_resume_count_and_completion(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

    started = start_workflow_run("RUN-RUNTIME-COUNT-001", trigger_type="manual")
    interrupted = resume_workflow_run(
        thread_id=started["threadId"],
        decision="pending",
        session=_make_session("RUN-RUNTIME-COUNT-001"),
    )
    completed = resume_workflow_run(
        thread_id=started["threadId"],
        decision="approved",
        session=_make_session("RUN-RUNTIME-COUNT-001"),
    )

    assert interrupted["resumeCount"] == 1
    assert interrupted["completedAt"] is None
    assert completed["resumeCount"] == 2
    assert completed["completedAt"] is not None


def test_resume_workflow_run_requires_thread_id():
    from backend.services.workflow_runtime import resume_workflow_run

    with pytest.raises(RuntimeError, match="thread_id is required"):
        resume_workflow_run(thread_id="", decision="approved")


def test_resume_workflow_run_raises_when_thread_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import resume_workflow_run

    with pytest.raises(RuntimeError, match="workflow thread not found"):
        resume_workflow_run(thread_id="THREAD-DOES-NOT-EXIST", decision="approved")


def test_bridge_resume_requires_session_payload(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

    started = start_workflow_run("RUN-RUNTIME-BRIDGE-001", trigger_type="manual")

    with pytest.raises(RuntimeError, match="session payload is required"):
        resume_workflow_run(
            thread_id=started["threadId"],
            decision="approved",
            session=None,
        )


def test_persistent_resume_raises_when_sqlite_checkpoint_is_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "sqlite")
    sqlite_path = tmp_path / "langgraph.sqlite"
    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(sqlite_path))

    from backend.services.workflow_runtime import (
        get_workflow_run,
        resume_workflow_run,
        start_workflow_run,
    )

    started = start_workflow_run("RUN-RUNTIME-SQLITE-MISSING", trigger_type="manual")
    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(tmp_path / "missing-checkpoint.sqlite"))

    with pytest.raises(RuntimeError, match="workflow checkpoint not found"):
        resume_workflow_run(thread_id=started["threadId"], decision="approved")

    persisted = get_workflow_run(started["threadId"])
    assert persisted["status"] == "error"
    assert persisted["lastRuntimeError"].startswith("[INTERNAL_ERROR]")
    assert "workflow checkpoint not found" not in persisted["lastRuntimeError"]


def test_runtime_store_raises_clear_error_when_json_is_corrupted(monkeypatch, tmp_path):
    runtime_store = tmp_path / "workflow-runs.json"
    runtime_store.write_text("{not-json", encoding="utf-8")
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(runtime_store))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import get_workflow_run

    with pytest.raises(RuntimeError, match="workflow runtime store is invalid JSON"):
        get_workflow_run("THREAD-ANY")


def test_runtime_store_treats_empty_file_as_invalid_json(monkeypatch, tmp_path):
    """空檔（被截斷或從未寫入完整 JSON）應拋出 invalid JSON 錯誤，不可靜默回傳空清單。"""
    runtime_store = tmp_path / "workflow-runs.json"
    runtime_store.write_text("", encoding="utf-8")
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(runtime_store))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import get_workflow_run

    with pytest.raises(RuntimeError, match="workflow runtime store is invalid JSON"):
        get_workflow_run("THREAD-ANY")


def test_get_workflow_run_raises_when_thread_id_unknown(monkeypatch, tmp_path):
    """查詢一個從未建立的 threadId 必須拋出 not found 而非回 None。"""
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import get_workflow_run, start_workflow_run

    start_workflow_run("RUN-RUNTIME-LOOKUP-001", trigger_type="manual")

    with pytest.raises(RuntimeError, match="workflow thread not found: THREAD-NEVER-EXISTED"):
        get_workflow_run("THREAD-NEVER-EXISTED")


def test_resume_workflow_run_raises_when_thread_id_unknown(monkeypatch, tmp_path):
    """resume 一個從未 start 過的 threadId 必須拋出 not found，不可靜默建立新 run。"""
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import resume_workflow_run

    with pytest.raises(RuntimeError, match="workflow thread not found"):
        resume_workflow_run(
            thread_id="THREAD-PHANTOM",
            decision="approved",
            session=_make_session("RUN-PHANTOM"),
        )


def test_resume_workflow_run_rejects_completed_thread(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import get_workflow_run, resume_workflow_run, start_workflow_run

    started = start_workflow_run("RUN-RUNTIME-COMPLETED-001", trigger_type="manual")
    resume_workflow_run(
        thread_id=started["threadId"],
        decision="approved",
        session=_make_session("RUN-RUNTIME-COMPLETED-001"),
    )

    with pytest.raises(RuntimeError, match="workflow thread already completed"):
        resume_workflow_run(
            thread_id=started["threadId"],
            decision="approved",
            session=_make_session("RUN-RUNTIME-COMPLETED-001"),
        )

    persisted = get_workflow_run(started["threadId"])
    assert persisted["status"] == "completed"
    assert persisted["resumeCount"] == 1


def test_resume_workflow_run_rejects_error_thread(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "sqlite")
    sqlite_path = tmp_path / "langgraph.sqlite"
    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(sqlite_path))

    from backend.services.workflow_runtime import get_workflow_run, resume_workflow_run, start_workflow_run

    started = start_workflow_run("RUN-RUNTIME-ERROR-001", trigger_type="manual")
    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(tmp_path / "missing-checkpoint.sqlite"))

    with pytest.raises(RuntimeError, match="workflow checkpoint not found"):
        resume_workflow_run(thread_id=started["threadId"], decision="approved")

    with pytest.raises(RuntimeError, match="workflow thread is in error state"):
        resume_workflow_run(thread_id=started["threadId"], decision="approved")

    persisted = get_workflow_run(started["threadId"])
    assert persisted["status"] == "error"
    assert persisted["resumeCount"] == 0


def test_resume_workflow_run_rejects_session_thread_run_id_mismatch(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")

    from backend.services.workflow_runtime import get_workflow_run, resume_workflow_run, start_workflow_run

    started = start_workflow_run("RUN-RUNTIME-MATCH-001", trigger_type="manual")

    with pytest.raises(RuntimeError, match="session run_id does not match workflow thread"):
        resume_workflow_run(
            thread_id=started["threadId"],
            decision="approved",
            session={
                **_make_session(),
                "runId": "RUN-RUNTIME-MISMATCH-999",
            },
        )

    persisted = get_workflow_run(started["threadId"])
    assert persisted["status"] == "started"
    assert persisted["lastRuntimeError"] is None


def test_build_modification_summary_diff_sha_and_lengths():
    from backend.services.workflow_runtime import _build_modification_summary

    summary = _build_modification_summary("第一行\n第二行", "第一行\n第二行已修改")
    assert summary["changed"] is True
    assert summary["original_len"] == len("第一行\n第二行")
    assert summary["modified_len"] == len("第一行\n第二行已修改")
    assert summary["diff_truncated"] is False
    assert "第二行已修改" in summary["diff_summary"]   # diff 看得到改了什麼
    assert len(summary["modified_sha"]) == 64           # SHA-256 hex


def test_build_modification_summary_truncates_long_diff():
    from backend.services.workflow_runtime import (
        _MODIFICATION_DIFF_MAX,
        _build_modification_summary,
    )

    summary = _build_modification_summary("", "\n".join(f"行{i}" for i in range(5000)))
    assert summary["diff_truncated"] is True
    assert len(summary["diff_summary"]) == _MODIFICATION_DIFF_MAX


def test_build_modification_summary_redacts_pii():
    # M1：變更行夾帶的 L3 PII（身分證 / 電話）落帳前被遮蔽，但「改了什麼」仍可讀。
    from backend.services.workflow_runtime import _build_modification_summary

    summary = _build_modification_summary(
        "聯絡人：A",
        "聯絡人：身分證 A123456789 電話 0912345678 已更新",
    )
    assert "已更新" in summary["diff_summary"]            # 非敏感變更仍可讀
    assert "A123456789" not in summary["diff_summary"]   # 身分證被遮
    assert "0912345678" not in summary["diff_summary"]   # 電話被遮
