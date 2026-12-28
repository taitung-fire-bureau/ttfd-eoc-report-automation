"""
TDD：report_composer（處置報告 deterministic 組裝器）
執行：pytest tests/unit/test_report_composer.py -v

驗證重點：
- 蒲福風級 / 雨量分級換算邊界
- compose_markdown 產出完整骨架（壹~捌）
- 風速為「平均風X級」純文字、不含 m/s 或測站代碼
- 全文不含 [EVD-xxx]、不含「參考來源」
- 維生管線三列官話、柒矩陣含全部鄉鎮
"""
from copy import deepcopy

from backend.services.report_composer import (
    TAITUNG_TOWNSHIPS,
    beaufort_level,
    clean_evidence_codes,
    compose_markdown,
    compose_markdown_with_sources,
    rainfall_class,
    wind_text,
    _split_evidence,
    _route_disasters,
)


def _source_descriptor_dict(mode="manual"):
    return {
        "source_system": "MANUAL" if mode == "manual" else "CWA_API",
        "source_mode": mode,
        "source_locator": "人工輸入表單" if mode == "manual" else "O-A0002-001",
        "source_field": "rainfall_24hr",
        "source_record_id": "C0Z200",
        "observation_time": "2026-05-27T17:45:00+08:00",
        "fetched_at": "2026-05-27T17:50:00+08:00",
        "fallback_reason": None,
        "workflow_run_id": "RUN-20260527180000-ABC123",
    }


# ── 蒲福風級 ────────────────────────────────────────────────────

class TestBeaufortLevel:
    def test_boundaries(self):
        assert beaufort_level(0.2) == 0
        assert beaufort_level(0.3) == 1
        assert beaufort_level(10.7) == 5
        assert beaufort_level(10.8) == 6
        assert beaufort_level(17.1) == 7
        assert beaufort_level(17.2) == 8
        assert beaufort_level(32.6) == 11
        assert beaufort_level(32.7) == 12
        assert beaufort_level(50) == 12

    def test_none_and_negative(self):
        assert beaufort_level(None) is None
        assert beaufort_level(-1) is None
        assert beaufort_level("bad") is None


class TestWindText:
    def test_both(self):
        # 12.5 m/s → 6 級；18.6 m/s → 8 級（對照人工版蘭嶼）
        assert wind_text(12.5, 18.6) == "平均風6級、陣風8級"

    def test_no_mps_or_code(self):
        text = wind_text(12.5, 18.6)
        assert "m/s" not in text
        assert "WIND" not in text

    def test_missing(self):
        assert wind_text(None, None) == "統計中"
        assert wind_text(5.0, None) == "平均風3級"  # 3.4–5.4 m/s → 3 級


# ── 雨量分級 ────────────────────────────────────────────────────

class TestRainfallClass:
    def test_thresholds_24hr(self):
        assert rainfall_class(None, None, 79) == ""
        assert rainfall_class(None, None, 80) == "大雨"
        assert rainfall_class(None, None, 199) == "大雨"
        assert rainfall_class(None, None, 200) == "豪雨"
        assert rainfall_class(None, None, 349) == "豪雨"
        assert rainfall_class(None, None, 350) == "大豪雨"
        assert rainfall_class(None, None, 499) == "大豪雨"
        assert rainfall_class(None, None, 500) == "超大豪雨"

    def test_short_duration_triggers(self):
        assert rainfall_class(40, None, None) == "大雨"
        assert rainfall_class(None, 100, None) == "豪雨"
        assert rainfall_class(None, 200, None) == "大豪雨"

    def test_manual_reference_values(self):
        # 對照人工版：金針山 260mm → 豪雨；南鵝 184mm → 大雨
        assert rainfall_class(None, None, 260) == "豪雨"
        assert rainfall_class(None, None, 184) == "大雨"


class TestCleanEvidenceCodes:
    def test_strips_codes(self):
        assert "[EVD" not in clean_evidence_codes("停電 [EVD-20260527-FIRE-002]")

    def test_handles_empty(self):
        assert clean_evidence_codes("") == ""


