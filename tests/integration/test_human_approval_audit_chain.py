"""階段 6 端到端：正式產報路徑的稽核鏈涵蓋度，以及「未核可不得發布」。

這裡刻意走 `backend.scripts.run_pipeline.run_pipeline()` 這個**正式入口**
（路徑乙，依 `docs/technical/20260830_pipeline_paths_map.md` 是正式產報唯一
會跑到的路），而不是逐一呼叫 `audit_events` 的函式——要驗的是「接線有沒有真的
接上」，不是「helper 本身會不會跑」。

重活（A4 嵌入、A5 Ollama、Agent B LLM-judge）以 stub 取代，測試不需要模型也能跑。
"""
from __future__ import annotations

import pytest

import backend.scripts.run_pipeline as rp
from backend.services import audit_events, report_store
from backend.services.audit_ledger import LEDGER_OK, read_ledger, verify_ledger
from backend.services.publication_gate import evaluate_publication


@pytest.fixture(autouse=True)
def isolated_stores(tmp_path, monkeypatch):
    """帳本與報告 DB 全導 tmp——開發機的 `data/eoc.sqlite` 有真實資料，不可觸碰。"""
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    monkeypatch.setenv("EOC_SQLITE_PATH", str(tmp_path / "eoc.sqlite"))
    return tmp_path


def _minimal_data():
    return {"rainfall": [{"name": "臺東", "town": "臺東市", "hr1": "5"}]}


def _stub_stages(monkeypatch, *, gate_passed: bool, degradations=None, scorecard=None,
                 draft_body="壹、災情簡要\n無災情。"):
    """把看板/ A4 / Format Gate / A5 / Agent B 換成輕量 stub。

    `degradations` 由假 enrich 塞進 state，模擬「看板 DB 不可用改走 TSV」這類來源切換。
    """
    def _fake_enrich(state):
        if degradations:
            state["source_degradations"] = list(degradations)
        return {"sourceUsed": "db", "event": "測試颱風", "seq": 1, "warning": None}

    def _fake_a4(_state):
        return {"d_state_vector": {"rainfall": {}}, "diff_log": [],
                "evidence_chunks": [], "degradation_report": {"fallback_used": False}}

    def _fake_gate(_state):
        if gate_passed:
            return {"format_gate_passed": True, "format_gate_failures": [],
                    "format_gate_verdict": "PASS", "format_gate_violations": []}
        return {"format_gate_passed": False,
                "format_gate_failures": ["stub: 缺少壹、災情簡要"],
                "format_gate_verdict": "FAIL",
                "format_gate_violations": [
                    {"code": "E005", "severity": "P2", "description": "缺少壹、災情簡要"}]}

    def _fake_a5(_state):
        return {"draft_report": {"title": "處置報告", "body": draft_body,
                                 "sources": [], "generated_at": "2026-08-30T10:00:00+08:00"},
                "report_sources": []}

    def _fake_agent_b(_state):
        return {"scorecard": scorecard or {"overall_weighted_score": 0.9, "verdict": "PASS",
                                           "ai_quality_status": "OK", "redo_flag": False},
                "human_review_required": True}

    monkeypatch.setattr(
        "backend.services.pipeline_board_enrich.enrich_state_from_board", _fake_enrich)
    # Keep this synthetic audit-chain case independent of the live Sheet and its age.
    monkeypatch.setattr("backend.services.dispatch_sheet.enrich_dispatch", lambda *args: None)
    monkeypatch.setattr("backend.agents.a4_context_manager.a4_context_manager", _fake_a4)
    monkeypatch.setattr(
        "backend.agents.format_validation_gate.format_validation_gate", _fake_gate)
    monkeypatch.setattr(
        "backend.agents.a5_drafting_specialist.a5_drafting_specialist", _fake_a5)
    monkeypatch.setattr("backend.agents.agent_b_scorer.agent_b_scorer", _fake_agent_b)


def _classes_for(run_id):
    return {
        entry["event"]["event_class"]
        for entry in read_ledger()
        if entry["event"].get("runId") == run_id
    }


def _events(run_id, event_class):
    return [
        entry["event"] for entry in read_ledger()
        if entry["event"].get("runId") == run_id
        and entry["event"].get("event_class") == event_class
    ]


