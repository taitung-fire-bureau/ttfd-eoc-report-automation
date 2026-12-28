from backend.services.traffic_source import transport_sections
from backend.services.report_composer import compose_markdown_with_values
from backend.services.value_provenance import run_value_source_check


def test_numeric_transport_sections_stop_before_unrelated_content():
    text = "一、陸海空交通情形：\n1.海運：\n(1)綠島航線：台東至蘭嶼停駛。\n2.空運：待確認\n3.陸運：正常\n4.鐵路行駛概況\n對號列車停駛。\n二、活動資訊：無\n三、滯留人數：99人"
    parts = transport_sections(text)
    assert [mode for mode, _ in parts] == ["海運", "空運", "陸運", "鐵路"]
    assert "綠島航線：台東至蘭嶼停駛" in parts[0][1]
    assert parts[-1][1] == "對號列車停駛。"
    assert all(excerpt in text for _, excerpt in parts)


def test_nested_chinese_route_headings_and_empty_section():
    parts = transport_sections("一、鐵路：\n一、西部幹線停駛\n三、南迴線待確認\n二、船舶：\n三、航空：正常")
    assert "南迴線待確認" in parts[0][1]
    assert parts[1] == ("船舶", "")


def test_two_departments_keep_separate_claims_and_provenance():
    evidence = []
    for unit, number in (("甲處", 2), ("乙處", 3)):
        evidence.append({"source_type": "Fire_Dept_Scraper",
            "content": {"category": "交通運輸(鐵路、公車、船班、航空)",
                        "department": unit, "content": f"1.海運：停駛{number}班\n2.空運：待確認"},
            "source": {"source_system": "TTFD_BOARD_DB", "source_mode": "primary",
                "source_locator": "test://eventdetail", "source_record_id": unit,
                "source_field": "content", "observation_time": "2026-09-18T10:00:00",
                "fetched_at": "2026-09-20T21:00:00", "workflow_run_id": "test"}})
    body, trace = compose_markdown_with_values({"raw_evidence": evidence, "traffic_summary": "道路：詳見明細。\n海運：正常"})
    assert "甲處｜海運：停駛2班" in body and "乙處｜海運：停駛3班" in body
    assert "海運：正常" not in body
    result = run_value_source_check({"draft_report": {"body": body}, "value_trace": trace})
    for unit, number in (("甲處", 2), ("乙處", 3)):
        line_no = next(i for i, line in enumerate(body.splitlines(), 1)
                       if f"{unit}｜海運：停駛{number}班" in line)
        record = next(r for r in result["records"]
                      if r["value"] == number and r["line_no"] == line_no)
        assert record["status"] == "sourced"
        assert record["matches"][0]["source"]["source_record_id"] == unit


def test_unrecognized_format_is_preserved_without_claiming_normal():
    content = "船班是否開航仍待業者確認。"
    body, _ = compose_markdown_with_values({"traffic_summary": "道路：詳見明細。",
        "raw_evidence": [{"content": {"category": "交通運輸(鐵路、公車、船班、航空)",
                         "department": "交通處", "content": content}}]})
    assert "交通處｜大眾運輸：" + content in body