# ── compose_markdown 整合 ──────────────────────────────────────

def _state_with_data():
    return {
        "run_id": "RUN-20260527180000-ABC123",
        "report_seq": 10,
        "d_state_vector": {"timestamp": "2026-05-27T17:50:00+08:00"},
        "raw_evidence": [
            {
                "source_type": "CWA_API",
                "content": {
                    "station_name": "金針山測站", "township": "金峰鄉",
                    "rainfall_1hr": 12.0, "rainfall_3hr": 67.0, "rainfall_24hr": 260.0,
                },
            },
            {
                "source_type": "CWA_API",
                "content": {
                    "station_name": "蘭嶼測站", "township": "蘭嶼鄉",
                    "wind_speed": 12.5, "gust_speed": 18.6, "wind_direction": 270,
                },
            },
            {
                "source_type": "Fire_Dept_Scraper",
                "content": {
                    "category": "停電", "department": "臺電臺東區處",
                    "content": "強風導致電線桿倒塌，影響約 1,240 戶停電 [EVD-20260527-FIRE-002]",
                },
            },
        ],
    }


class TestComposeMarkdown:
    def setup_method(self):
        self.md = compose_markdown(_state_with_data())

    def test_all_sections_present(self):
        # 範本A 改 Word 自動編號後，序號(壹/貳…)不再寫進 md，改以章節標題文字驗證八章到齊
        for title in ["災情簡要", "重點處置作為", "災害基本資料", "應變作為",
                      "撤離及收容情形", "災情統計", "出動救災", "支援縣市應變處理情形"]:
            assert f"## {title}" in self.md

    def test_title_is_h1_with_seq(self):
        assert self.md.startswith("# 臺東縣災害應變中心處置報告內容(第十報-18時)")
    def test_chapter_headings_use_markdown_syntax(self):
        # 章節用 ##、子節用 ###；序號交給範本A Word 多層級清單，md 不含文字序號
        assert "## 災情簡要" in self.md
        assert "### 上班、上課情形" in self.md
        assert "## 壹、" not in self.md
        assert "### 一、" not in self.md

    def test_rainfall_classification(self):
        # 金針山 24h 260mm → 豪雨
        assert "豪雨" in self.md
        assert "金峰鄉金針山測站" in self.md

    def test_wind_is_beaufort_text_no_codes(self):
        assert "平均風6級、陣風8級" in self.md
        assert "m/s" not in self.md
        assert "WIND-" not in self.md

    def test_no_evidence_codes_anywhere(self):
        assert "[EVD" not in self.md

    def test_no_reference_section(self):
        assert "參考來源" not in self.md

    def test_case_control_strips_codes(self):
        # 案件內容應保留災情敘述但去除 EVD
        assert "影響約 1,240 戶停電" in self.md
        assert "停電" in self.md

    def test_lifeline_three_rows_with_placeholders(self):
        assert "| 自來水 | 未提供 | 未提供 | 未提供 |" in self.md
        assert "| 電信（市話） | 未提供 | 未提供 | 未提供 | 未提供 |" in self.md
        for item in ["電力", "自來水", "電信"]:
            assert item in self.md

    def test_evacuation_placeholder_with_time(self):
        assert "未提供疏散撤離資料，待確認" in self.md
        assert "17時50分" in self.md

    def test_rescue_matrix_has_all_townships(self):
        for town in TAITUNG_TOWNSHIPS:
            assert town in self.md
        # 縱向單位
        for unit in ["消防(人)", "義消(車)", "國軍(人)", "海巡(車)"]:
            assert unit in self.md

    def test_work_school_placeholder(self):
        assert "未提供停班停課通報，待確認。" in self.md


class TestComposerSourceTransfer:

    def test_source_is_preserved_and_visible_markdown_is_identical(self):
        baseline_state = _state_with_data()
        sourced_state = deepcopy(baseline_state)
        for evidence in sourced_state["raw_evidence"]:
            evidence["source"] = _source_descriptor_dict()

        markdown, sources = compose_markdown_with_sources(sourced_state)
        rainfall, _, _ = _split_evidence(sourced_state["raw_evidence"])

        assert markdown == compose_markdown(baseline_state)
        assert rainfall[0]["_evidence_source"] == _source_descriptor_dict()
        assert sources == [_source_descriptor_dict()]


