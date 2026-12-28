"""Unit tests for `_extract_isolated_area` in docs/golden_sample/_extract_content.py.

TODO-F4（lifecycle test 衍生）。
此模組位在 docs/ 下不在 PYTHONPATH，採 importlib 動態載入。

關鍵設計（見 _extract_content.py 內 _extract_isolated_area docstring）：
- 句型 A（關鍵字 → 數字）+ 句型 B（數字 → 關鍵字）兩種都支援
- 預備性敘述（易成 / 物資儲存 / 已備妥 等）必須排除
- 預備上下文只查「同一句子」內（；。\n 為分隔），跨句不算
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_EXTRACT_MODULE_PATH = _PROJECT_ROOT / "docs" / "golden_sample" / "_extract_content.py"


@pytest.fixture(scope="module")
def extractor():
    spec = importlib.util.spec_from_file_location("extract_content", _EXTRACT_MODULE_PATH)
    assert spec and spec.loader, "cannot load _extract_content.py"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._extract_isolated_area


@pytest.mark.parametrize(
    "description,text,expected",
    [
        # 排除：預備性 / 靜態行政分類
        ("總計N處孤島地區（預備）", "對於台東縣總計16處孤島地區民生物資儲存", None),
        ("易成孤島（預防）", "針對警戒區及易成孤島地區，預為規劃", None),
        ("已備妥（預備）", "本縣計有7鄉鎮16處孤島地區,已備妥糧食", None),
        # 作業性：兩種句型都接受
        ("作業性 KW 前 NUM", "孤島區 5 處待救援", 5),
        ("作業性 KW:NUM", "失聯：4 村", 4),
        ("尚有 N 處孤島", "目前尚有 3 處孤島地區尚未恢復通訊", 3),
        ("目前共有 N 處（NUM 在引導詞後）", "目前共有 3 處孤島，已調派直升機", 3),
        ("截至 + 新增 + 個部落", "截至今日下午 6 時，新增 2 個部落失聯", 2),
        # 混合：跨句不應被前一句的預備詞拖累
        ("跨句混合：先預防後作業", "針對易成孤島地區預為規劃；目前現有 2 處孤島待救", 2),
        # 無關文字不應誤抓
        ("無孤島不抽", "目前無任何災情，本鄉公所一切正常運作", None),
        ("空字串", "", None),
    ],
)
def test_extract_isolated_area(extractor, description, text, expected):
    assert extractor(text) == expected, description


def test_extract_isolated_area_skips_prevention_returns_none_for_legacy_173_samples(
    extractor,
):
    """歷史 173 份樣本均為預備性敘述，作業性命中應為 0。

    此回歸測試確保新加的預備上下文排除有效；若未來補入作業性樣本，需更新此基線。
    """
    extract_root = _PROJECT_ROOT / "歷年處置報告" / "_extracted"
    if not extract_root.exists():
        pytest.skip("歷年處置報告/_extracted/ 不存在（本機限定資料）")
    import json
    hit = 0
    samples_checked = 0
    for fp in extract_root.glob("SK_*.json"):
        with fp.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if extractor("\n".join(data.get("paragraphs", []))) is not None:
            hit += 1
        samples_checked += 1
    assert samples_checked > 0, "extracted samples missing"
    assert hit == 0, (
        f"歷史樣本應為 0 作業性命中（預備性敘述為主），實際 {hit}/{samples_checked}。"
        "若新增作業性樣本，請更新此測試基線並於 02_thresholds.md 註記。"
    )
