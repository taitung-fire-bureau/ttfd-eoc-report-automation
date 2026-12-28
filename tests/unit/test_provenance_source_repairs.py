"""Regression coverage for real board text, missing fields, and final rendering."""
from copy import deepcopy

from backend.agents.a5_drafting_specialist import a5_drafting_specialist
from backend.services.report_composer import ValueTrace
from backend.services.report_value_contract import bind_report_locations
from backend.services.value_provenance import run_value_source_check

SOURCE = {"source_system": "TTFD_BOARD_DB", "source_mode": "primary",
          "source_locator": "board/eventdetail", "source_field": "eventdetail.content",
          "source_record_id": "eventdetail#42"}


def event(category, text, record):
    return {"source_type": "Fire_Dept_Scraper",
            "source": {**SOURCE, "source_record_id": record},
            "content": {"category": category, "department": "測試單位", "content": text}}


def generate(monkeypatch):
    monkeypatch.setattr("backend.agents.a5_drafting_specialist._generate_narrative",
                        lambda *_: (None, "fallback"))
    state = {"run_id": "repair-test", "report_seq": 1, "raw_evidence": [
        event("停班停課", "本(9/18)日停止上班、上課。", "eventdetail#1"),
        event("消防救災", "用戶3戶，道路遭1,000立方公尺土石掩埋。", "eventdetail#2"),
        event("維生管線(自來水)", "停水176戶，復水176戶。", "eventdetail#3"),
        event("維生管線(通訊)", "基地台286座，修復205座。", "eventdetail#4"),
    ]}
    return {**state, **a5_drafting_specialist(state)}


def test_final_word_conversion_and_free_text_sources(monkeypatch):
    state = generate(monkeypatch)
    records = run_value_source_check(state)["records"]
    targeted = [r for r in records if r["rendered"].replace(",", "") in
                {"9", "18", "1000", "176", "286", "205"}]
    assert targeted
    assert all(r["status"] in {"sourced", "admin"} for r in targeted), targeted
    traces = state["value_trace"]
    water = [r for r in traces if r.get("table_id") == "lifeline_rows"
             and r.get("row_label") == "自來水"]
    assert water and all(r["column"] == "備註" for r in water)
    assert all(r["source"]["source_record_id"] == "eventdetail#3" for r in water)
    assert all(r["location_bound"] for r in water)
    assert "| 自來水 | 未提供 | 未提供 | 未提供 |" in state["draft_report"]["body"]
    assert "| 電信（市話） | 未提供 | 未提供 | 未提供 |" in state["draft_report"]["body"]
    body = state["draft_report"]["body"]
    landline = next(line for line in body.splitlines() if "| 電信（市話） |" in line)
    assert "286" not in landline and "205" not in landline
    telecom = next(line for line in body.splitlines() if "| 電信 |" in line)
    assert "286" in telecom and "205" in telecom
    telecom_traces = [r for r in traces if r.get("table_id") == "lifeline_rows"
                      and r.get("row_label") == "電信"]
    assert len(telecom_traces) == 2
    assert all(r["source"]["source_record_id"] == "eventdetail#4" for r in telecom_traces)
    assert all(r["location_bound"] for r in telecom_traces)


def test_injected_value_still_blocked(monkeypatch):
    state = generate(monkeypatch)
    state["draft_report"]["body"] += "\n撤離987654人。"
    result = run_value_source_check(state)
    assert result["errors"]
    assert any(r["rendered"] == "987654" and r["status"] == "unsourced"
               for r in result["records"])


def test_lost_anchor_never_reuses_coordinates_or_equal_number():
    trace = ValueTrace()
    trace.record_text("已撤離12人。", chapter="災情簡要", field="evacuation", source=SOURCE)
    traces = bind_report_locations("## 災情簡要\n已撤離12人。", trace.records)
    assert traces[0]["location_bound"]
    changed = "## 災情簡要\n未撤離12人。"
    rebound = bind_report_locations(changed, deepcopy(traces))
    assert not rebound[0]["location_bound"] and "line_no" not in rebound[0]
    result = run_value_source_check({"draft_report": {"body": changed}, "value_trace": rebound})
    assert result["summary"]["unsourced_count"] == 1