# ── 參章雨量/風速表：僅列前 5 大 ────────────────────────────────

def _weather_state(evidence):
    return {"run_id": "RUN-X", "report_seq": 1, "raw_evidence": evidence}


def _rain_evd(name, mm):
    return {"source_type": "CWA_API",
            "content": {"station_name": name, "township": "臺東市", "rainfall_24hr": mm}}


def _wind_evd(name, ws, gs):
    return {"source_type": "CWA_API",
            "content": {"station_name": name, "township": "臺東市",
                        "wind_speed": ws, "gust_speed": gs}}


class TestWeatherTopN:
    def test_rainfall_top5_desc_with_note(self):
        # 7 站：150~450mm → 只列最大 5 站（450..250），150/200 兩站被截掉
        md = compose_markdown(_weather_state(
            [_rain_evd(f"雨站{i}", float(100 + i * 50)) for i in range(1, 8)]
        ))
        for name in ["雨站7", "雨站6", "雨站5", "雨站4", "雨站3"]:
            assert name in md
        assert "雨站2" not in md
        assert "雨站1" not in md
        # 降冪順序
        idx = [md.index(f"雨站{i}") for i in (7, 6, 5, 4, 3)]
        assert idx == sorted(idx)
        assert "僅列前5大測站，其餘2站略" in md

    def test_wind_top5_gust_first_then_avg(self):
        # 陣風優先降冪、同陣風比平均風；雙 None 排最後被截掉
        md = compose_markdown(_weather_state([
            _wind_evd("風站1", 5.0, 8.0),
            _wind_evd("風站2", 6.0, 20.0),
            _wind_evd("風站3", 12.0, 15.0),
            _wind_evd("風站4", 4.0, 18.0),
            _wind_evd("風站5", 9.0, 17.0),
            _wind_evd("風站6", 10.0, 17.0),   # 同陣風 17，平均風較大 → 排 風站5 前
            _wind_evd("風站7", None, None),   # 缺值 → 最後
        ]))
        # 期望排序：風站2(20) > 風站4(18) > 風站6(17,10) > 風站5(17,9) > 風站3(15)
        idx = [md.index(f"風站{i}") for i in (2, 4, 6, 5, 3)]
        assert idx == sorted(idx)
        assert "風站1" not in md
        assert "風站7" not in md
        assert "僅列前5大測站，其餘2站略" in md

    def test_no_note_when_five_or_fewer(self):
        md = compose_markdown(_weather_state(
            [_rain_evd(f"雨站{i}", float(100 * i)) for i in range(1, 6)]
            + [_wind_evd("風站1", 9.0, 15.0)]
        ))
        for i in range(1, 6):
            assert f"雨站{i}" in md
        assert "僅列前" not in md


class TestComposeEmptyState:
    """空 state 也應產出完整骨架（不拋例外）。"""

    def test_empty_state_full_skeleton(self):
        md = compose_markdown({})
        for title in ["災情簡要", "重點處置作為", "災害基本資料", "應變作為",
                      "撤離及收容情形", "災情統計", "出動救災", "支援縣市應變處理情形"]:
            assert f"## {title}" in md
        assert "[EVD" not in md

    def test_narrative_injected_and_cleaned(self):
        md = compose_markdown(
            {}, narrative="本縣因颱風侵襲一級開設 [EVD-X-FIRE-001]。"
        )
        assert "本縣因颱風侵襲一級開設" in md
        assert "[EVD" not in md


# ── category → 章節 路由 ────────────────────────────────────────

def _disaster(category, content, department="某單位"):
    return {
        "source_type": "Fire_Dept_Scraper",
        "content": {"category": category, "content": content, "department": department},
    }