class TestLedgerCoverageFromRealPipeline:
    def test_full_run_records_source_switch_rule_block_and_ai_hint(self, monkeypatch):
        """一次完整產報要把三類「機器端」事件全部寫進防竄改帳本。

        人工端的兩類（human_modification / final_approval）發生在 A6 審核時，
        由 `tests/unit/test_workflow_runtime_audit.py` 走 `resume_workflow_run` 驗。
        """
        _stub_stages(monkeypatch, gate_passed=True, degradations=[
            {"item": "rain", "status": "fallback_used", "source_system": "WEATHER_STORE",
             "reason": "CWA API timeout"},
        ])

        result = rp.run_pipeline({"data": _minimal_data(), "reportSeq": 1,
                                  "runId": "RUN-STAGE6-FULL"})

        assert result["stoppedAt"] == "complete"
        classes = _classes_for("RUN-STAGE6-FULL")
        assert audit_events.SOURCE_SWITCH in classes
        assert audit_events.RULE_BLOCK in classes
        assert audit_events.AI_HINT in classes
        assert verify_ledger(read_ledger())["status"] == LEDGER_OK

    def test_source_switch_event_carries_the_actual_fallback_reason(self, monkeypatch):
        _stub_stages(monkeypatch, gate_passed=True, degradations=[
            {"item": "rain", "status": "fallback_used", "source_system": "WEATHER_STORE",
             "reason": "CWA API timeout"},
        ])

        rp.run_pipeline({"data": _minimal_data(), "reportSeq": 1, "runId": "RUN-STAGE6-SRC"})

        switches = _events("RUN-STAGE6-SRC", audit_events.SOURCE_SWITCH)
        assert switches and switches[0]["switches"][0]["reason"] == "CWA API timeout"

    def test_no_source_switch_event_when_all_sources_are_live(self, monkeypatch):
        """沒降級就不留「沒降級」的空事件——否則帳本數不出真的切了幾次。

        與 rule_check 的處理刻意相反：來源切換沒發生就是沒發生，沒有「切換規則有沒有
        跑」這回事；固定規則則有「跑了但沒攔到」與「根本沒跑」之分，必須留痕。
        """
        _stub_stages(monkeypatch, gate_passed=True, degradations=None)

        rp.run_pipeline({"data": _minimal_data(), "reportSeq": 1, "runId": "RUN-STAGE6-LIVE"})

        classes = _classes_for("RUN-STAGE6-LIVE")
        assert audit_events.SOURCE_SWITCH not in classes
        # 但固定規則的執行紀錄仍在。
        assert audit_events.RULE_BLOCK in classes

    def test_every_fixed_rule_stage_leaves_an_execution_record(self, monkeypatch):
        """四道固定規則各留一筆——沒有這個，帳本分不出「規則通過」與「規則沒跑」。"""
        _stub_stages(monkeypatch, gate_passed=True)

        rp.run_pipeline({"data": _minimal_data(), "reportSeq": 1, "runId": "RUN-STAGE6-STAGES"})

        stages = {event["stage"] for event in _events("RUN-STAGE6-STAGES", audit_events.RULE_BLOCK)}
        assert stages == {"A3 異常稽核", "Format Gate", "數值來源檢核", "跨報數值檢核"}

    def test_format_gate_block_is_recorded_with_blocked_true(self, monkeypatch):
        _stub_stages(monkeypatch, gate_passed=False)

        result = rp.run_pipeline({"data": _minimal_data(), "reportSeq": 1,
                                  "runId": "RUN-STAGE6-GATE"})

        assert result["stoppedAt"] == "format_gate"
        blocks = _events("RUN-STAGE6-GATE", audit_events.RULE_BLOCK)
        gate_blocks = [b for b in blocks if b["stage"] == "Format Gate"]
        assert gate_blocks and gate_blocks[0]["blocked"] is True

    def test_ai_unavailable_is_recorded_as_not_assessed_not_as_failure(self, monkeypatch):
        """DEVLOG-060 的核心區別必須留在帳本裡：AI 停擺 ≠ 品質不合格。"""
        _stub_stages(monkeypatch, gate_passed=True, scorecard={
            "overall_weighted_score": None, "verdict": "NOT_ASSESSED",
            "ai_quality_status": "AI_QUALITY_UNAVAILABLE", "redo_flag": False,
        })

        rp.run_pipeline({"data": _minimal_data(), "reportSeq": 1, "runId": "RUN-STAGE6-AI"})

        hints = _events("RUN-STAGE6-AI", audit_events.AI_HINT)
        assert hints and hints[0]["aiQualityStatus"] == "AI_QUALITY_UNAVAILABLE"
        assert hints[0]["verdict"] == "NOT_ASSESSED"


