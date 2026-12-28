"""缺報不等於零：保留真正的數值與來源阻擋，不製造占位數字。"""
from backend.services.report_composer import (
    TAITUNG_TOWNSHIPS, ValueTrace, _section_7, compose_markdown_with_values,
)
from backend.services.value_provenance import run_value_source_check


def test_no_source_generates_no_dispatch_numeric_claims():
    trace = ValueTrace()
    body = _section_7(trace=trace)
    assert not trace.records
    assert body.count("未提供") >= 323
    assert "| 0 |" not in body


def test_partial_data_preserves_zero_but_does_not_invent_totals():
    trace = ValueTrace()
    body = _section_7([{"鄉鎮市": "台東市", "消防人": 0, "消防車": 2}], trace=trace)
    assert [(r["column"], r["value"]) for r in trace.records] == [
        ("消防(人)", 0), ("消防(車)", 2),
    ]
    total = next(line for line in body.splitlines() if line.startswith("| 合計"))
    assert "資料未齊" in total
    assert "| 0 |" not in total


def test_complete_column_sums_numeric_strings_and_zero():
    rows = [{"鄉鎮市": town, "消防人": "0"} for town in TAITUNG_TOWNSHIPS]
    rows[0]["消防人"] = "1,000"
    trace = ValueTrace()
    _section_7(rows, trace=trace)
    totals = [r for r in trace.records if r["row_label"] == "合計"]
    assert len(totals) == 1
    assert totals[0]["value"] == 1000
    assert totals[0]["derived"] is True


def test_real_values_without_provenance_remain_blocked():
    state = {"equipment_dispatch": [{"鄉鎮市": "臺東市", "消防人": 42}]}
    body, traces = compose_markdown_with_values(state)
    result = run_value_source_check({"draft_report": {"body": body}, "value_trace": traces})
    dispatch = [r for r in result["records"]
                if any(m.get("table_id") == "equipment_dispatch" for m in r.get("matches", []))]
    assert dispatch
    assert all(r["status"] == "unsourced" for r in dispatch)
    assert result["errors"]


def test_county_source_zero_is_retained_without_fake_township_zeros():
    state = {"equipment_dispatch_county_total": {
        "消防人": 0, "消防車": 2,
        "_source": {"source_system": "EMIC_A3", "source_locator": "ERA2_A3.json",
                    "source_record_id": "county-record", "source_field": "fire_staff"},
    }}
    body, traces = compose_markdown_with_values(state)
    dispatch = [r for r in traces if str(r.get("table_id")).startswith("equipment_dispatch")]
    assert len(dispatch) == 2
    assert all(r["source"] and not r.get("placeholder") for r in dispatch)
    assert {r["value"] for r in dispatch} == {0, 2}
    assert "不代表無出動" in body
