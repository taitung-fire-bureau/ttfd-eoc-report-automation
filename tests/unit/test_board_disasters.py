"""build_current_disasters 測試（DEVLOG-044：A2 主資料源改看板 DB）。

驗證：最新事件選定、(type,unit) 取最新去重、HTML 清理、空內容過濾、
欄位映射（category/content/department/timestamp）、上限截斷。
"""
from __future__ import annotations

from backend.services.board_export import build_current_disasters


def _tables(eventdetail):
    return {
        "eventheader": [
            {"id": 44, "title": "舊颱風", "addtime": "2026-06-01 00:00:00"},
            {"id": 45, "title": "巴威颱風災害應變中心", "addtime": "2026-07-09 19:50:06"},
        ],
        "eventtype": [
            {"id": 1, "type": "停班停課"},
            {"id": 2, "type": "交通運輸(道路)"},
        ],
        "unit": [
            {"id": 10, "unit": "人事處"},
            {"id": 11, "unit": "交通及養護工程處"},
        ],
        "eventdetail": eventdetail,
    }


def test_latest_event_only_and_field_mapping():
    tables = _tables([
        {"header_id": 45, "type_id": 1, "unit_id": 10,
         "content": "蘭嶼、綠島停止上班上課。", "addtime": "2026-07-10 23:59:59"},
        {"header_id": 44, "type_id": 1, "unit_id": 10,  # 舊事件 → 排除
         "content": "舊事件公告", "addtime": "2026-06-01 01:00:00"},
    ])
    out = build_current_disasters(tables)
    assert len(out) == 1
    assert out[0] == {
        "category": "停班停課",
        "content": "蘭嶼、綠島停止上班上課。",
        "department": "人事處",
        "timestamp": "2026-07-10 23:59:59",
    }


def test_dedup_latest_per_type_unit_and_html_cleanup():
    tables = _tables([
        {"header_id": 45, "type_id": 2, "unit_id": 11,
         "content": "一、管制:1處<br />", "addtime": "2026-07-10 10:00:00"},
        {"header_id": 45, "type_id": 2, "unit_id": 11,  # 同 (type,unit) 較新 → 採用
         "content": "一、管制:<b>3處</b><br />", "addtime": "2026-07-10 20:00:00"},
        {"header_id": 45, "type_id": 2, "unit_id": 10,  # 不同 unit → 各自保留
         "content": "道路正常", "addtime": "2026-07-10 09:00:00"},
    ])
    out = build_current_disasters(tables)
    assert len(out) == 2
    assert out[0]["timestamp"] == "2026-07-10 20:00:00"  # addtime 降冪
    assert "3處" in out[0]["content"] and "<" not in out[0]["content"]  # HTML 已清
    assert out[1]["department"] == "人事處"


def test_empty_content_filtered_and_unknown_ids():
    tables = _tables([
        {"header_id": 45, "type_id": 2, "unit_id": 11,
         "content": "<br /> ", "addtime": "2026-07-10 10:00:00"},  # 清完為空 → 濾掉
        {"header_id": 45, "type_id": 99, "unit_id": 98,
         "content": "未知分類內容", "addtime": "2026-07-10 11:00:00"},
    ])
    out = build_current_disasters(tables)
    assert len(out) == 1
    assert out[0]["category"] == "未分類"
    assert out[0]["department"] == "未標註單位"


def test_limit_caps_output():
    rows = [
        {"header_id": 45, "type_id": 1, "unit_id": 1000 + i,
         "content": f"內容{i}", "addtime": f"2026-07-10 0{i % 10}:00:00"}
        for i in range(10)
    ]
    out = build_current_disasters(_tables(rows), limit=3)
    assert len(out) == 3


def test_no_event_returns_empty():
    assert build_current_disasters({"eventheader": []}) == []
