"""`failed_run` 卷宗的工作流語意：沒有草稿就是沒有草稿（W1）。

一般人工審核路徑在缺 `draftReport` 時會由 `_default_runtime_draft_report()`
補一段預設文字：

    「請人工檢視目前草稿內容，並完成核准、退回或修改。」

對一次**根本沒產出報告**的 run 來說，那段文字是憑空捏造的草稿——畫面上看起來
像有東西可審，稽核上也留下一份不存在的內容。失敗卷宗因此需要自己的初始狀態。
"""
from __future__ import annotations

import pytest


FAKE_DRAFT_MARKER = "請人工檢視目前草稿內容"


@pytest.fixture(autouse=True)
def _runtime_env(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    # 用 sqlite（persistent）而不是 memory：正式環境走的是這條，
    # memory 會落到 bridge 模式，resume 需要另外餵 session payload，
    # 測到的就不是承辦人實際會走的路徑。
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "sqlite")
    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(tmp_path / "langgraph.sqlite"))


def test_failed_run_state_has_no_fabricated_draft():
    from backend.services.workflow_runtime import _make_runtime_initial_state

    state = _make_runtime_initial_state(
        "RUN-F1", "failed_run",
        {"failureReason": "報告格式檢查未通過。\n- 觀測時間超過 24 小時"},
    )

    assert state["draft_report"] is None
    assert state["scorecard"] is None
    assert state["human_review_required"] is True
    assert "觀測時間超過 24 小時" in state["failure_reason"]
    assert FAKE_DRAFT_MARKER not in str(state)


def test_human_review_still_gets_its_default_draft():
    """修正 failed_run 不能順手改掉一般審核路徑的既有行為。"""
    from backend.services.workflow_runtime import _make_runtime_initial_state

    state = _make_runtime_initial_state("RUN-H1", "human_review", {})

    assert state["draft_report"] is not None
    assert FAKE_DRAFT_MARKER in state["draft_report"]["body"]


def test_failed_run_keeps_supplied_draft_out_even_if_metadata_has_one():
    """就算呼叫端在 metadata 塞了草稿，failed_run 也不採用。

    `failed_run` 的定義就是「這次沒產出草稿」。若 metadata 帶了內容，
    那份內容的來歷無法由這條路徑證明（它不是 pipeline 在本次 run 產出的），
    採用它等於讓卷宗宣稱有一份不存在的報告。
    """
    from backend.services.workflow_runtime import _make_runtime_initial_state

    state = _make_runtime_initial_state(
        "RUN-F2", "failed_run",
        {"failureReason": "AI 無回應", "draftReport": {"body": "我自己貼的內容"}},
    )

    assert state["draft_report"] is None
    assert "我自己貼的內容" not in str(state)


def test_failed_run_can_start_and_be_rejected():
    """端到端：起 runtime → 停在人工節點 → 退回 → 結束。

    沒有草稿也要能送出決策，否則卷宗建了也沒用（審核 API 要求 threadId）。
    """
    from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

    started = start_workflow_run("RUN-F3", trigger_type="failed_run", session_id="HITL-F3")
    assert started["status"] in {"started", "interrupted"}

    resumed = resume_workflow_run(started["threadId"], decision="rejected")

    assert resumed["status"] == "completed"
    assert resumed["lastDecision"] == "rejected"


def test_failed_run_can_request_changes():
    from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

    started = start_workflow_run("RUN-F4", trigger_type="failed_run", session_id="HITL-F4")
    resumed = resume_workflow_run(started["threadId"], decision="changes_requested")

    assert resumed["status"] == "completed"
    assert resumed["stateSnapshot"]["human_decision"] == "changes_requested"