class TestRouteDisasters:
    """_route_disasters 純函式：匹配分類進 routed、其餘進 cases。"""

    def test_matched_categories_routed(self):
        disasters = [
            {"category": "水位警戒", "content": "太麻里溪溢堤"},
            {"category": "交通運輸(道路)", "content": "臺9線中斷"},
            {"category": "維生管線(電力)", "content": "1240戶停電"},
            {"category": "重要即時訊息", "content": "一級開設"},
        ]
        routed, cases = _route_disasters(disasters)
        assert "river" in routed and "traffic" in routed
        assert "power" in routed and "important_msg" in routed
        assert cases == []

    def test_unmatched_category_falls_to_cases(self):
        routed, cases = _route_disasters([{"category": "土石流警戒", "content": "X"}])
        assert routed == {}
        assert len(cases) == 1

    def test_empty(self):
        assert _route_disasters([]) == ({}, [])
        assert _route_disasters(None) == ({}, [])


class TestCategoryRoutingInReport:
    """整合：路由事件填進對應章節、且不重複出現在案件管制。"""

    def setup_method(self):
        state = {
            "run_id": "RUN-20260527180000-ABC123",
            "report_seq": 1,
            "d_state_vector": {"timestamp": "2026-05-27T17:50:00+08:00"},
            "raw_evidence": [
                _disaster("水位警戒", "太麻里溪右岸溢堤，搶修中", "卑南鄉公所"),
                _disaster("交通運輸(道路)", "臺9線350K雙向中斷", "公路局"),
                _disaster("維生管線(電力)", "影響約1240戶停電", "臺電臺東區處"),
                _disaster("重要即時訊息", "本縣一級開設", "災防辦"),
                _disaster("土石流警戒", "延平鄉聯外道路中斷", "延平鄉公所"),
            ],
        }
        self.md = compose_markdown(state)

    def test_river_event_in_section_1(self):
        # 河川水位章節應出現實際事件、而非「六、河川水位：無」
        assert "太麻里溪右岸溢堤" in self.md
        assert "### 六、河川水位：無" not in self.md

    def test_traffic_event_in_section_1(self):
        assert "臺9線350K雙向中斷" in self.md
        # 有交通事件時不應再出現「海運：無…」整行預設
        assert "海運：無　　空運：無" not in self.md

    def test_lifeline_power_note(self):
        assert "影響約1240戶停電" in self.md

    def test_important_message_routed(self):
        assert "本縣一級開設" in self.md
        assert "### 二、重要即時訊息：無" not in self.md

    def test_unmatched_stays_in_case_control(self):
        # 土石流警戒未匹配 → 案件管制表
        assert "延平鄉聯外道路中斷" in self.md

    def test_routed_events_not_duplicated_in_case_control(self):
        # 已路由事件不應出現在案件管制表列（| 編號 | 類別 | …）
        assert "| 水位警戒 |" not in self.md
        assert "| 交通運輸(道路) |" not in self.md
        # 但未路由的土石流警戒應在案件管制
        assert "| 土石流警戒 |" in self.md


class TestTrafficSummaryInSection1:
    """DB 回溯帶 traffic_summary（壹.六交通一行摘要）→ 印摘要、不再傾倒 routed 全文；
    無 traffic_summary → 維持 routed 事件逐筆（向後相容，live/golden 零回歸）。"""

    def test_traffic_summary_replaces_routed_dump(self):
        state = {
            "run_id": "20241002150000", "report_seq": 21,
            "d_state_vector": {"timestamp": "2024-10-02T15:00:00+08:00"},
            "traffic_summary": "　　道路：計 4 處實施封閉或管制（建設處；詳見陸、三交通災情）。\n　　鐵路：南迴線全線停駛",
            "raw_evidence": [
                _disaster("交通運輸(道路)", "臺9線350K雙向中斷不應整段出現在壹", "公路局"),
            ],
        }
        md = compose_markdown(state)
        assert "道路：計 4 處實施封閉或管制" in md
        assert "鐵路：南迴線全線停駛" in md
        # 有摘要時，routed 道路全文不再傾倒進壹.六
        assert "臺9線350K雙向中斷不應整段出現在壹" not in md.split("## 貳")[0]

    def test_routed_traffic_kept_when_no_summary(self):
        # 無 traffic_summary（live 流程）→ routed 事件仍逐筆列（向後相容）
        state = {
            "run_id": "x", "report_seq": 1,
            "d_state_vector": {"timestamp": "2026-05-27T17:50:00+08:00"},
            "raw_evidence": [_disaster("交通運輸(道路)", "臺9線350K雙向中斷", "公路局")],
        }
        md = compose_markdown(state)
        assert "臺9線350K雙向中斷" in md


