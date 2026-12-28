"""A6 resume 的稽核鏈接線（階段 6）。

重點是「**呼叫端有沒有真的呼叫**」——階段 3 的外部程式審查教訓：把功能抽成 helper
再單測 helper 本體，只完成一半；helper 沒被接上去的話，測試照樣全綠而功能是死的。
所以本檔一律走 `resume_workflow_run()` 這個正式入口，不直接呼叫 `audit_events`。
"""
from __future__ import annotations

import json

import pytest

from backend.services.audit_ledger import LEDGER_OK, read_ledger, verify_ledger


@pytest.fixture(autouse=True)
def isolated_stores(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")
    return tmp_path


def _session(run_id="RUN-AUDIT-001", *, decision="approved", notes="已核對看板來源列",
             role="reviewer", user_id="chen"):
    return {
        "runId": run_id,
        "draftReport": {
            "title": "災害應變中心處置報告",
            "body": "測試草稿內容",
            "sources": [],
            "generated_at": "2026-08-30T10:00:00+08:00",
        },
        "scorecard": {"overall_weighted_score": 0.81, "redo_flag": False},
        "status": "resolved",
        "metadata": {"retryCount": 1},
        "review": {
            "decision": decision,
            "notes": notes,
            "reviewedBy": {"id": user_id, "username": user_id,
                           "displayName": "陳同仁", "role": role},
        },
    }


def _events(event_class):
    return [
        entry["event"] for entry in read_ledger()
        if entry["event"].get("event_class") == event_class
    ]


class TestFinalApprovalEvent:
    def test_approval_records_actor_role_reason_and_status_transition(self):
        from backend.services import audit_events
        from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

        started = start_workflow_run("RUN-AUDIT-001", trigger_type="manual")
        resume_workflow_run(
            thread_id=started["threadId"], decision="approved",
            session=_session(),
        )

        approvals = _events(audit_events.FINAL_APPROVAL)
        assert len(approvals) == 1
        event = approvals[0]
        assert event["runId"] == "RUN-AUDIT-001"
        assert event["actor"] == "chen"
        # 這四項在階段 6 之前完全不存在於帳本——要求 4 點名的欄位。
        assert event["actorRole"] == "reviewer"
        assert event["reason"] == "已核對看板來源列"
        assert event["beforeStatus"] == "started"
        assert event["afterStatus"] == "completed"

    def test_rejection_and_changes_requested_are_distinguishable_in_ledger(self):
        from backend.services import audit_events
        from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

        rejected = start_workflow_run("RUN-AUDIT-REJ", trigger_type="manual")
        resume_workflow_run(
            thread_id=rejected["threadId"], decision="rejected",
            session=_session("RUN-AUDIT-REJ", decision="rejected", notes="資料明顯有誤"),
        )
        changes = start_workflow_run("RUN-AUDIT-CHG", trigger_type="manual")
        resume_workflow_run(
            thread_id=changes["threadId"], decision="changes_requested",
            session=_session("RUN-AUDIT-CHG", decision="changes_requested",
                             notes="請補第捌章收容人數"),
        )

        decisions = {event["runId"]: event["decision"]
                     for event in _events(audit_events.FINAL_APPROVAL)}
        assert decisions["RUN-AUDIT-REJ"] == "rejected"
        assert decisions["RUN-AUDIT-CHG"] == "changes_requested"

    def test_admin_role_is_recorded_as_admin_not_defaulted(self):
        from backend.services import audit_events
        from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

        started = start_workflow_run("RUN-AUDIT-ADMIN", trigger_type="manual")
        resume_workflow_run(
            thread_id=started["threadId"], decision="approved",
            session=_session("RUN-AUDIT-ADMIN", role="admin", user_id="boss"),
        )

        assert _events(audit_events.FINAL_APPROVAL)[0]["actorRole"] == "admin"

    def test_missing_reviewer_metadata_does_not_silently_invent_one(self):
        """session 沒有 review 區塊時（例如 CLI 直接呼叫），帳本不應憑空產生角色。"""
        from backend.services import audit_events
        from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

        started = start_workflow_run("RUN-AUDIT-NOREV", trigger_type="manual")
        session = _session("RUN-AUDIT-NOREV")
        session["review"] = None
        resume_workflow_run(
            thread_id=started["threadId"], decision="approved", session=session,
        )

        event = _events(audit_events.FINAL_APPROVAL)[0]
        assert "actorRole" not in event
        assert "reason" not in event


class TestHumanModificationEvent:
    def test_modification_records_fingerprint_and_lengths(self):
        from backend.services import audit_events
        from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

        started = start_workflow_run("RUN-AUDIT-MOD", trigger_type="manual")
        resume_workflow_run(
            thread_id=started["threadId"], decision="modified",
            modified_report="承辦人修正後的草稿",
            session=_session("RUN-AUDIT-MOD", decision="modified", notes="補上撤離人數"),
        )

        mods = _events(audit_events.HUMAN_MODIFICATION)
        assert len(mods) == 1
        assert mods[0]["modifiedReportSha"]
        assert mods[0]["modifiedLen"] == len("承辦人修正後的草稿")
        assert mods[0]["reason"] == "補上撤離人數"
        # 全文不落帳本
        assert "承辦人修正後的草稿" not in json.dumps(read_ledger(), ensure_ascii=False)

    def test_no_modification_event_when_report_unchanged(self):
        from backend.services import audit_events
        from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

        started = start_workflow_run("RUN-AUDIT-NOMOD", trigger_type="manual")
        resume_workflow_run(
            thread_id=started["threadId"], decision="approved",
            session=_session("RUN-AUDIT-NOMOD"),
        )

        assert _events(audit_events.HUMAN_MODIFICATION) == []


class TestAuditFailureIsFailClosed:
    def test_ledger_write_failure_marks_thread_error_and_raises(self, monkeypatch):
        """稽核鏈斷掉時，決策不可以看起來成功。

        thread 被標成 error → 依既有保護不可再 resume，逼出人工介入；而
        `review.js` 的 `approve_report` 排在 resume 成功之後，所以這一報也不會
        被標成已核准、不會變成可發布版本。
        """
        from backend.services import audit_events
        from backend.services.workflow_runtime import (
            get_workflow_run,
            resume_workflow_run,
            start_workflow_run,
        )

        started = start_workflow_run("RUN-AUDIT-FAIL", trigger_type="manual")

        def boom(*_args, **_kwargs):
            raise OSError("audit disk full")

        monkeypatch.setattr(audit_events, "record_final_approval", boom)

        with pytest.raises(OSError, match="audit disk full"):
            resume_workflow_run(
                thread_id=started["threadId"], decision="approved",
                session=_session("RUN-AUDIT-FAIL"),
            )

        record = get_workflow_run(started["threadId"])
        assert record["status"] == "error"
        assert record["lastRuntimeError"].startswith("[INTERNAL_ERROR]")
        assert "audit disk full" not in record["lastRuntimeError"]

        with pytest.raises(RuntimeError, match="error state"):
            resume_workflow_run(
                thread_id=started["threadId"], decision="approved",
                session=_session("RUN-AUDIT-FAIL"),
            )


class TestChainIntegrity:
    def test_chain_still_verifies_after_a_full_review_cycle(self):
        from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

        started = start_workflow_run("RUN-AUDIT-CHAIN", trigger_type="manual")
        resume_workflow_run(
            thread_id=started["threadId"], decision="approved",
            session=_session("RUN-AUDIT-CHAIN"),
        )

        assert verify_ledger(read_ledger())["status"] == LEDGER_OK