class TestNoAutoPublishWithoutHumanApproval:
    def test_freshly_generated_report_is_never_publishable(self, monkeypatch, tmp_path):
        """AI 剛產完的報告 = 草稿。就算數值檢核全過，也不得成為正式發布版本。

        這是階段 6 要求 1／2／7 在程式裡的驗收點：產報流程本身**不會**把任何一報
        推進到可發布狀態，只有人工核可那一步會。
        """
        _stub_stages(monkeypatch, gate_passed=True)
        db_path = tmp_path / "eoc.sqlite"

        rp.run_pipeline({"data": _minimal_data(), "reportSeq": 1, "runId": "RUN-STAGE6-DRAFT"})

        report = report_store.get_report("RUN-STAGE6-DRAFT", db_path=db_path)
        assert report is not None, "產報流程應在帳本留下這一報"
        assert report["status"] == "awaiting_review"
        assert report["approved_at"] in (None, "")

        verdict = evaluate_publication("RUN-STAGE6-DRAFT", db_path=db_path)
        assert verdict["publishable"] is False
        assert verdict["reasonCode"] in {"NOT_APPROVED", "VALIDATION_NOT_PASSED",
                                         "PUBLICATION_BLOCKED"}

    def test_report_becomes_publishable_only_after_approve_report(self, monkeypatch, tmp_path):
        _stub_stages(monkeypatch, gate_passed=True)
        db_path = tmp_path / "eoc.sqlite"
        rp.run_pipeline({"data": _minimal_data(), "reportSeq": 1, "runId": "RUN-STAGE6-APPR"})

        before = evaluate_publication("RUN-STAGE6-APPR", db_path=db_path)
        assert before["reasonCode"] == "NOT_APPROVED", (
            "乾淨草稿應只卡在『未核可』這一條，不該卡在數值檢核"
        )

        # code review H-01：核可必須綁定「被核可的那一份內容」。沒帶 content 的核可
        # 仍然不可發布——那是刻意的 fail-closed，不是遺漏。
        report_store.approve_report("RUN-STAGE6-APPR", actor="reviewer1", db_path=db_path)
        assert evaluate_publication("RUN-STAGE6-APPR", db_path=db_path)["reasonCode"] == (
            "NO_APPROVED_ARTIFACT"
        )

        # 同一報不可重複核可（帳本凍結），所以另跑一份帶內容的核可來驗證放行條件。
        # 階段 7 P0-A：核可的必須是 pipeline **真正產出**的那一份，不能是這裡隨手
        # 寫的字串——舊版就是隨手寫的，等於把「核可對象可被冒充」測成了預期行為。
        second = rp.run_pipeline(
            {"data": _minimal_data(), "reportSeq": 1, "runId": "RUN-STAGE6-APPR2"}
        )
        report_store.approve_report(
            "RUN-STAGE6-APPR2", actor="reviewer1",
            content=second["draftReport"]["body"], db_path=db_path,
        )

        assert evaluate_publication("RUN-STAGE6-APPR2", db_path=db_path)["publishable"] is True

    def test_approval_is_refused_when_the_draft_contains_an_unsourced_number(
        self, monkeypatch, tmp_path,
    ):
        """草稿裡有找不到來源的業務數字 → NV-S001 判 P2 → 禁止發布，且核可本身就被擋。

        這一條是「不能靠先核可再說把不合格的報告推成可發布」的端到端驗收：
        阻擋來自產報流程寫進帳本的 `publication_blocked`，不是 UI 的 if。
        """
        _stub_stages(monkeypatch, gate_passed=True,
                     draft_body="壹、災情簡要\n本鄉撤離 999 人。")
        db_path = tmp_path / "eoc.sqlite"

        result = rp.run_pipeline({"data": _minimal_data(), "reportSeq": 1,
                                  "runId": "RUN-STAGE6-BLOCK"})

        assert result["publicationAllowed"] is False
        report = report_store.get_report("RUN-STAGE6-BLOCK", db_path=db_path)
        assert report["validation_status"] == "blocked"
        assert report["publication_blocked"] == 1

        with pytest.raises(ValueError, match="publication is blocked"):
            report_store.approve_report("RUN-STAGE6-BLOCK", actor="reviewer1", db_path=db_path)
        assert evaluate_publication("RUN-STAGE6-BLOCK", db_path=db_path)["publishable"] is False

    def test_blocked_run_still_records_the_interception_in_the_ledger(
        self, monkeypatch, tmp_path,
    ):
        """被擋下來的那一報，攔截事實必須留在防竄改帳本裡（要求 8「規則攔截」）。"""
        _stub_stages(monkeypatch, gate_passed=True,
                     draft_body="壹、災情簡要\n本鄉撤離 999 人。")

        rp.run_pipeline({"data": _minimal_data(), "reportSeq": 1, "runId": "RUN-STAGE6-BLKLOG"})

        blocks = [
            event for event in _events("RUN-STAGE6-BLKLOG", audit_events.RULE_BLOCK)
            if event["blocked"] is True
        ]
        assert blocks, "被擋下的報告必須在帳本留下 blocked=True 的攔截紀錄"
        assert {"數值來源檢核", "跨報數值檢核"} & {event["stage"] for event in blocks}