# ── 全章節對齊（結構化欄位 → 真值渲染）──────────────────────────

class TestElectricityFromDbStructured:
    """DB 看板回溯：無 lifeline_rows、有 electricity 結構列時，維生管線電力列取 DB 數值＋備註。"""

    def test_power_row_uses_electricity_numbers(self):
        state = {
            "run_id": "20241002150000", "report_seq": 21,
            "d_state_vector": {"timestamp": "2024-10-02T15:00:00+08:00"},
            "electricity": {"單位別": "台灣電力公司臺東區營業處", "影響數目": "8075",
                            "搶修完成": "8075", "尚待修復": "0", "備註": "目前各鄉鎮停電已恢復正常"},
            "raw_evidence": [],
        }
        md = compose_markdown(state)
        # 電力列數值取自 DB 結構表（非 0 骨架），備註取結構表文字
        assert "| 電力 | 8075 | 8075 | 0 |" in md
        assert "目前各鄉鎮停電已恢復正常" in md

    def test_power_row_falls_back_to_zero_without_electricity(self):
        state = {
            "run_id": "x", "report_seq": 1,
            "d_state_vector": {"timestamp": "2024-10-02T15:00:00+08:00"},
            "raw_evidence": [],
        }
        md = compose_markdown(state)
        assert "| 電力 | 未提供 | 未提供 | 未提供 |" in md


