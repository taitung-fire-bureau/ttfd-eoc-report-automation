"""事件守門須驗證四個使用點，不能只看拒用標記。"""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from backend.agents import a4_context_manager as a4
from backend.services import numeric_validation as nv, cross_report_checks as crc, report_store
from backend.services import db
from backend.scripts.run_pipeline import _apply_node_output, _record_check_alarms_if_enabled


@pytest.fixture
def scenario(monkeypatch):
    monkeypatch.setattr(a4, "_embed_evidence_chunks", lambda evidence: [])
    monkeypatch.setattr(a4.settings, "USE_POSTGRES_D_STATE", False)
    evidence = [{"evidence_id": "EVD-GUARD", "source_type": "CWA_API",
                 "observation_time": "2026-08-19T12:00:00+08:00",
                 "content": {"township": "臺東市", "station_id": "CURRENT",
                             "rainfall_10min": 12.0}}]
    # 由正式 A4 產生整份快照，避免漏掉 cumulative 內的事件與其他正式欄位。
    previous = a4.a4_context_manager({"event_name": "Typhoon A", "report_seq": 1,
                                     "raw_evidence": evidence})["d_state_vector"]
    previous.update(wind_speed={f"ST{i:03}": float(i + 1) for i in range(61)},
                    rainfall={"臺東市": 30.0}, evacuation=120,
                    timestamp="2026-08-19T06:00:00+08:00")
    return {"event_name": "Typhoon A", "report_seq": 2, "run_id": "RUN-GUARD",
            "raw_evidence": evidence, "previous_d_state": previous,
            "active_errors": [{"code": "E009", "severity": "P2", "message": "A3"}],
            "cross_report_skips": [{"check": "X2", "reason": "no_current_observation_time"}]}


def _without_timestamp(entries):
    """比對 diff_log 時剝掉 `timestamp`。

    ⚠ 這不是放寬檢查，是拆掉**測試自己的競態**：下面的斷言會把
    `_compute_diff_log` 再呼叫一次當預期值，而它每次呼叫都蓋上當下時間，
    所以兩次呼叫只要落在不同微秒（實測差 1ms）整份 dict 就對不起來。
    這個 flake 掛在 `.githooks/pre-push` 的 `pytest tests/unit` 上，
    等於每次 push 都有機率被隨機擋下來。

    時間戳**仍然要驗**——呼叫端另外斷言每一筆都有 timestamp，只是不比對它的值。
    """
    return [{k: v for k, v in entry.items() if k != "timestamp"} for entry in entries]


def observe(monkeypatch, state):
    spies = {}
    for name in ("_compute_diff_log", "_compute_previous_delta_hours",
                 "degrade_by_key", "_run_degradation_check"):
        spies[name] = Mock(wraps=getattr(a4, name))
        monkeypatch.setattr(a4, name, spies[name])
    return a4.a4_context_manager(state), spies


@pytest.mark.parametrize("event", ["Typhoon A", "  tYpHoOn A \t"])
def test_same_event_preserves_all_four_paths(scenario, monkeypatch, event):
    scenario["event_name"] = event
    previous = deepcopy(scenario["previous_d_state"])
    out, spies = observe(monkeypatch, scenario)
    assert out["d_state_vector"]["wind_speed"] == previous["wind_speed"]
    assert len(out["degradation_report"]["reused_by_key"]["wind_speed"]) == 61
    # 刻意不用預設 3h，否則時差路徑即使丟失上一報仍可能全綠。
    assert set(out["degradation_report"]["reused_by_key"]["wind_speed"].values()) == {"T-6h"}
    assert out["diff_log"]
    for name, position in (("_compute_diff_log", 0), ("_compute_previous_delta_hours", 1),
                           ("_run_degradation_check", 1)):
        assert spies[name].call_args.args[position] == previous
    assert spies["degrade_by_key"].call_args.args[1:] == (previous["wind_speed"], 6.0)
    assert all(entry["timestamp"] for entry in out["diff_log"])
    assert _without_timestamp(out["diff_log"]) == _without_timestamp(
        spies["_compute_diff_log"]._mock_wraps(
            previous, a4._extract_d_state(scenario["raw_evidence"]), scenario["run_id"]))
    expected = spies["_run_degradation_check"]._mock_wraps(
        scenario["raw_evidence"], previous, report_seq=2)
    expected.update(reused_by_key={"wind_speed": {k: "T-6h" for k in previous["wind_speed"]}},
                    fallback_used=True)
    assert out["degradation_report"] == expected
    assert scenario["previous_d_state"] == previous


