from unittest.mock import patch


def _make_state():
    return {
        "run_id": "RUN-TEST-A6",
        "draft_report": {
            "title": "災害應變中心處置報告",
            "body": "原始草稿內容",
            "sources": [],
            "generated_at": "2026-04-14T10:00:00+08:00",
        },
        "scorecard": {"overall_weighted_score": 0.72, "redo_flag": False},
        "retry_count": 3,
        "human_review_required": True,
    }


class TestA6HumanCoordinator:

    def test_interrupt_payload_uses_readable_message(self):
        from backend.agents.a6_human_coordinator import (
            HUMAN_REVIEW_MESSAGE,
            a6_human_coordinator,
        )

        with patch(
            "backend.agents.a6_human_coordinator.interrupt",
            return_value="approved",
        ) as mock_interrupt:
            a6_human_coordinator(_make_state())

        payload = mock_interrupt.call_args.args[0]
        assert payload["message"] == HUMAN_REVIEW_MESSAGE

    def test_approved_decision_clears_human_review(self):
        from backend.agents.a6_human_coordinator import a6_human_coordinator

        with patch("backend.agents.a6_human_coordinator.interrupt", return_value="approved"):
            result = a6_human_coordinator(_make_state())

        assert result["human_review_required"] is False
        assert result["human_decision"] == "approved"

    def test_rejected_decision_clears_human_review(self):
        from backend.agents.a6_human_coordinator import a6_human_coordinator

        with patch("backend.agents.a6_human_coordinator.interrupt", return_value="rejected"):
            result = a6_human_coordinator(_make_state())

        assert result["human_review_required"] is False
        assert result["human_decision"] == "rejected"

    def test_modified_decision_updates_report_body(self):
        from backend.agents.a6_human_coordinator import a6_human_coordinator

        with patch(
            "backend.agents.a6_human_coordinator.interrupt",
            return_value={"decision": "modified", "modified_report": "人工修正後的草稿"},
        ):
            result = a6_human_coordinator(_make_state())

        assert result["human_review_required"] is False
        assert result["human_decision"] == "modified"
        assert result["human_modified_report"] == "人工修正後的草稿"
        assert result["draft_report"]["body"] == "人工修正後的草稿"

    def test_modified_decision_is_rejected_when_numeric_validation_present(self):
        """DEVLOG-061 階段 5 驗收（2026-08-30）：`dashboard/pages/api/hitl/review.js`
        擋 modified 只在走 Node API 時生效——直接呼叫本函式（例如
        `backend/scripts/workflow_resume.py`）會繞過去。這裡驗證 Python 層獨立擋下，
        不覆寫 draft_report.body，且拋出的錯誤訊息與 Node 端一致。
        """
        import pytest
        from backend.services.decision_service import apply_human_decision

        state = _make_state()
        state["numeric_validation"] = {"publicationAllowed": True, "status": "passed"}
        original_body = state["draft_report"]["body"]

        with pytest.raises(ValueError, match="人工修改會使報告座標與來源快照失效"):
            apply_human_decision(
                state, {"decision": "modified", "modified_report": "偷偷改掉的內容"})

        assert state["draft_report"]["body"] == original_body, \
            "擋下 modified 之後，原始 state 的草稿內容不得被覆寫"

    def test_modified_decision_is_rejected_when_value_provenance_summary_present(self):
        """同上，但用 `value_provenance_summary`（value_source_gate 的輸出鍵）觸發，
        因為兩個鍵名任一存在都代表本報已跑過階段 5 的數值檢核。
        """
        import pytest
        from backend.services.decision_service import apply_human_decision

        state = _make_state()
        state["value_provenance_summary"] = {"status": "ok", "unsourced_count": 0}

        with pytest.raises(ValueError, match="人工修改會使報告座標與來源快照失效"):
            apply_human_decision(
                state, {"decision": "modified", "modified_report": "偷偷改掉的內容"})

    def test_modified_decision_still_works_without_numeric_validation(self):
        """回歸保護：沒有階段 5 檢核紀錄的舊 state（或本來就沒有數值可驗的報告），
        modified 決策仍要能正常套用——不能因為這次的守門變成一律擋死。
        """
        from backend.services.decision_service import apply_human_decision

        state = _make_state()
        result = apply_human_decision(
            state, {"decision": "modified", "modified_report": "人工修正後的草稿"})

        assert result["human_decision"] == "modified"
        assert result["draft_report"]["body"] == "人工修正後的草稿"

    def test_build_human_review_payload_carries_source_conflicts(self):
        """E008：payload 透傳衝突清單；高敏感任一筆 → high_sensitivity_pending=True。"""
        from backend.services.decision_service import build_human_review_payload

        state = _make_state()
        state["source_conflicts"] = [{
            "topic": "evacuation", "label": "撤離",
            "structured_value": 969, "freetext_value": 2763,
            "requires_human_review": True, "severity": "P2",
        }]
        payload = build_human_review_payload(state)
        assert payload["source_conflicts"] == state["source_conflicts"]
        assert payload["high_sensitivity_pending"] is True

        payload_empty = build_human_review_payload(_make_state())
        assert payload_empty["source_conflicts"] == []
        assert payload_empty["high_sensitivity_pending"] is False

    def test_changes_requested_ends_review_without_touching_draft(self):
        """階段 6 新增的第四個動作：「要求修正」。

        與 `rejected` 的差別在帳本語意（待訂正重產 vs 整份不採用）；與 `modified`
        的差別在**不會動到草稿本文**——階段 5 已禁止人工改內容，這個動作正是給
        「請回來源訂正後重產」用的那一格。
        """
        from backend.agents.a6_human_coordinator import a6_human_coordinator

        with patch(
            "backend.agents.a6_human_coordinator.interrupt",
            return_value={"decision": "changes_requested"},
        ):
            result = a6_human_coordinator(_make_state())

        assert result["human_review_required"] is False
        assert result["human_decision"] == "changes_requested"
        assert "draft_report" not in result
        assert "human_modified_report" not in result

    def test_changes_requested_is_not_confused_with_pending(self):
        """回歸守門：若 `changes_requested` 沒被實作，會落到 unknown 分支變成
        `pending` 且 `human_review_required=True`，工作流會卡在 A6 永遠不結束。"""
        from backend.agents.a6_human_coordinator import apply_human_decision

        result = apply_human_decision(_make_state(), "changes_requested")

        assert result["human_decision"] == "changes_requested"
        assert result["human_review_required"] is False

    def test_changes_requested_opens_a_correction_ticket_not_a_reject_ticket(self):
        """需求 2：退回修正開的是「待訂正重產」，不是借用「A6 拒絕草稿」那張單。

        改這條測試的理由：它原本斷言 `create_ticket_from_a6_reject` 被呼叫——
        也就是把「退回修正被記成拒絕、理由永遠是（未填）」這個缺陷**斷言成正確行為**。
        """
        from backend.agents.a6_human_coordinator import apply_human_decision

        with patch(
            "backend.services.ticket_store.create_ticket_from_a6_changes_requested"
        ) as mock_correction, patch(
            "backend.services.ticket_store.create_ticket_from_a6_reject"
        ) as mock_reject:
            apply_human_decision(_make_state(), "changes_requested", reviewer_id="chen")

        mock_correction.assert_called_once()
        mock_reject.assert_not_called()

    def test_changes_requested_ticket_carries_reason_and_operation_id(self):
        """理由與操作 ID 要真的走到工單上——不是只在 session JSON 裡。"""
        from backend.agents.a6_human_coordinator import apply_human_decision

        with patch(
            "backend.services.ticket_store.create_ticket_from_a6_changes_requested"
        ) as mock_correction:
            apply_human_decision(
                _make_state(),
                {
                    "decision": "changes_requested",
                    "reviewer_id": "chen",
                    "reason": "柒章出動人車與看板不符，請回源頭訂正",
                    "operation_id": "OP-20260916120000-ABCDEF",
                },
            )

        kwargs = mock_correction.call_args.kwargs
        assert kwargs["reason"] == "柒章出動人車與看板不符，請回源頭訂正"
        assert kwargs["operation_id"] == "OP-20260916120000-ABCDEF"
        assert kwargs["reviewer_id"] == "chen"

    def test_unknown_decision_keeps_review_pending(self):
        from backend.agents.a6_human_coordinator import a6_human_coordinator

        with patch(
            "backend.agents.a6_human_coordinator.interrupt",
            return_value={"decision": "hold"},
        ):
            result = a6_human_coordinator(_make_state())

        assert result["human_review_required"] is True
        assert result["human_decision"] == "pending"

    def test_apply_human_decision_can_be_reused_by_bridge(self):
        from backend.agents.a6_human_coordinator import apply_human_decision

        result = apply_human_decision(
            _make_state(),
            {"decision": "modified", "modified_report": "橋接器修正版"},
        )

        assert result["human_decision"] == "modified"
        assert result["draft_report"]["body"] == "橋接器修正版"
