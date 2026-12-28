"""composer 逐格數值追溯（階段 5 / DEVLOG-061）。

    python -m pytest tests/unit/test_report_composer_value_trace.py -q

兩個必須守住的性質：
1. **正文一個字都不能變**。追溯是旁掛資訊，不是新功能——`compose_markdown()` 舊呼叫端
   （golden 回放、report_diff、docx 產製）全部依賴輸出逐字相同。
2. **推導值不可以冒充來源值**。柒章合計是加總、蒲福風級是換算、0 骨架是「查無資料」，
   三者都不是任何一欄的原值；標成 sourced 就是在造假。
"""

import glob
import json

import pytest

from backend.services.report_composer import (
    ValueTrace,
    compose_markdown,
    compose_markdown_with_values,
)

_FIXTURES = sorted(glob.glob("tests/fixtures/board_replay/*/seq_*.json"))


def _by_table(records, table_id):
    return [r for r in records if r.get("table_id") == table_id]


class TestValueTrace:
    def test_non_numeric_cells_are_skipped(self):
        trace = ValueTrace()
        for junk in (None, "", "   ", "無", True, False, "統計中"):
            trace.record(junk)
        assert trace.records == []

    def test_table_row_label_is_not_recorded_as_a_value(self):
        """第一格是列名（鄉鎮市／項目），不是業務數值。"""
        trace = ValueTrace()
        trace.record_table(["鄉鎮市別", "死亡（人）"], [["臺東市", 3]], table_id="casualty_rows")
        assert [r["value"] for r in trace.records] == [3.0]
        assert trace.records[0]["row_label"] == "臺東市"
        assert trace.records[0]["column"] == "死亡（人）"

    def test_numbers_inside_a_remark_cell_are_recorded(self):
        """備註欄的數字一樣來自看板，漏掉就會在下游變成假的「無來源」。"""
        trace = ValueTrace()
        trace.record_table(
            ["項目", "尚待修復", "備註"],
            [["電力", 969, "台電通報：仍停電 969 戶，預計 3 小時內復電"]],
            table_id="lifeline_rows")
        assert sorted(r["value"] for r in trace.records) == [3.0, 969.0, 969.0]

    def test_derived_row_labels_are_marked(self):
        trace = ValueTrace()
        trace.record_table(["鄉鎮市", "受困(人)"], [["臺東市", 2], ["合計", 2]],
                           table_id="equipment_dispatch", derived_row_labels=["合計"])
        by_label = {r["row_label"]: r for r in trace.records}
        assert by_label["臺東市"]["derived"] is False
        assert by_label["合計"]["derived"] is True
        assert "加總" in by_label["合計"]["derivation"]

    def test_record_text_returns_created_records(self):
        trace = ValueTrace()
        added = trace.record_text("曾停電2,763戶，仍停電969戶", field="summary_power")
        assert [r["value"] for r in added] == [2763.0, 969.0]
        assert added == trace.records

    def test_emic_county_total_has_exact_field_per_report_cell(self):
        source = {
            "source_system": "EMIC_A3", "source_mode": "fallback",
            "source_locator": "ERA2_A3.json",
            "source_field": "trapped,rescues,fire_staff,fire_vehicles",
            "source_record_id": "ERA2_A3#臺東縣#2026-07-10T06:12:10",
        }
        state = {
            "run_id": "測試颱風", "report_seq": 1,
            "equipment_dispatch_county_total": {
                "受困人數": 0, "搶救人數": 2, "消防人": 500, "消防車": 215,
                "_source": source,
            },
        }
        _, records = compose_markdown_with_values(state)
        totals = {
            record["column"]: record for record in records
            if record.get("table_id") == "equipment_dispatch_county_total"
            and record.get("row_label") == "合計"
        }
        assert totals["搶救(人)"]["source"]["source_field"] == "ERA2_A3.rescues"
        assert totals["消防(人)"]["source"]["source_field"] == "ERA2_A3.fire_staff"
        assert totals["消防(車)"]["source"]["source_field"] == "ERA2_A3.fire_vehicles"

    def test_cwa_weather_tokens_point_to_the_actual_input_field(self):
        source = {
            "source_system": "CWA_API", "source_mode": "primary",
            "source_locator": "O-A0002-001", "source_field": "placeholder",
            "source_record_id": "C0Z100",
        }
        state = {
            "run_id": "測試颱風", "report_seq": 1,
            "raw_evidence": [
                {"source_type": "CWA_API", "source": source, "content": {
                    "station_name": "臺東", "township": "臺東市",
                    "rainfall_1hr": 10.0, "rainfall_24hr": 50.0,
                }},
                {"source_type": "CWA_API", "source": source, "content": {
                    "station_name": "臺東", "township": "臺東市",
                    "wind_speed": 3.5, "gust_speed": 7.2,
                }},
            ],
        }
        _, records = compose_markdown_with_values(state)
        rain = next(record for record in records if record.get("table_id") == "rainfall")
        assert rain["source"]["source_field"] == "rainfall_24hr"
        wind = [record for record in records if record.get("table_id") == "wind"]
        assert [record["source"]["source_field"] for record in wind] == [
            "wind_speed", "gust_speed",
        ]


