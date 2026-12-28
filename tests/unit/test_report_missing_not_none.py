from backend.services.report_composer import compose_markdown, compose_markdown_with_values
from backend.services.value_provenance import run_value_source_check
from backend.services.board_export import build_summary_river


def test_empty_sections_do_not_assert_no_disaster():
    body = compose_markdown({})
    for name in ("河川水位", "地區淹水", "警戒區域劃設", "土石流警戒", "漁工安置", "支援縣市應變處理"):
        assert f"未提供{name}資料，待確認。" in body
    assert '未提供重要即時訊息資料，待確認。' in body


def test_case_status_is_not_inferred_and_source_is_not_named_emic():
    from backend.services.report_composer import _section_2
    body = _section_2([{'category': '環境管理', 'department': '環保局',
                        'content': '已完成清除；其他地區持續處理。'}], {})
    assert 'EMIC系統' not in body
    assert '| 處理中 |' not in body
    assert '已完成清除；其他地區持續處理。' in body
    assert '詳見通報內容，狀態待確認' in body


def test_telecom_free_text_is_not_mislabeled_as_landlines():
    from backend.services.report_composer import _section_6
    body = _section_6({'telecom': [{'content': '基地臺286座，仍故障81座。'}]})
    assert '| 電信 |' in body
    telecom_line = next(line for line in body.splitlines() if '基地臺286座' in line)
    assert '電信（市話）' not in telecom_line
    assert '| 電信（市話） | 未提供 | 未提供 | 未提供 | 未提供 |' in body
    assert '基地臺286座，仍故障81座。' in body


def test_water_period_notice_preserves_original_values_and_requires_same_unit():
    from backend.services.report_composer import _section_3
    rows = [{'單位別': '自來水單位', '影響戶數': '176', '已修復': '176', '待修復': '0'}]
    event = {'department': '自來水單位', 'content': '9/16停水176戶；截至9/18曾經停水12,176戶。'}
    body = _section_3([], [], water_facility=rows, water_events=[event])
    assert '供水統計期間待確認' in body
    assert '| 自來水單位 | 176 | 176 | 0 |' in body
    assert '供水統計期間待確認' not in _section_3([], [], water_facility=rows, water_events=[{**event, 'department': '其他單位'}])
    assert '供水統計期間待確認' not in _section_3([], [], water_facility=rows, water_events=[{**event, 'content': '曾經停水176戶。'}])


def test_missing_data_does_not_invent_normal_status_or_zero():
    body, trace = compose_markdown_with_values({})
    for phrase in ("正常上班", "供水正常", "尚無疏散", "尚無收容", "無災情發生", "海運：無"):
        assert phrase not in body
    assert "| 臺東縣 | 未提供 | 未提供 | 未提供 |" in body
    assert "| 一級開設 | 未提供 | 待確認 |" in body
    assert not any(r.get("table_id") in ("casualty_rows", "emergency_setup") for r in trace)


def test_real_zero_and_explicit_normal_report_remain():
    body = compose_markdown({"work_school": "人事處通報：正常上班、正常上課。",
        "casualty_rows": [{"鄉鎮市別": "臺東市", "死亡": 0, "失蹤": 0, "受傷": 0}],
        "emergency_setup": [{"類別": "一級開設", "成立數": 0, "鄉鎮市名稱": "無"}]})
    assert "人事處通報：正常上班、正常上課。" in body
    assert "| 臺東市 | 0 | 0 | 0 |" in body
    assert "| 一級開設 | 0 | 無 |" in body


def test_river_missing_invalid_and_partial_measurements():
    assert "待確認" in build_summary_river([])
    for invalid in (None, "", "未提供", "NaN", "Infinity"):
        assert "待確認" in build_summary_river([{"最高水位": invalid, "警戒值": 10}])
    assert build_summary_river([{"最高水位": 0, "警戒值": 10}]) == "已提供測站均未達警戒水位"
    mixed = build_summary_river([{"河川名稱": "甲河", "最高水位": 12, "警戒值": 10}, {"最高水位": None, "警戒值": 10}])
    assert "甲河達警戒" in mixed and "另有測站資料不完整" in mixed


def test_debris_notice_survives_empty_table_with_exact_source():
    source = {"source_system": "TTFD_BOARD_DB", "source_mode": "primary",
              "source_locator": "test://eventdetail/1", "source_record_id": "1",
              "source_field": "content", "observation_time": "2026-09-18T09:38:59",
              "fetched_at": "2026-09-20T10:00:00", "workflow_run_id": "test"}
    content = "警戒區域計有甲村及乙村2處；尚未有黃、紅色警戒區域。警戒值調降100mm。"
    state = {"raw_evidence": [{"source_type": "Fire_Dept_Scraper", "source": source,
              "content": {"category": "土石流警戒", "department": "農業處", "content": content}}]}
    body, trace = compose_markdown_with_values(state)
    section = body.split("### 土石流警戒區發佈情形", 1)[1].split("###", 1)[0]
    assert content in section
    assert "未提供土石流" not in section
    checked = run_value_source_check({"draft_report": {"body": body}, "value_trace": trace})
    matched = [r for r in checked["records"] if any(m.get("field") == "debris_notice" for m in r["matches"])]
    assert {r["value"] for r in matched} == {2, 100}
    assert all(r["status"] == "sourced" for r in matched)


def test_explicit_none_text_is_preserved():
    body = compose_markdown({"warning_zone": "主管機關通報：無警戒區域。", "fisher_relocation": "海巡通報：無漁工安置需求。"})
    assert "主管機關通報：無警戒區域。" in body
    assert "海巡通報：無漁工安置需求。" in body


def test_telecom_summary_and_detail_use_same_captured_version():
    source = {"source_system": "TTFD_BOARD_DB", "source_mode": "primary",
              "source_locator": "test://eventdetail/2", "source_record_id": "2",
              "source_field": "content", "observation_time": "2026-09-18T09:40:27",
              "fetched_at": "2026-09-20T20:30:00", "workflow_run_id": "test"}
    content = "針對0917地震：故障286座、修復205座、仍故障81座。後續搶修中。"
    state = {"summary_power": "(一)電力：待確認。(三)電信：中華電信：仍故障80座。",
             "raw_evidence": [{"source_type": "Fire_Dept_Scraper", "source": source,
                "content": {"category": "維生管線(通訊)", "department": "中華電信", "content": content}}]}
    body, trace = compose_markdown_with_values(state)
    assert "仍故障80座" not in body
    assert content in next(l for l in body.splitlines() if "(三)電信：" in l)
    records = [r for r in trace if r.get("field") == "summary_telecom"]
    assert records and all(r["source"]["source_record_id"] == "2" for r in records)
    result = run_value_source_check({"draft_report": {"body": body}, "value_trace": trace})
    assert not any(r["status"] == "unsourced" and r["value"] in (286, 205, 81) for r in result["records"])