@pytest.mark.parametrize("kind,reason", [("different", "event_switched"),
    ("legacy", "previous_no_event_key"), ("legacy_no_key", "previous_no_event_key"),
    ("unknown_current", "no_event_key"),
    ("reserved_previous", "previous_no_event_key")])
def test_rejected_snapshot_blocks_all_four_paths(scenario, monkeypatch, kind, reason):
    if kind == "different":
        scenario["previous_d_state"]["cumulative"]["event_key"] = "Typhoon B"
    elif kind == "legacy":
        scenario["previous_d_state"].pop("cumulative")
    elif kind == "legacy_no_key":
        scenario["previous_d_state"]["cumulative"].pop("event_key")
    elif kind == "reserved_previous":
        scenario["previous_d_state"]["cumulative"]["event_key"] = " REAL "
    else:
        scenario["event_name"] = "unknown-event"
    out, spies = observe(monkeypatch, scenario)
    assert out["d_state_vector"]["wind_speed"] == {}
    assert out["diff_log"] == []
    for name, position in (("_compute_diff_log", 0), ("_compute_previous_delta_hours", 1),
                           ("_run_degradation_check", 1)):
        assert spies[name].call_args.args[position] is None
    spies["degrade_by_key"].assert_not_called()
    report = dict(out["degradation_report"])
    guard = report.pop("previous_snapshot_guard")
    assert guard["reason"] == reason and guard["detail"]
    assert report == spies["_run_degradation_check"]._mock_wraps(
        scenario["raw_evidence"], None, report_seq=2)
    assert out["cross_report_skips"] == scenario["cross_report_skips"] + [guard]


@pytest.mark.parametrize("previous", [None, {}])
def test_first_report_unchanged(scenario, monkeypatch, previous):
    scenario.update(previous_d_state=previous, report_seq=1)
    out, spies = observe(monkeypatch, scenario)
    assert "previous_snapshot_guard" not in out["degradation_report"]
    assert "cross_report_skips" not in out
    assert out["diff_log"] == [] and out["d_state_vector"]["wind_speed"] == {}
    for name, position in (("_compute_diff_log", 0), ("_compute_previous_delta_hours", 1),
                           ("_run_degradation_check", 1)):
        assert spies[name].call_args.args[position] == previous
    spies["degrade_by_key"].assert_not_called()


def test_rejection_persists_alarm_without_losing_a3(scenario, monkeypatch):
    scenario["previous_d_state"]["cumulative"].pop("event_key")
    monkeypatch.setenv("EOC_RUN_LEDGER", "on")
    _apply_node_output(scenario, a4.a4_context_manager(scenario))
    _record_check_alarms_if_enabled("RUN-GUARD", "A4", scenario)
    assert scenario["active_errors"][0]["code"] == "E009"
    alarms = report_store.get_alarms("RUN-GUARD")
    assert any(a["code"] == "previous_no_event_key" for a in alarms)


@pytest.mark.parametrize("event", [None, "", " \t\n", "real", " MOCK ", "Default", "unknown-event"])
def test_unknown_numeric_event_never_queries_baseline(event, monkeypatch):
    query = Mock(side_effect=AssertionError("未知事件不可查基準"))
    monkeypatch.setattr(report_store, "get_exact_approved_baseline", query)
    result = nv.validate_numeric_report(run_id="RUN-NV-GUARD", event=event, report_seq=2,
        provenance_records=[], value_summary={"total": 0, "unsourced_count": 0})
    query.assert_not_called()
    assert result["status"] == "warning"
    assert result["baseline"]["status"] == "missing"
    assert result["baseline"]["reason"] == "no_event_key"
    assert result["alerts"][0]["status"] == "not_checked"
    assert result["summary"]["warnings"] == 1
    stored = report_store.get_report("RUN-NV-GUARD")
    assert stored["payload"]["numeric_validation"]["warnings"] == 1
    with db.connect(os.environ["EOC_SQLITE_PATH"]) as conn:
        check = conn.execute(
            "SELECT status FROM report_value_checks WHERE run_id = ? AND rule_id = ?",
            ("RUN-NV-GUARD", "NV-B002")).fetchone()
    assert check["status"] == "not_checked"
    cross_query = Mock(side_effect=AssertionError("X1/X2 也不可查未知事件"))
    monkeypatch.setattr(report_store, "get_approved_cross_report_baseline", cross_query)
    cross = crc.run_cross_report_checks({"event_name": event, "report_seq": 2}, [])
    assert all(skip["reason"] == "no_event_key" for skip in cross["skips"])
    cross_query.assert_not_called()


