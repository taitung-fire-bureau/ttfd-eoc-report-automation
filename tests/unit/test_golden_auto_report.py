# -*- coding: utf-8 -*-
"""golden_auto_report.build_state 最小測試：確認各分頁正確帶入 composer 吃得下的
category / wind_speed，且不依賴實際災情資料（臨時 xlsx 自建）。"""
from __future__ import annotations

from openpyxl import Workbook

from backend.scripts.build_golden_template import SHEETS
from backend.scripts import golden_auto_report as gar


def _make_golden(tmp_path):
    """用 SHEETS 既定欄位建一個最小 golden xlsx（seq=1）。"""
    wb = Workbook()
    wb.remove(wb.active)
    rows = {
        "報次總表": [[1, "第一報", "113/09/29 23:00", "113/09/30 00:00",
                    "災情簡要敘述測試", "二級開設", "蘭嶼鄉停班停課", "", "", "", "", "", "", "", "x.docx"]],
        "風速": [[1, "蘭嶼鄉", "", 7, 10, ""]],
        "撤離": [[1, "金峰鄉", "新興村", "新興村", 136, 136, 136, "2024-09-30 18:00", "測試收容所乙", "洗腎1"]],
        "收容": [[1, "", "臺東市", "測試收容所甲", "2024-09-30 14:00", "", 1, 0, 1, "李某", "0900"]],
        "交通災情": [[1, "道路", "197縣道封閉", "建設處"],
                   [1, "船舶", "臺東-綠島停駛", "交觀處"]],
        "案件管制": [[1, "1020001", "路樹倒塌", "臺東市公所", "處理中", ""]],
    }
    for name, (_t, cols, _r, _c) in SHEETS.items():
        ws = wb.create_sheet(name)
        ws.append(cols)
        for row in rows.get(name, []):
            ws.append(row)
    p = tmp_path / "mini_golden.xlsx"
    wb.save(p)
    return p


def test_build_state_routes_categories(tmp_path):
    xlsx = _make_golden(tmp_path)
    state = gar.build_state(xlsx, seq=1, event="測試")

    cats = [e["content"].get("category") for e in state["raw_evidence"]
            if e.get("source_type") == "Fire_Dept_Scraper"]
    # 大眾運輸(船舶) → 壹.六 routed evidence；案件管制 → catch-all evidence
    assert gar._TRAFFIC_OTHER in cats         # 船舶 → 其他交通（壹.六）
    assert "路樹倒塌" in cats                  # 案件管制 catch-all（原始災情類別）
    # 撤離/收容/道路交通 已改走結構化欄位，不再是 evidence
    assert "疏散撤離" not in cats
    assert "收容安置" not in cats

    # 結構化表格章節（全章節對齊）：撤離/收容/道路交通 進專屬欄位
    assert state["evacuation_rows"] and state["evacuation_rows"][0]["鄉鎮市"] == "金峰鄉"
    assert state["shelter_rows"] and state["shelter_rows"][0]["收容場所"] == "測試收容所甲"
    assert state["traffic_incidents"] and state["traffic_incidents"][0]["類別"] == "道路"

    # 風速：級 → m/s（7 級 → 約 15.5 m/s）
    winds = [e["content"] for e in state["raw_evidence"]
             if "wind_speed" in e.get("content", {})]
    assert winds and winds[0]["wind_speed"] > 0

    # 報次總表欄位帶入
    assert state["work_school"] == "蘭嶼鄉停班停課"
    assert state["compiled_time"].startswith("2024-09-30")
    assert state["_narrative"] == "災情簡要敘述測試"


def test_build_state_empty_seq_is_safe(tmp_path):
    """不存在的報次 → raw_evidence 空、不爆錯（真空安全）。"""
    xlsx = _make_golden(tmp_path)
    state = gar.build_state(xlsx, seq=99, event="測試")
    assert state["raw_evidence"] == []
    assert state["work_school"] == ""