class TestStructuredSectionsRendered:
    """回放帶入結構化欄位時，肆/伍/陸/柒 與參.三/四/五 渲染真實數據（非全 0）。"""

    def setup_method(self):
        state = {
            "run_id": "20241002150000",
            "report_seq": 21,
            "d_state_vector": {"timestamp": "2024-10-02T15:00:00+08:00"},
            "warning_zone": "劃定本縣向陽山區為禁止進入範圍。",
            "summary_power": "目前各鄉鎮停電已恢復正常。",
            "fisher_relocation": "漁工已全數安置完畢。",
            "river_levels": [{"河川名稱": "卑南溪", "水位站名稱": "台東大橋",
                              "警戒值": 27.9, "最高水位": 29.1}],
            "flooding": [{"鄉鎮市": "臺東市", "淹水地點": "中華路", "開始淹水時間": "10/02 10:00",
                          "最深cm": 30, "消退時間": "10/02 12:00", "備註": ""}],
            "water_facility": [{"單位別": "建設處", "設施名稱": "堤防", "設施地點": "卑南溪",
                                "損壞情形": "局部沖刷", "發生時間": "", "修復時間": "", "備註": ""}],
            "emergency_setup": [{"類別": "一級開設", "成立數": 16, "鄉鎮市名稱": "全縣16鄉鎮市"}],
            "debris_flow": [{"警戒色": "黃色", "鄉鎮市": "延平鄉", "村里": "", "數量": 150}],
            "climbing_liaison": [{"未上山件次": 36, "未上山人數": 137,
                                  "已入山件次": 32, "已入山人數": 182,
                                  "已下山件次": 32, "已下山人數": 182,
                                  "正下山件次": 0, "正下山人數": 0,
                                  "就地避難件次": 0, "就地避難人數": 0,
                                  "尚未聯繫件次": 0, "尚未聯繫人數": 0}],
            "evacuation_rows": [{"鄉鎮市": "金峰鄉", "村里": "新興村", "地點": "新興村",
                                 "預計撤離": 136, "實際撤離": 136, "累計撤離": 136,
                                 "撤離時間": "2024-09-30 18:00", "收容處所": "測試收容所乙", "備註": ""}],
            "shelter_rows": [{"鄉鎮市": "臺東市", "收容場所": "測試收容所甲",
                              "收容男": 1, "收容女": 0, "收容合計": 1,
                              "聯絡人": "李某", "聯絡電話": "0900"}],
            "casualty_rows": [{"鄉鎮市別": "蘭嶼鄉", "死亡": 0, "失蹤": 0, "受傷": 19,
                               "備註": "檢傷三級11人"}],
            "lifeline_rows": [{"單位別": "電力", "影響數目": 9333, "搶修完成": 8659,
                               "尚待修復": 674, "備註": "各鄉鎮停電已恢復正常"}],
            "traffic_incidents": [{"類別": "道路", "內容": "197縣道25~36K封閉中", "來源單位": "公路局"}],
            "equipment_dispatch": [{"鄉鎮市": "臺東市", "受困人數": 0, "搶救人數": 5,
                                    "送水次": 0, "消防人": 78, "消防車": 37,
                                    "義消人": 0, "義消車": 0, "民間人": 0, "民間車": 0,
                                    "警察人": 0, "警察車": 0, "義警人": 0, "義警車": 0,
                                    "民防人": 0, "民防車": 0, "國軍人": 0, "國軍車": 0,
                                    "海巡人": 0, "海巡車": 0}],
            "raw_evidence": [],
        }
        self.md = compose_markdown(state)

    def test_emergency_setup_real_numbers(self):
        assert "全縣16鄉鎮市" in self.md

    def test_debris_flow_section(self):
        assert "土石流警戒區發佈情形" in self.md
        assert "延平鄉" in self.md

    def test_climbing_real_numbers(self):
        assert "經勸導未上山" in self.md
        assert "137" in self.md  # 未上山人數

    def test_fisher_and_river_and_flood_and_water(self):
        assert "漁工已全數安置完畢。" in self.md
        assert "卑南溪" in self.md and "29.1" in self.md      # 參.三 河川水位表
        assert "地區淹水情形" in self.md and "中華路" in self.md
        assert "水利設施損害搶修情形" in self.md

    def test_casualty_real_numbers(self):
        # 陸.一 受傷數應為實數 19，而非寫死 0
        assert "| 蘭嶼鄉 | 0 | 0 | 19 |" in self.md

    def test_lifeline_real_numbers(self):
        assert "9333" in self.md and "8659" in self.md and "674" in self.md

    def test_traffic_incidents_section(self):
        assert "交通災情狀況" in self.md
        assert "197縣道25~36K封閉中" in self.md

    def test_equipment_real_numbers_and_total(self):
        # 柒 出動裝備：臺東市消防 78 人；合計列應加總
        assert "| 臺東市 |" in self.md
        assert "78" in self.md
        assert "| 合計 |" in self.md

    def test_warning_zone_in_section_1_and_4(self):
        assert "劃定本縣向陽山區為禁止進入範圍。" in self.md


class TestWorkSchoolRoutedNoContradiction:
    """停班停課路由事件：壹.二／肆.六 顯示事件本身，不再硬接『正常上班』官話（消矛盾）。"""

    def setup_method(self):
        state = {
            "run_id": "RUN-20260527180000-ABC123",
            "report_seq": 1,
            "d_state_vector": {"timestamp": "2026-05-27T17:50:00+08:00"},
            "raw_evidence": [
                _disaster("停班停課", "本縣今日停止上班、停止上課", "人事處"),
            ],
        }
        self.md = compose_markdown(state)

    def test_event_text_shown(self):
        assert "本縣今日停止上班、停止上課" in self.md

    def test_no_normal_placeholder_when_suspended(self):
        # 有停班停課事件時，全文不應再出現「正常上班、正常上課」官話（壹.二 與 肆.六 皆然）
        assert "本縣今日正常上班、正常上課。" not in self.md

    def test_suspended_event_not_in_case_control(self):
        # 已路由到 work_school，不應落入貳.一 案件管制表
        assert "| 停班停課 |" not in self.md


