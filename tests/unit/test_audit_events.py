"""稽核事件（階段 6）：五類必記事件、strict/best-effort 分流、涵蓋度計算。

一律把帳本導向 tmp 檔（`AUDIT_LEDGER_STORE_PATH`），不碰 `data/audit-ledger.json`。
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from backend.services import audit_events
from backend.services.audit_ledger import LEDGER_OK, read_ledger, verify_ledger


@pytest.fixture(autouse=True)
def tmp_ledger(tmp_path, monkeypatch):
    path = tmp_path / "audit-ledger.json"
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(path))
    return path


def _classes():
    return [entry["event"]["event_class"] for entry in read_ledger()]


class TestObservationalEvents:
    def test_source_switch_records_each_degradation(self):
        audit_events.record_source_switch("RUN-1", [
            {"item": "rain", "status": "fallback_used", "source_system": "WEATHER_STORE",
             "reason": "CWA API timeout", "observation_time": "2026-08-30T09:00:00+08:00"},
        ])

        ledger = read_ledger()
        assert len(ledger) == 1
        event = ledger[0]["event"]
        assert event["event_class"] == audit_events.SOURCE_SWITCH
        assert event["runId"] == "RUN-1"
        assert event["switchCount"] == 1
        assert event["switches"][0]["sourceSystem"] == "WEATHER_STORE"
        assert event["switches"][0]["reason"] == "CWA API timeout"

    def test_source_switch_with_no_degradation_writes_nothing(self):
        """沒切換就不該留一筆「沒切換」——帳本要能直接數出真的切了幾次。"""
        assert audit_events.record_source_switch("RUN-1", []) is None
        assert read_ledger() == []

    def test_rule_block_records_blocked_flag_and_violations(self):
        audit_events.record_rule_check("RUN-1", "Format Gate", [
            {"code": "E005", "severity": "P2", "description": "缺少壹、災情簡要"},
        ], blocked=True)

        event = read_ledger()[0]["event"]
        assert event["event_class"] == audit_events.RULE_BLOCK
        assert event["stage"] == "Format Gate"
        assert event["blocked"] is True
        assert event["violations"][0]["code"] == "E005"

    def test_rule_block_records_when_blocked_even_without_structured_errors(self):
        """`format_gate_failures` 可能是字串清單，正規化後為空——但「擋住了」這件事
        本身必須留痕，否則帳本會漏掉真正的攔截。"""
        audit_events.record_rule_check("RUN-1", "Format Gate", ["缺章節"], blocked=True)

        event = read_ledger()[0]["event"]
        assert event["blocked"] is True
        assert event["violationCount"] == 0

    def test_rule_check_records_even_when_nothing_was_blocked(self):
        """「跑了但沒攔到」也要留一筆——否則帳本分不出「規則通過」與「規則沒跑」。"""
        audit_events.record_rule_check("RUN-1", "A3 異常稽核", [], blocked=False)

        event = read_ledger()[0]["event"]
        assert event["event_class"] == audit_events.RULE_BLOCK
        assert event["stage"] == "A3 異常稽核"
        assert event["blocked"] is False
        assert event["violationCount"] == 0

    def test_rule_block_records_warnings_that_do_not_block(self):
        """P3 警告會進 errors 但不擋人；帳本要能分辨『記了但沒擋』。"""
        audit_events.record_rule_check("RUN-1", "A3 異常稽核", [
            {"code": "E012", "severity": "P3", "description": "已自動切換備援"},
        ], blocked=False)

        event = read_ledger()[0]["event"]
        assert event["blocked"] is False
        assert event["violationCount"] == 1

    def test_ai_hint_records_unavailable_status(self):
        """DEVLOG-060：AI 停擺 ≠ 品質不合格，帳本必須留得下這個差別。"""
        audit_events.record_ai_hint("RUN-1", {
            "ai_quality_status": "AI_QUALITY_UNAVAILABLE",
            "verdict": "NOT_ASSESSED",
            "overall_weighted_score": None,
            "rule_violations": [{"id": "R1"}],
        })

        event = read_ledger()[0]["event"]
        assert event["event_class"] == audit_events.AI_HINT
        assert event["aiQualityStatus"] == "AI_QUALITY_UNAVAILABLE"
        assert event["verdict"] == "NOT_ASSESSED"
        assert "overallScore" not in event  # None 不落欄位，避免被讀成 0 分
        assert event["ruleViolationCount"] == 1

    def test_ai_hint_records_normal_scorecard(self):
        audit_events.record_ai_hint("RUN-1", {
            "ai_quality_status": "OK", "verdict": "PASS", "overall_weighted_score": 0.91,
        })

        event = read_ledger()[0]["event"]
        assert event["overallScore"] == 0.91


class TestObservationalFailuresDoNotBlock:
    def test_ledger_failure_is_logged_and_swallowed(self, monkeypatch, caplog):
        def boom(_event, *_args, **_kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(audit_events, "record_event", boom)

        with caplog.at_level("ERROR"):
            result = audit_events.record_ai_hint("RUN-1", {"verdict": "PASS"})

        assert result is None
        # 靜默降級是本專案一再踩到的坑：必須是 error 級別、不是 warning。
        assert any(rec.levelname == "ERROR" for rec in caplog.records)
        assert "稽核鏈此筆缺漏" in caplog.text


class TestDecisiveEvents:
    def test_final_approval_records_actor_role_reason_and_status_transition(self):
        audit_events.record_final_approval(
            "RUN-1", actor="chen", actor_role="reviewer", decision="approved",
            thread_id="TH-1", reason="已核對看板來源列",
            before_status="interrupted", after_status="completed",
        )

        event = read_ledger()[0]["event"]
        assert event["event_class"] == audit_events.FINAL_APPROVAL
        assert (event["actor"], event["actorRole"]) == ("chen", "reviewer")
        assert event["decision"] == "approved"
        assert event["reason"] == "已核對看板來源列"
        assert (event["beforeStatus"], event["afterStatus"]) == ("interrupted", "completed")

    def test_human_modification_records_fingerprint_not_content(self):
        audit_events.record_human_modification(
            "RUN-1", actor="chen", actor_role="reviewer",
            modified_sha="abc123", original_len=100, modified_len=120,
            reason="補上撤離人數",
        )

        raw = json.dumps(read_ledger(), ensure_ascii=False)
        event = read_ledger()[0]["event"]
        assert event["event_class"] == audit_events.HUMAN_MODIFICATION
        assert event["modifiedReportSha"] == "abc123"
        assert (event["originalLen"], event["modifiedLen"]) == (100, 120)
        # 帳本不存報告全文（隱私 + 檔案大小）
        assert "body" not in raw

    def test_decisive_event_failure_raises_instead_of_swallowing(self, monkeypatch):
        """簽了字卻沒留痕，比動作失敗危險——這類事件必須 raise。"""
        def boom(_event, *_args, **_kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(audit_events, "record_event", boom)

        with pytest.raises(OSError):
            audit_events.record_final_approval(
                "RUN-1", actor="chen", actor_role="reviewer", decision="approved",
            )
        with pytest.raises(OSError):
            audit_events.record_publication(
                "RUN-1", actor="chen", actor_role="reviewer", artifact="docx",
            )
        with pytest.raises(OSError):
            audit_events.record_human_modification(
                "RUN-1", actor="chen", actor_role="reviewer", modified_sha="x",
            )

    def test_publication_event_records_artifact(self):
        audit_events.record_publication(
            "RUN-1", actor="chen", actor_role="admin",
            artifact="docx", artifact_path="C:/out/report.docx",
        )

        event = read_ledger()[0]["event"]
        assert event["event_class"] == audit_events.PUBLICATION
        assert event["artifact"] == "docx"


class TestCoverageAndChainIntegrity:
    def _write_all_five(self, run_id="RUN-1"):
        audit_events.record_source_switch(run_id, [{"item": "rain", "status": "fallback_used"}])
        audit_events.record_rule_check(run_id, "Format Gate", [{"code": "E005"}], blocked=True)
        audit_events.record_ai_hint(run_id, {"verdict": "PASS"})
        audit_events.record_human_modification(run_id, actor="a", actor_role="reviewer",
                                               modified_sha="x")
        audit_events.record_final_approval(run_id, actor="a", actor_role="reviewer",
                                           decision="approved")

    def test_all_required_classes_present_and_chain_verifies(self):
        self._write_all_five()

        summary = audit_events.summarize_coverage(read_ledger(), run_id="RUN-1")
        assert summary["complete"] is True
        assert summary["missing"] == []
        assert set(_classes()) >= audit_events.REQUIRED_EVENT_CLASSES
        # 稽核帳本的意義在於防竄改，補了事件後鏈仍須完好。
        assert verify_ledger(read_ledger())["status"] == LEDGER_OK

    def test_coverage_reports_missing_classes(self):
        audit_events.record_ai_hint("RUN-1", {"verdict": "PASS"})

        summary = audit_events.summarize_coverage(read_ledger(), run_id="RUN-1")
        assert summary["complete"] is False
        assert audit_events.SOURCE_SWITCH in summary["missing"]
        assert audit_events.FINAL_APPROVAL in summary["missing"]

    def test_coverage_is_scoped_per_run(self):
        self._write_all_five("RUN-1")
        audit_events.record_ai_hint("RUN-2", {"verdict": "PASS"})

        assert audit_events.summarize_coverage(read_ledger(), run_id="RUN-1")["complete"] is True
        assert audit_events.summarize_coverage(read_ledger(), run_id="RUN-2")["complete"] is False

    def test_tampering_with_an_event_breaks_the_chain(self, tmp_ledger):
        """帳本已改存 sqlite（階段 7 P0-D）；連 append-only trigger 都拔掉也要抓得到。"""
        self._write_all_five()
        db_path = tmp_ledger.with_suffix(".sqlite")

        with sqlite3.connect(str(db_path)) as conn:
            conn.execute("DROP TRIGGER audit_ledger_no_update")
            row = conn.execute(
                "SELECT seq, event FROM audit_ledger ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            event = json.loads(row[1])
            event["decision"] = "rejected"  # 把「核可」改寫成「退回」
            conn.execute(
                "UPDATE audit_ledger SET event = ? WHERE seq = ?",
                (json.dumps(event, ensure_ascii=False, sort_keys=True), row[0]),
            )
            conn.commit()

        assert verify_ledger(read_ledger())["status"] != LEDGER_OK