@pytest.mark.parametrize("seq,event,reason", [(1, None, "first_report"),
                                            (2, "Typhoon A", "no_approved_baseline")])
def test_numeric_skip_reasons(seq, event, reason, monkeypatch):
    query = Mock(return_value=None)
    monkeypatch.setattr(report_store, "get_exact_approved_baseline", query)
    result = nv.validate_numeric_report(run_id="RUN-REASON", event=event, report_seq=seq,
        provenance_records=[], value_summary={"total": 0})
    assert result["baseline"]["reason"] == reason
    check = next(c for c in result["checks"] if c["scope"] == "baseline")
    assert check["status"] == ("not_applicable" if seq == 1 else "missing_baseline")
    if seq == 1:
        query.assert_not_called()
    else:
        query.assert_called_once_with("typhoona", 2, db_path=None)


@pytest.mark.parametrize("event", ["Typhoon A", "  tYpHoOn A \t"])
def test_known_event_queries_both_engines_with_same_key(event, monkeypatch):
    numeric_query = Mock(return_value={"run_id": "RUN-PREV", "values": []})
    # 正式快照帶 event_key，才能真的走到 X1/X2 的第二道事件判定。
    baseline = {"cumulative": crc.extract_cumulative_snapshot(
        {"event_name": "TYPHOON A", "evacuation_rows": [{"累計撤離": 100}]}, []),
        "report_observation_time": "2026-08-19T12:00:00+08:00"}
    cross_query = Mock(return_value=baseline)
    monkeypatch.setattr(report_store, "get_exact_approved_baseline", numeric_query)
    monkeypatch.setattr(report_store, "get_approved_cross_report_baseline", cross_query)
    result = nv.validate_numeric_report(run_id="RUN-KNOWN", event=event, report_seq=2,
        provenance_records=[], value_summary={"total": 0})
    cross = crc.run_cross_report_checks(
        {"event_name": event, "report_seq": 2, "evacuation_rows": [{"累計撤離": 80}]},
        [{"observation_time": "2026-08-19T09:00:00+08:00", "content": {}}])
    numeric_query.assert_called_once_with("typhoona", 2, db_path=None)
    cross_query.assert_called_once_with("typhoona", 2, db_path=None)
    assert result["baseline"]["status"] == "found"
    assert result["baseline"]["reason"] is None
    assert {error["code"] for error in cross["errors"]} == {"E009", "E010"}


def test_unknown_event_downstream_labels_do_not_claim_comparison_passed():
    result = nv.validate_numeric_report(run_id="RUN-LABEL", event="real", report_seq=2,
        provenance_records=[], value_summary={"total": 0})
    # 用實際回傳值餵現有兩個顯示函式；只看 publicationAllowed 會誤報檢查通過。
    script = """
import {readFileSync} from 'node:fs';
const source = readFileSync('dashboard/lib/numericCheckLabels.js', 'utf8');
const labels = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
const result = JSON.parse(readFileSync(0, 'utf8'));
const pipeline = {publicationAllowed: result.publicationAllowed, numericValidation: result};
console.log(JSON.stringify([labels.numericCheckHeadline(pipeline), labels.approveButtonTitle(pipeline)]));
"""
    output = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(result), text=True, encoding="utf-8", capture_output=True,
        cwd=Path(__file__).resolve().parents[2], check=True, timeout=15)
    assert all("本報未做跨報比對" in label for label in json.loads(output.stdout))
