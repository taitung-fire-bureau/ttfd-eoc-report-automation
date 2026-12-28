import json
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
START_SCRIPT = ROOT / "backend" / "scripts" / "workflow_start.py"
RESUME_SCRIPT = ROOT / "backend" / "scripts" / "workflow_resume.py"
STATUS_SCRIPT = ROOT / "backend" / "scripts" / "workflow_status.py"


def test_workflow_start_and_resume_scripts_round_trip(tmp_path):
    env = os.environ.copy()
    env["WORKFLOW_RUNTIME_STORE_PATH"] = str(tmp_path / "workflow-runs.json")

    start_payload = {
        "sessionId": "HITL-SCRIPT-001",
        "runId": "RUN-SCRIPT-001",
        "triggerType": "manual",
        "metadata": {"source": "integration-test"},
    }
    start_result = subprocess.run(
        [sys.executable, str(START_SCRIPT)],
        input=json.dumps(start_payload, ensure_ascii=False),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=True,
        cwd=str(ROOT),
        env=env,
    )
    runtime = json.loads(start_result.stdout)
    assert runtime["threadId"] == "THREAD-RUN-SCRIPT-001-HITL-SCRIPT-001"

    resume_payload = {
        "threadId": runtime["threadId"],
        "decision": "approved",
        "session": {
            "runId": "RUN-SCRIPT-001",
            "draftReport": {
                "title": "測試草稿",
                "body": "原始內容",
                "sources": [],
                "generated_at": "2026-04-14T10:00:00+08:00",
            },
            "scorecard": {"overall_weighted_score": 0.9, "redo_flag": False},
            "status": "resolved",
            "metadata": {"retryCount": 0},
            "review": None,
        },
    }
    resume_result = subprocess.run(
        [sys.executable, str(RESUME_SCRIPT)],
        input=json.dumps(resume_payload, ensure_ascii=False),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=True,
        cwd=str(ROOT),
        env=env,
    )
    resumed = json.loads(resume_result.stdout)
    assert resumed["status"] == "completed"
    assert resumed["lastResumeResult"]["nextNode"] == "__end__"
    assert resumed["lastResumedAt"] is not None


def test_workflow_start_script_returns_clean_error_when_run_id_missing(tmp_path):
    env = os.environ.copy()
    env["WORKFLOW_RUNTIME_STORE_PATH"] = str(tmp_path / "workflow-runs.json")

    start_result = subprocess.run(
        [sys.executable, str(START_SCRIPT)],
        input=json.dumps({"triggerType": "manual"}, ensure_ascii=False),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        cwd=str(ROOT),
        env=env,
    )

    assert start_result.returncode == 1
    assert "runId" in (start_result.stderr or "")


def test_workflow_status_script_returns_clean_error_when_thread_id_missing(tmp_path):
    env = os.environ.copy()
    env["WORKFLOW_RUNTIME_STORE_PATH"] = str(tmp_path / "workflow-runs.json")

    status_result = subprocess.run(
        [sys.executable, str(STATUS_SCRIPT)],
        input=json.dumps({}, ensure_ascii=False),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        cwd=str(ROOT),
        env=env,
    )

    assert status_result.returncode == 1
    assert "threadId" in (status_result.stderr or "")


def test_workflow_status_script_reports_unknown_thread(tmp_path):
    """查詢一個從未建立的 threadId，腳本應回 non-zero + clear error，不可回 0/空輸出。"""
    env = os.environ.copy()
    env["WORKFLOW_RUNTIME_STORE_PATH"] = str(tmp_path / "workflow-runs.json")

    status_result = subprocess.run(
        [sys.executable, str(STATUS_SCRIPT)],
        input=json.dumps({"threadId": "THREAD-DOES-NOT-EXIST"}, ensure_ascii=False),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        cwd=str(ROOT),
        env=env,
    )

    assert status_result.returncode == 1
    assert "workflow thread not found" in (status_result.stderr or "")


def test_workflow_status_script_handles_corrupted_runtime_store(tmp_path):
    """runtime store 是壞 JSON 時，status 腳本應 non-zero 並包含明確錯誤訊息。"""
    runtime_store = tmp_path / "workflow-runs.json"
    runtime_store.write_text("{not-valid-json", encoding="utf-8")

    env = os.environ.copy()
    env["WORKFLOW_RUNTIME_STORE_PATH"] = str(runtime_store)

    status_result = subprocess.run(
        [sys.executable, str(STATUS_SCRIPT)],
        input=json.dumps({"threadId": "THREAD-ANY"}, ensure_ascii=False),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        cwd=str(ROOT),
        env=env,
    )

    assert status_result.returncode == 1
    assert "invalid JSON" in (status_result.stderr or "")


def test_workflow_start_script_rejects_duplicate_thread_id(tmp_path):
    """同一個 sessionId + runId 連續 start 兩次，第二次應 non-zero（不可覆寫第一個 thread）。"""
    env = os.environ.copy()
    env["WORKFLOW_RUNTIME_STORE_PATH"] = str(tmp_path / "workflow-runs.json")

    payload = json.dumps(
        {"sessionId": "HITL-DUP-001", "runId": "RUN-DUP-001", "triggerType": "manual"},
        ensure_ascii=False,
    )

    first = subprocess.run(
        [sys.executable, str(START_SCRIPT)],
        input=payload,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=True,
        cwd=str(ROOT),
        env=env,
    )
    assert first.returncode == 0

    second = subprocess.run(
        [sys.executable, str(START_SCRIPT)],
        input=payload,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        cwd=str(ROOT),
        env=env,
    )

    assert second.returncode == 1
    assert "duplicate" in (second.stderr or "").lower() or "exists" in (second.stderr or "").lower()
