"""report_store（報告帳本：每報 / 每步驟 / log）單元測試。"""
from __future__ import annotations

import threading

import pytest

from backend.services import report_store


@pytest.fixture()
def db_path(tmp_path):
    return tmp_path / "eoc_test.sqlite"


def test_upsert_report_insert_then_partial_update(db_path):
    report_store.upsert_report(
        "RUN-1", event="山陀兒", report_seq=21, status="running", db_path=db_path
    )
    rec = report_store.get_report("RUN-1", db_path=db_path)
    assert rec["event"] == "山陀兒"
    assert rec["report_seq"] == 21
    assert rec["status"] == "running"
    assert rec["overall_score"] is None

    # 第二次只更新結束欄位；未傳的 event/report_seq 應沿用（COALESCE）。
    report_store.upsert_report(
        "RUN-1",
        status="completed",
        overall_score=0.83,
        verdict="PASS",
        human_decision="approved",
        completed_at="2026-06-22T15:00:00+08:00",
        db_path=db_path,
    )
    rec = report_store.get_report("RUN-1", db_path=db_path)
    assert rec["event"] == "山陀兒"          # 沿用
    assert rec["report_seq"] == 21            # 沿用
    assert rec["status"] == "completed"       # 覆蓋
    assert rec["overall_score"] == 0.83
    assert rec["verdict"] == "PASS"
    assert rec["human_decision"] == "approved"
    assert rec["completed_at"] == "2026-06-22T15:00:00+08:00"


def test_record_step_autoseq_and_order(db_path):
    report_store.upsert_report("RUN-2", event="山陀兒", db_path=db_path)
    for name in ["a1_cwa_agent", "a2_fire_dept_scraper", "a3_anomaly_auditor"]:
        report_store.record_step("RUN-2", name, db_path=db_path)
    report_store.record_step("RUN-2", "hard_gate", error_code="E001", db_path=db_path)

    steps = report_store.get_steps("RUN-2", db_path=db_path)
    assert [s["seq_no"] for s in steps] == [1, 2, 3, 4]
    assert [s["step_name"] for s in steps] == [
        "a1_cwa_agent", "a2_fire_dept_scraper", "a3_anomaly_auditor", "hard_gate",
    ]
    assert steps[-1]["error_code"] == "E001"


def test_append_and_get_actions(db_path):
    report_store.append_action(
        "approve_report", username="reviewer1", run_id="RUN-3",
        payload={"note": "ok"}, db_path=db_path,
    )
    report_store.append_action(
        "edit_report", username="reviewer1", run_id="RUN-3", db_path=db_path
    )
    actions = report_store.get_actions("RUN-3", db_path=db_path)
    assert [a["action"] for a in actions] == ["approve_report", "edit_report"]
    assert actions[0]["username"] == "reviewer1"


def test_list_reports_by_event(db_path):
    report_store.upsert_report("RUN-A", event="山陀兒", report_seq=2, db_path=db_path)
    report_store.upsert_report("RUN-B", event="山陀兒", report_seq=1, db_path=db_path)
    report_store.upsert_report("RUN-C", event="凱米", report_seq=1, db_path=db_path)

    shanda = report_store.list_reports("山陀兒", db_path=db_path)
    assert [r["run_id"] for r in shanda] == ["RUN-B", "RUN-A"]  # 依 report_seq 排序
    assert len(report_store.list_reports(db_path=db_path)) == 3


def test_concurrent_step_writes_no_lost_update(db_path):
    """兩執行緒同時寫步驟，驗證 write_txn 序列化、無 lost-update。"""
    report_store.upsert_report("RUN-CC", event="山陀兒", db_path=db_path)
    n_per_thread = 25

    errors: list[BaseException] = []

    def worker(label: str):
        try:
            for i in range(n_per_thread):
                report_store.record_step("RUN-CC", f"{label}-{i}", db_path=db_path)
        except BaseException as exc:  # 確實收集背景執行緒例外，避免假綠燈
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(lbl,)) for lbl in ("A", "B")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"worker(s) raised: {errors!r}"
    steps = report_store.get_steps("RUN-CC", db_path=db_path)
    assert len(steps) == n_per_thread * 2          # 沒有任何一筆遺失
    assert len({s["seq_no"] for s in steps}) == n_per_thread * 2  # seq_no 不重複


# ── 調整1：alarm 變一等公民 ──────────────────────────────────────

def test_record_and_get_alarms(db_path):
    report_store.record_alarm(
        "RUN-AL", "a3_anomaly_auditor", "active_error",
        code="E001", severity="P1", detail="雨量缺漏", db_path=db_path,
    )
    report_store.record_alarm(
        "RUN-AL", "agent_b_scorer", "agent_b_fail",
        code="AGENT_B_FAIL", severity="P2", detail="score=0.6 threshold=0.75",
        db_path=db_path,
    )
    alarms = report_store.get_alarms("RUN-AL", db_path=db_path)
    assert [a["alarm_type"] for a in alarms] == ["active_error", "agent_b_fail"]
    assert alarms[0]["code"] == "E001"
    assert alarms[0]["step_name"] == "a3_anomaly_auditor"