class TestWorkSchoolPlaceholderWhenNormal:
    """無停班停課事件時，壹.二／肆.六 均標示資料待確認。"""

    def test_placeholder_kept_without_event(self):
        md = compose_markdown({
            "run_id": "RUN-20260527180000-ABC123",
            "report_seq": 1,
            "d_state_vector": {"timestamp": "2026-05-27T17:50:00+08:00"},
            "raw_evidence": [_disaster("停電", "1240戶停電", "臺電")],
        })
        assert "未提供停班停課通報，待確認。" in md


def test_section6_power_dual_remark():
    """陸.二 電力備註雙軌：自由文字仍停電 N≠結構表尚待修復 → 並陳待人工確認。"""
    from backend.services.report_composer import _power_dual_remark
    elec = {"影響數目": "8075", "搶修完成": "8075", "尚待修復": "0", "備註": "已恢復正常"}
    r = _power_dual_remark(elec, "台電通報仍停電320戶搶修中", "台電", "預設官話")
    assert "結構表仍停電 0 戶" in r and "320" in r and "待人工確認" in r
    # 一致（仍停電 0）→ 用結構表備註
    assert _power_dual_remark(elec, "仍停電0戶已恢復", "台電", "預設官話") == "已恢復正常"
    # 無自由文字 → 用結構表備註
    assert _power_dual_remark(elec, "", "", "預設官話") == "已恢復正常"


# ── DEVLOG-046：前5選擇 helpers（與 Agent B 評分口徑共用）───────

def test_top_rainfall_rows_sorts_by_amount_desc_and_caps():
    from backend.services.report_composer import WEATHER_TOP_N, top_rainfall_rows
    rows = [{"station_name": f"S{i}", "rainfall_24hr": float(i)} for i in range(8)]
    out = top_rainfall_rows(rows)
    assert len(out) == WEATHER_TOP_N
    assert [r["rainfall_24hr"] for r in out] == [7.0, 6.0, 5.0, 4.0, 3.0]
    # 24hr 缺 → 退 3hr/1hr 擇一
    mixed = [{"station_name": "A", "rainfall_3hr": 90.0}, {"station_name": "B", "rainfall_24hr": 10.0}]
    assert top_rainfall_rows(mixed)[0]["station_name"] == "A"


def test_top_wind_rows_gust_priority_and_missing_last():
    from backend.services.report_composer import top_wind_rows
    rows = [
        {"station_name": "缺值", "wind_speed": None, "gust_speed": None},
        {"station_name": "強陣風", "wind_speed": 5.0, "gust_speed": 20.0},
        {"station_name": "強平均", "wind_speed": 15.0, "gust_speed": 18.0},
        {"station_name": "零風", "wind_speed": 0.0, "gust_speed": 0.0},
    ]
    out = top_wind_rows(rows)
    assert [r["station_name"] for r in out[:2]] == ["強陣風", "強平均"]  # 陣風優先
    assert out[-1]["station_name"] == "缺值"  # 缺值排最後（0.0 不被當缺值）


# ── 柒章 EMIC A3 縣級總量備援（2026-07-20 方案B）────────────────────