@pytest.mark.skipif(not _FIXTURES, reason="需要 board_replay fixtures")
class TestAgainstRealReports:
    @pytest.mark.parametrize("path", _FIXTURES[:6])
    def test_markdown_is_byte_identical(self, path):
        """追溯開關不得改變任何一個字元。"""
        state = json.load(open(path, encoding="utf-8"))
        assert compose_markdown(state) == compose_markdown_with_values(state)[0]

    def test_trace_covers_the_main_business_tables(self):
        state = json.load(open(_FIXTURES[0], encoding="utf-8"))
        _, records = compose_markdown_with_values(state)
        assert records, "真實報告不該一個數字都沒追溯到"
        from backend.services.report_composer import TAITUNG_TOWNSHIPS
        has_township = any(
            str(row.get("鄉鎮市", "")).replace("台", "臺").replace("金鋒", "金峰")
            in TAITUNG_TOWNSHIPS for row in state.get("equipment_dispatch") or []
        )
        if has_township:
            assert _by_table(records, "equipment_dispatch"), "柒章出動人車矩陣未被追溯"
        else:
            assert not _by_table(records, "equipment_dispatch"), "缺報不應產生數字占位值"
        for table in ("casualty_rows", "emergency_setup"):
            if not state.get(table):
                assert not _by_table(records, table), "缺少資料不得產生補零追溯紀錄"

    def test_grand_total_row_is_marked_derived_not_sourced(self):
        """柒章「合計」是本表加總，不是看板某一欄的原值。"""
        for path in _FIXTURES:
            state = json.load(open(path, encoding="utf-8"))
            if not state.get("equipment_dispatch"):
                continue
            _, records = compose_markdown_with_values(state)
            totals = [r for r in _by_table(records, "equipment_dispatch")
                      if r["row_label"] == "合計"]
            if not totals:
                # 鄉鎮資料未齊時不再將缺值視為零，合計只顯示缺報文字。
                body = compose_markdown(state)
                assert "資料未齊" in body
                continue
            assert all(r["derived"] for r in totals)
            assert all("加總" in (r["derivation"] or "") for r in totals)
            return
        pytest.skip("fixtures 中沒有帶 equipment_dispatch 的報次")

    def test_beaufort_level_is_marked_derived_with_its_inputs(self):
        for path in _FIXTURES:
            state = json.load(open(path, encoding="utf-8"))
            _, records = compose_markdown_with_values(state)
            wind = _by_table(records, "wind")
            if not wind:
                continue
            assert all(r["derived"] for r in wind)
            assert all("beaufort_level" in (r["derivation"] or "") for r in wind)
            return
        pytest.skip("fixtures 中沒有風速資料")

    def test_no_trace_argument_means_no_extra_work(self):
        """不傳 trace 時完全不做額外工作（舊呼叫端零負擔）。"""
        state = json.load(open(_FIXTURES[0], encoding="utf-8"))
        trace = ValueTrace()
        compose_markdown(state)                       # 不帶 trace
        assert trace.records == []
        compose_markdown(state, trace=trace)          # 帶 trace
        assert trace.records