def test_extract_alarms_all_sources():
    update = {
        "active_errors": [
            {"code": "E001", "severity": "P1", "description": "缺雨量"},
            {"code": "E004", "severity": "P2", "description": "逾時"},
        ],
        "format_gate_verdict": "FAIL",
        "format_gate_failures": ["缺章節 柒", "標題格式錯"],
        "scorecard": {
            "verdict": "FAIL",
            "failed_reasons": ["faithfulness 不足"],
            "overall_weighted_score": 0.6,
            "passing_threshold": 0.75,
        },
    }
    alarms = report_store._extract_alarms("agent_b_scorer", update)
    assert [a["alarm_type"] for a in alarms] == [
        "active_error", "active_error", "format_gate", "agent_b_fail",
    ]
    assert alarms[0]["code"] == "E001"
    fg = next(a for a in alarms if a["alarm_type"] == "format_gate")
    assert "缺章節 柒" in fg["detail"]
    ab = next(a for a in alarms if a["alarm_type"] == "agent_b_fail")
    assert "0.6" in ab["detail"]


def test_extract_alarms_empty_when_clean():
    assert report_store._extract_alarms("a1", {"format_gate_verdict": "PASS"}) == []
    assert report_store._extract_alarms("a1", "not-a-dict") == []


def test_record_state_alarms_writes_rows(db_path):
    # H1：start 時直接從狀態補記警示（hard_gate active_errors 在 interrupt 前不會 emit）。
    n = report_store.record_state_alarms(
        "RUN-HG",
        "hard_gate",
        {
            "active_errors": [
                {"code": "E001", "severity": "P1", "description": "缺雨量"},
                {"code": "E004", "severity": "P2", "description": "逾時"},
            ]
        },
        db_path=db_path,
    )
    assert n == 2
    alarms = report_store.get_alarms("RUN-HG", db_path=db_path)
    assert [a["code"] for a in alarms] == ["E001", "E004"]
    assert all(a["step_name"] == "hard_gate" for a in alarms)


def test_record_state_alarms_noop_when_clean(db_path):
    assert report_store.record_state_alarms("RUN-OK", "a1", {}, db_path=db_path) == 0
    assert report_store.get_alarms("RUN-OK", db_path=db_path) == []


# ── 調整3：payload 守邊界 ────────────────────────────────────────

def test_guard_metadata_payload_warns_on_board_keys(caplog):
    payload = {"rain": {"taitung": 120}, "title": "第21報"}
    with caplog.at_level("WARNING"):
        out = report_store._guard_metadata_payload(payload, where="reports")
    assert out == payload  # 只 warning、不改寫
    assert "看板資料鍵" in caplog.text


def test_guard_metadata_payload_warns_on_oversize(caplog):
    with caplog.at_level("WARNING"):
        report_store._guard_metadata_payload({"note": "x" * 9000}, where="run_steps")
    assert "超過上限" in caplog.text


def test_guard_metadata_payload_clean_passthrough(caplog):
    with caplog.at_level("WARNING"):
        out = report_store._guard_metadata_payload({"triggerType": "manual"}, where="reports")
    assert out == {"triggerType": "manual"}
    assert caplog.text == ""


# ── 調整2：承辦人修改內容入 action_log（儲存/讀回 round-trip）──────

def test_get_actions_parses_modification_payload(db_path):
    report_store.append_action(
        "workflow_resume", username="reviewer1", run_id="RUN-MOD",
        payload={
            "decision": "modified",
            "modification": {"changed": True, "original_len": 100, "modified_len": 120},
        },
        db_path=db_path,
    )
    actions = report_store.get_actions("RUN-MOD", db_path=db_path)
    assert actions[0]["username"] == "reviewer1"
    assert actions[0]["payload"]["modification"]["modified_len"] == 120


def test_record_state_alarms_source_conflict(db_path):
    """E008 衝突旗標：state 帶 source_conflicts → run_alarms 落帳，detail 可還原五要素。"""
    import json

    conflict = {
        "topic": "evacuation", "label": "撤離",
        "structured_value": 969, "freetext_value": 2763,
        "freetext_unit": "民政處", "freetext_excerpt": "全縣撤離共2,763位",
        "system_suggestion": "freetext", "reason": "承辦自由文字為最新彙總",
        "requires_human_review": True, "severity": "P2",
    }
    report_store.record_state_alarms(
        "RUN-CONFLICT", "board_export.build_state",
        {"source_conflicts": [conflict]}, db_path=db_path)
    alarms = report_store.get_alarms("RUN-CONFLICT", db_path=db_path)
    assert len(alarms) == 1
    a = alarms[0]
    assert a["alarm_type"] == "source_conflict"
    assert a["code"] == "E008" and a["severity"] == "P2"
    restored = json.loads(a["detail"])
    assert restored["structured_value"] == 969
    assert restored["freetext_value"] == 2763
    assert restored["system_suggestion"] == "freetext"
    assert restored["reason"] and restored["requires_human_review"] is True


