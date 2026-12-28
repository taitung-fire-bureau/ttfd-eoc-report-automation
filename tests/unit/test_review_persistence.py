"""退回修正的雙帳本保存協定（需求 2，2026-09-16）。

驗的是三件事，分開驗：

1. **協定本體**：intent → ledger_written → complete，四表共用 operation_id，冪等。
2. **接線**：走正式入口 `resume_workflow_run()`，不直接呼叫 `review_persistence`
   ——階段 3 的教訓：helper 單測全綠不代表它被接上去了。
3. **失敗不被吞掉**：帳本寫不進去時 thread 標 error 並往外拋，而那一列仍然補得回來。
"""
from __future__ import annotations

import json

import pytest

from backend.services import report_store, review_persistence as rp
from backend.services.audit_ledger import LEDGER_OK, read_ledger, verify_ledger

RUN = "RUN-REQ2-001"
REASON = "柒、出動救災人員及裝備情形 的車輛數與看板不符，請回源頭訂正後重新產報"


@pytest.fixture(autouse=True)
def isolated_stores(tmp_path, monkeypatch):
    monkeypatch.setenv("EOC_SQLITE_PATH", str(tmp_path / "eoc.sqlite"))
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    # 工單 store 走同一個變數（`ticket_store._configured_store_path`）。
    # singleton 會依路徑重建，所以這裡設完就夠，不必另外 reset。
    monkeypatch.setenv("TICKET_STORE_PATH", str(tmp_path / "tickets.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "memory")
    # **刻意關掉旗標**：這些紀錄不是營運觀測資料，是案件狀態本身，
    # 掛在預設關閉的旗標後面就等於「有沒有記取決於當時旗標開了沒」。
    monkeypatch.setenv("EOC_RUN_LEDGER", "off")
    return tmp_path


def _begin(run_id=RUN, *, decision="changes_requested", reason=REASON, **kwargs):
    return rp.begin_operation(
        run_id,
        decision=decision,
        actor=kwargs.pop("actor", "chen"),
        actor_role=kwargs.pop("actor_role", "reviewer"),
        reason=reason,
        thread_id=kwargs.pop("thread_id", "TH-REQ2"),
        session_id=kwargs.pop("session_id", "SESS-REQ2"),
        runtime_before=kwargs.pop("runtime_before", "interrupted"),
        **kwargs,
    )


def _final_approval_events():
    return [
        entry["event"] for entry in read_ledger()
        if entry["event"].get("event_class") == "final_approval"
    ]


class TestProtocol:
    def test_intent_is_written_even_with_run_ledger_flag_off(self):
        op = _begin()
        assert op["state"] == rp.STATE_INTENT
        assert op["disposition"] == rp.PENDING_CORRECTION
        assert op["decision"] == "changes_requested"
        # 待補清單看得到它——這正是「按了但沒記完」與「沒按」的分界。
        assert [row["operation_id"] for row in rp.list_incomplete_operations()] == [
            op["operation_id"]
        ]

    def test_approved_is_not_handled_by_this_protocol(self):
        """核准走 approve_report 那條鏈（W0）。這裡回 None，不留下任何一列。"""
        assert _begin(decision="approved") is None
        assert rp.list_operations() == []

    def test_unknown_decision_is_not_handled(self):
        assert _begin(decision="hold-on-a-moment") is None

    def test_four_tables_share_one_operation_id(self):
        report_store.upsert_report(RUN, event="測試颱風", report_seq=2,
                                   status="awaiting_review")
        op_id = _begin()["operation_id"]
        rp.finalize_operation(
            op_id, runtime_after="completed",
            completed_at="2026-09-16T12:00:00+08:00", next_node="END",
        )

        report = report_store.get_report(RUN)
        assert report["human_decision"] == "changes_requested"
        # 業務狀態與 human_decision／status 分開存：後兩者都回答不了
        # 「這個案子還在等訂正重產」。
        assert report["disposition"] == rp.PENDING_CORRECTION
        assert report["review_operation_id"] == op_id
        assert report["status"] == "completed"

        steps = [s for s in report_store.get_steps(RUN) if s["operation_id"] == op_id]
        assert [s["step_name"] for s in steps] == ["human_review:changes_requested"]
        step_payload = steps[0]["payload"]
        step_payload = json.loads(step_payload) if isinstance(step_payload, str) else step_payload
        assert step_payload["disposition"] == rp.PENDING_CORRECTION

        actions = [a for a in report_store.get_actions(RUN) if a["operation_id"] == op_id]
        assert len(actions) == 1
        payload = actions[0]["payload"]
        payload = json.loads(payload) if isinstance(payload, str) else payload
        # 理由在 action_log 是全文（不截斷）——這是「為什麼退回」的唯一完整紀錄。
        assert payload["reason"] == REASON
        assert payload["actorRole"] == "reviewer"
        assert payload["runtimeStatusBefore"] == "interrupted"
        assert payload["runtimeStatusAfter"] == "completed"

        alarms = [a for a in report_store.get_alarms(RUN) if a["operation_id"] == op_id]
        assert len(alarms) == 1
        assert alarms[0]["alarm_type"] == rp.CORRECTION_ALARM_TYPE
        assert alarms[0]["code"] == rp.CORRECTION_ALARM_CODE
        assert alarms[0]["severity"] == "P3"
        assert rp.CORRECTION_ALARM_LABEL in alarms[0]["detail"]

        events = _final_approval_events()
        assert len(events) == 1
        assert events[0]["operationId"] == op_id
        assert events[0]["disposition"] == rp.PENDING_CORRECTION
        assert events[0]["reason"] == REASON
        assert verify_ledger(read_ledger())["status"] == LEDGER_OK

    def test_correction_alarm_does_not_touch_existing_p1_p2_alarms(self):
        """不冒用自動檢核代碼、也不清掉原有的 P1/P2。"""
        report_store.record_alarm(RUN, "a3_anomaly_auditor", "anomaly",
                                  code="E009", severity="P2", detail="累計倒退")
        op_id = _begin()["operation_id"]
        rp.finalize_operation(op_id, runtime_after="completed")

        codes = {(a["code"], a["severity"]) for a in report_store.get_alarms(RUN)}
        assert ("E009", "P2") in codes
        assert (rp.CORRECTION_ALARM_CODE, "P3") in codes

    def test_not_adopted_records_no_correction_alarm(self):
        """「不採用」沒有後續工作要做，不該產生一筆待辦提醒。"""
        op_id = _begin(decision="rejected", reason="本報整份不採用")["operation_id"]
        rp.finalize_operation(op_id, runtime_after="completed")

        assert report_store.get_report(RUN)["disposition"] == rp.NOT_ADOPTED
        assert report_store.get_alarms(RUN) == []
        # 其餘三表照記——才查得出「這一報為什麼沒有下文」。
        assert len(report_store.get_actions(RUN)) == 1
        assert len(report_store.get_steps(RUN)) == 1


class TestIdempotency:
    def test_retrying_the_same_operation_does_not_double_write(self):
        op_id = _begin()["operation_id"]
        rp.finalize_operation(op_id, runtime_after="completed")
        rp.finalize_operation(op_id, runtime_after="completed")

        assert len(report_store.get_steps(RUN)) == 1
        assert len(report_store.get_actions(RUN)) == 1
        assert len(report_store.get_alarms(RUN)) == 1
        assert len(_final_approval_events()) == 1

    def test_begin_is_idempotent_for_the_same_decision(self):
        first = _begin()
        second = _begin(operation_id=first["operation_id"])
        assert second["operation_id"] == first["operation_id"]
        assert len(rp.list_operations()) == 1

    def test_same_operation_id_with_a_different_decision_is_refused(self):
        """撞到同一個代號不代表是同一個決策——默默覆蓋會讓帳本指向錯的那一筆。"""
        op_id = _begin()["operation_id"]
        with pytest.raises(rp.ReviewOperationConflict):
            _begin(decision="rejected", reason="完全不同的決策", operation_id=op_id)

    def test_audit_refuses_when_ledger_already_has_a_different_digest(self):
        """補寫只比 idempotency key 不夠，指紋不同就必須當場失敗。"""
        op_id = _begin()["operation_id"]
        rp.record_decision_ledger(op_id, runtime_after="completed")
        # 先用同一個 key 把一筆「內容不同」的事件寫進帳本，模擬補寫時撞到舊紀錄。
        from backend.services import audit_events

        audit_events.record_final_approval(
            RUN, actor="someone-else", actor_role="admin", decision="rejected",
            operation_id=op_id, disposition=rp.NOT_ADOPTED,
            operation_digest="0" * 64, idempotency_key=f"review_op:{op_id}",
        )
        with pytest.raises(rp.ReviewOperationConflict):
            rp.append_audit_event(op_id)
        # 沒有被標成 complete——它仍然是待補的。
        assert rp.get_operation(op_id)["state"] == rp.STATE_LEDGER_WRITTEN


class TestRecovery:
    def test_audit_cannot_run_before_the_report_ledger(self):
        """稽核帳本不得宣稱一件報告帳本查不到的事。"""
        op_id = _begin()["operation_id"]
        with pytest.raises(RuntimeError, match="intent"):
            rp.append_audit_event(op_id)
        assert _final_approval_events() == []

    def test_reconcile_finishes_an_operation_stuck_at_intent(self):
        op_id = _begin()["operation_id"]
        result = rp.reconcile_operation(op_id, runtime_after="completed")

        assert result["state"] == rp.STATE_COMPLETE
        assert rp.list_incomplete_operations() == []
        assert len(report_store.get_actions(RUN)) == 1
        assert len(_final_approval_events()) == 1

    def test_reconcile_finishes_an_operation_stuck_after_the_report_ledger(self):
        op_id = _begin()["operation_id"]
        rp.record_decision_ledger(op_id, runtime_after="completed")
        assert _final_approval_events() == []

        rp.reconcile_operation(op_id)
        assert rp.get_operation(op_id)["state"] == rp.STATE_COMPLETE
        # 不重寫報告帳本那一輪（否則 alarm 會變兩筆）。
        assert len(report_store.get_alarms(RUN)) == 1
        assert len(_final_approval_events()) == 1

    def test_reconcile_cli_lists_and_completes(self, capsys):
        from backend.scripts import reconcile_review_decisions as cli

        op_id = _begin()["operation_id"]
        assert cli.main(["--list"]) == 0
        assert op_id in capsys.readouterr().out

        assert cli.main(["--operation-id", op_id, "--runtime-after", "completed"]) == 0
        assert rp.get_operation(op_id)["state"] == rp.STATE_COMPLETE
        assert cli.main(["--list"]) == 0
        assert "沒有待補" in capsys.readouterr().out

    def test_approved_report_is_frozen_against_late_correction_records(self):
        """核准後的歷史不得被事後補一筆「退回修正」改寫。"""
        report_store.upsert_report(RUN, status="completed",
                                   approved_at="2026-09-16T11:00:00+08:00")
        op_id = _begin()["operation_id"]
        with pytest.raises(ValueError, match="immutable"):
            rp.record_decision_ledger(op_id, runtime_after="completed")


class TestRuntimeWiring:
    """走正式入口。helper 綠不代表它被接上去了。"""

    @staticmethod
    def _session(run_id, *, decision="changes_requested", notes=REASON):
        return {
            "id": "SESS-WIRE-1",
            "runId": run_id,
            "draftReport": {
                "title": "災害應變中心處置報告",
                "body": "測試草稿內容",
                "sources": [],
                "generated_at": "2026-09-16T10:00:00+08:00",
            },
            "scorecard": {"overall_weighted_score": 0.81, "redo_flag": False},
            "status": "resolved",
            "metadata": {"retryCount": 1},
            "review": {
                "decision": decision,
                "notes": notes,
                "reviewedBy": {"id": "chen", "username": "chen",
                               "displayName": "陳同仁", "role": "reviewer"},
            },
        }

    def test_resume_records_the_operation_in_both_ledgers(self):
        from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

        run_id = "RUN-WIRE-CHG"
        started = start_workflow_run(run_id, trigger_type="manual")
        resume_workflow_run(
            thread_id=started["threadId"], decision="changes_requested",
            session=self._session(run_id),
        )

        ops = rp.list_operations(run_id=run_id)
        assert len(ops) == 1
        op = ops[0]
        assert op["state"] == rp.STATE_COMPLETE
        assert op["disposition"] == rp.PENDING_CORRECTION
        assert op["reason"] == REASON
        assert op["actor"] == "chen"
        assert op["actor_role"] == "reviewer"
        assert op["session_id"] == "SESS-WIRE-1"
        assert op["runtime_before"] == "started"

        assert report_store.get_report(run_id)["disposition"] == rp.PENDING_CORRECTION
        assert any(
            a["operation_id"] == op["operation_id"]
            for a in report_store.get_alarms(run_id)
        )
        events = [e for e in _final_approval_events() if e["runId"] == run_id]
        assert len(events) == 1
        assert events[0]["operationId"] == op["operation_id"]
        assert events[0]["disposition"] == rp.PENDING_CORRECTION

    def test_approved_resume_creates_no_review_operation(self):
        """核准不走本協定——不該因為需求 2 而多出一列半調子的紀錄。"""
        from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

        run_id = "RUN-WIRE-APR"
        started = start_workflow_run(run_id, trigger_type="manual")
        resume_workflow_run(
            thread_id=started["threadId"], decision="approved",
            session=self._session(run_id, decision="approved", notes="已核對看板來源列"),
        )
        assert rp.list_operations(run_id=run_id) == []
        # 但稽核事件照舊（原本那條路徑沒被改壞）。
        assert [e["decision"] for e in _final_approval_events() if e["runId"] == run_id] == [
            "approved"
        ]

    def test_report_ledger_failure_is_not_swallowed_and_stays_recoverable(self, monkeypatch):
        """帳本寫不進去 → thread 標 error 並往外拋，但那一列還在、補得回來。"""
        from backend.services import workflow_runtime

        run_id = "RUN-WIRE-FAIL"
        started = workflow_runtime.start_workflow_run(run_id, trigger_type="manual")

        real = rp.record_decision_ledger
        calls: list[str] = []

        def boom(operation_id, **kwargs):
            calls.append(operation_id)
            raise OSError("disk full")

        monkeypatch.setattr(rp, "record_decision_ledger", boom)
        with pytest.raises(OSError):
            workflow_runtime.resume_workflow_run(
                thread_id=started["threadId"], decision="changes_requested",
                session=self._session(run_id),
            )
        monkeypatch.setattr(rp, "record_decision_ledger", real)

        assert len(calls) == 1
        record = workflow_runtime.get_workflow_run(started["threadId"])
        assert record["status"] == "error"

        ops = rp.list_operations(run_id=run_id)
        assert len(ops) == 1
        assert ops[0]["state"] == rp.STATE_INTENT
        # 失敗有被記下來（不是被吞掉）；例外原文只進伺服器日誌，紀錄裡只留錯誤碼。
        assert (ops[0]["last_error"] or "").startswith("[INTERNAL_ERROR]")
        assert "disk full" not in ops[0]["last_error"]
        # 決策在工作流上已經生效（checkpoint 前進了），所以補的是帳本、不是 resume。
        assert rp.reconcile_operation(
            ops[0]["operation_id"], runtime_after="completed"
        )["state"] == rp.STATE_COMPLETE

    def test_persistent_runtime_path_records_the_same_way(self, monkeypatch, tmp_path):
        """另一條 runtime 路徑（`LANGGRAPH_CHECKPOINTER=sqlite`）也要記一樣的東西。

        兩條都要測的理由：這台機器 `.env` 沒設 `LANGGRAPH_CHECKPOINTER`，預設 `memory`
        ＝bridge，所以**上面那個測試才是現在線上那一條**；但 persistent 那條是專案
        文件宣稱的目標狀態，而且它多走了 `_safe_finalize_report`。
        只測一條就會出現「切換一個環境變數，需求 2 就不成立」。
        """
        from backend.services import ticket_store, workflow_runtime

        monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "sqlite")
        monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(tmp_path / "langgraph.sqlite"))
        monkeypatch.setenv("EOC_RUN_LEDGER", "on")

        run_id = "RUN-WIRE-PERSIST"
        started = workflow_runtime.start_workflow_run(
            run_id, trigger_type="manual",
            metadata={"draftReport": {
                "title": "災害應變中心處置報告", "body": "待人工審核草稿",
                "sources": [], "generated_at": "2026-09-16T10:00:00+08:00",
            }},
        )
        assert started["runtimeMode"] == "persistent"
        workflow_runtime.resume_workflow_run(
            thread_id=started["threadId"], decision="changes_requested",
            session=self._session(run_id),
        )

        ops = rp.list_operations(run_id=run_id)
        assert len(ops) == 1
        assert ops[0]["state"] == rp.STATE_COMPLETE
        assert report_store.get_report(run_id)["disposition"] == rp.PENDING_CORRECTION
        tickets = [
            t for t in ticket_store.get_default_store().list_tickets()
            if t.run_id == run_id
        ]
        assert len(tickets) == 1
        assert REASON in tickets[0].description

    def test_resume_opens_a_correction_ticket_with_the_reason(self):
        from backend.services import ticket_store
        from backend.services.workflow_runtime import resume_workflow_run, start_workflow_run

        run_id = "RUN-WIRE-TICKET"
        started = start_workflow_run(run_id, trigger_type="manual")
        resume_workflow_run(
            thread_id=started["threadId"], decision="changes_requested",
            session=self._session(run_id),
        )

        tickets = [
            t for t in ticket_store.get_default_store().list_tickets()
            if t.run_id == run_id
        ]
        assert len(tickets) == 1
        ticket = tickets[0]
        assert ticket.source == ticket_store.TicketSource.A6_CHANGES_REQUESTED
        assert "待訂正重產" in ticket.title
        # 修復前這張單的標題是「A6 拒絕草稿」、理由固定「（未填）」。
        assert REASON in ticket.description
        assert "（未填）" not in ticket.description
        op_id = rp.list_operations(run_id=run_id)[0]["operation_id"]
        assert op_id in ticket.description