class TestSection7CountyTotal:
    _COUNTY_TOTAL = {
        "鄉鎮市": "臺東縣（EMIC）", "受困人數": 1, "搶救人數": 2, "送水次": 3,
        "消防人": 500, "消防車": 215, "國軍人": 31, "國軍車": 3,
        "rpt_time": "2026-07-10T06:12:10",
    }

    def _md(self, **kwargs):
        from backend.services.report_composer import _section_7
        return _section_7(**kwargs)

    def test_county_total_fills_total_row_with_source_note(self):
        md = self._md(equipment_dispatch=None, county_total=self._COUNTY_TOTAL)
        total_line = next(l for l in md.splitlines() if l.startswith("| 合計"))
        for value in ("| 1 |", "| 2 |", "| 3 |", "| 500 |", "| 215 |", "| 31 |"):
            assert value in total_line
        assert "（合計來源：EMIC A3 出動人車裝備通報表，僅縣級總量）" in md
        # 縣級總量不能當成各鄉鎮零出動的證據。
        for town in TAITUNG_TOWNSHIPS:
            town_line = next(l for l in md.splitlines() if l.startswith(f"| {town}"))
            assert set(c.strip() for c in town_line.split("|")[2:-1]) == {"未提供"}

    def test_no_data_at_all_is_explicitly_missing(self):
        md = self._md(equipment_dispatch=None, county_total=None)
        total_line = next(l for l in md.splitlines() if l.startswith("| 合計"))
        assert set(c.strip() for c in total_line.split("|")[2:-1]) == {"未提供"}
        assert "不代表無出動" in md
        assert "EMIC" not in md

    def test_board_rows_take_precedence_over_county_total(self):
        """看板有鄉鎮列時 county_total 應被忽略（雙保險，正常流程不會同時給）。"""
        rows = [{"鄉鎮市": "臺東市", "受困人數": 0, "搶救人數": 1, "送水次": 0,
                 "消防人": 17, "消防車": 8}]
        md = self._md(equipment_dispatch=rows, county_total=self._COUNTY_TOTAL)
        assert "EMIC" not in md
        town_line = next(l for l in md.splitlines() if l.startswith("| 臺東市"))
        assert "| 17 |" in town_line
        assert "| 0 | 1 | 0 |" in town_line
        total_line = next(l for l in md.splitlines() if l.startswith("| 合計"))
        assert set(c.strip() for c in total_line.split("|")[2:-1]) == {"資料未齊"}
        assert sum(
            1 for line in md.splitlines()
            if any(line.startswith(f"| {town}") for town in TAITUNG_TOWNSHIPS)
        ) == 16


# ── DEVLOG-059：氣象備援正文新鮮度警語（差距表 C18）────────

class TestWeatherFreshnessNotice:
    """備援命中時參章要標資料時間；即時資料一個字都不能多。"""

    @staticmethod
    def _state(rainfall_freshness=None, wind_freshness=None):
        rain = {
            "station_id": "C0S66",
            "station_name": "臺東",
            "township": "臺東市",
            "rainfall_1hr": 11.0,
            "rainfall_24hr": 55.0,
            "obs_time": "2026-08-28T05:10:00+08:00",
        }
        wind = {
            "station_id": "466990",
            "station_name": "成功",
            "township": "成功鎮",
            "wind_speed": 8.1,
            "gust_speed": 14.0,
            "obs_time": "2026-08-28T05:10:00+08:00",
        }
        if rainfall_freshness:
            rain["data_freshness"] = rainfall_freshness
        if wind_freshness:
            wind["data_freshness"] = wind_freshness
        return [
            {"source_type": "CWA_API", "content": rain},
            {"source_type": "CWA_API", "content": wind},
        ]

    def _section(self, **kwargs):
        from backend.services.report_composer import _section_3, _split_evidence

        rainfall, wind, _ = _split_evidence(self._state(**kwargs))
        return _section_3(rainfall, wind)

    def test_live_data_has_no_notice(self):
        section = self._section()
        assert "備援" not in section

    def test_fallback_adds_data_time_notice(self):
        section = self._section(rainfall_freshness="fallback", wind_freshness="fallback")
        assert section.count("歷史觀測備援") == 2      # 雨量、風速各一次
        assert "2026-08-28T05:10:00+08:00" in section
        assert "非本報時點即時觀測值" in section

    def test_stale_notice_says_expired(self):
        section = self._section(rainfall_freshness="stale", wind_freshness="stale")
        assert "過期備援" in section

    def test_notice_is_per_subsection(self):
        """只有雨量走備援時，風速那節不得被連坐標成備援。"""
        section = self._section(rainfall_freshness="fallback")
        assert section.count("歷史觀測備援") == 1
        head, tail = section.split("### 二、風速", 1)
        assert "歷史觀測備援" in head
        assert "歷史觀測備援" not in tail