def test_record_state_alarms_source_degradation(db_path):
    """E011 降級旗標：兩來源皆失效 → run_alarms 落帳，detail 可還原觸發原因。"""
    import json

    degradation = {
        "item": "equipment_dispatch",
        "trigger": "source_down",
        "status": "no_source_available",
        "warning": "看板人車出動資料來源失效（EMIC 亦無有效臺東資料），柒章將全 0",
    }
    report_store.record_state_alarms(
        "RUN-DEGRADED", "Board source policy",
        {"source_degradations": [degradation]}, db_path=db_path)
    alarms = report_store.get_alarms("RUN-DEGRADED", db_path=db_path)
    assert len(alarms) == 1
    a = alarms[0]
    assert a["alarm_type"] == "source_degradation"
    assert a["code"] == "E011" and a["severity"] == "P2"
    restored = json.loads(a["detail"])
    assert restored["item"] == "equipment_dispatch"
    assert restored["trigger"] == "source_down"
    assert restored["status"] == "no_source_available"


def test_record_state_alarms_ignores_malformed_degradation_rows(db_path):
    """失敗路徑：壞資料不得讓落帳 crash，只略過該筆。"""
    written = report_store.record_state_alarms(
        "RUN-DEGRADED-BAD", "Board source policy",
        {"source_degradations": ["not-a-dict", None,
                                 {"item": "equipment_dispatch", "severity": "P1"}]},
        db_path=db_path)
    alarms = report_store.get_alarms("RUN-DEGRADED-BAD", db_path=db_path)
    assert written == 1 and len(alarms) == 1
    assert alarms[0]["code"] == "E011" and alarms[0]["severity"] == "P1"


# ── DEVLOG-059：備援切換與全滅要落成不同的 alarm ────────────

class TestSourceFallbackAlarms:
    """「切到備援報告照出」與「主備皆失效只能轉人工」是兩種營運事件，不得同碼。"""

    @staticmethod
    def _extract(status, **extra):
        from backend.services.report_store import _extract_alarms

        record = {"item": "rainfall", "trigger": "source_down", "status": status}
        record.update(extra)
        return _extract_alarms("a1_cwa_agent", {"source_degradations": [record]})

    def test_fallback_used_is_e012_p3(self):
        alarms = self._extract("fallback_used")
        assert len(alarms) == 1
        assert alarms[0]["alarm_type"] == "source_fallback"
        assert alarms[0]["code"] == "E012"
        assert alarms[0]["severity"] == "P3"

    def test_stale_fallback_is_e011_p2(self):
        alarms = self._extract("fallback_stale")
        assert alarms[0]["alarm_type"] == "source_degradation"
        assert alarms[0]["code"] == "E011"
        assert alarms[0]["severity"] == "P2"

    def test_no_source_available_is_e011_p2(self):
        alarms = self._extract("no_source_available")
        assert alarms[0]["code"] == "E011"
        assert alarms[0]["severity"] == "P2"

    def test_emic_legacy_record_without_status_stays_e011(self):
        """DEVLOG-058 舊記錄沒有 status 欄，行為不得改變。"""
        from backend.services.report_store import _extract_alarms

        alarms = _extract_alarms(
            "board", {"source_degradations": [{"item": "equipment_dispatch"}]}
        )
        assert alarms[0]["code"] == "E011"
        assert alarms[0]["severity"] == "P2"

    def test_explicit_severity_wins(self):
        alarms = self._extract("fallback_used", severity="P2")
        assert alarms[0]["severity"] == "P2"

    def test_detail_keeps_audit_fields(self):
        alarms = self._extract(
            "fallback_used",
            severity="P3",
            source_system="WEATHER_STORE",
            observation_time="2026-08-28T05:10:00+08:00",
            age_minutes=45.0,
        )
        assert "WEATHER_STORE" in alarms[0]["detail"]
        assert "2026-08-28T05:10:00+08:00" in alarms[0]["detail"]
        assert "source_down" in alarms[0]["detail"]

    def test_e012_is_registered_in_error_class_map(self):
        from backend.isa.primitives import ERROR_CLASS_MAP, create_error

        assert ERROR_CLASS_MAP["E012"] == "A"
        assert create_error("E012", "P3", "已切備援")["class_"] == "A"
