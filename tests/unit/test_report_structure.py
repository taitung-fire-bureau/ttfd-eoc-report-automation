"""章／節／欄切分（`backend/services/report_structure.py`）單元測試（階段 9）。

重點放在三件容易安靜出錯的事：
①兩種章標題格式都要認得（現行 composer 有「壹、」，巴威保存版沒有）；
②同名列／同名標籤不得互相覆蓋（覆蓋＝那幾格根本沒被比對到，而報表看起來正常）；
③空值的各種寫法要收斂，否則「無」與「—」會製造整片假差異。
"""
from __future__ import annotations

import pytest

from backend.services import report_structure as rs


# ── 章標題辨識 ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "title, expected",
    [
        ("壹、災情簡要（資料來源：災情看板）", "壹"),
        ("災情簡要（資料來源：災情看板）", "壹"),
        ("貳、重點處置作為（資料來源：本縣災害主管機關）", "貳"),
        ("重點處置作為", "貳"),
        ("參、災害基本資料", "參"),
        ("肆、應變作為", "肆"),
        ("伍、撤離及收容情形", "伍"),
        ("陸、災情統計", "陸"),
        ("柒、出動救災人員及裝備情形", "柒"),
        ("捌、支援縣市應變處理情形", "捌"),
    ],
)
def test_canonical_chapter_accepts_both_title_formats(title, expected):
    """有沒有「壹、」前綴都要對回同一個章代號——這正是本階段要比對的兩份格式。"""
    assert rs.canonical_chapter(title)[0] == expected


def test_canonical_chapter_returns_none_for_unknown_title():
    """認不出來就回 None，**不落到最近的一章**：錯配章節比認不出來嚴重得多。"""
    assert rs.canonical_chapter("玖、外星人入侵")[0] is None
    assert rs.canonical_chapter("")[0] is None


def test_canonical_chapter_keeps_numeral_when_title_unrecognized():
    """標題認不出來但序號合法時採用序號（保守回退，不猜標題）。"""
    chapter_no, title = rs.canonical_chapter("陸、某個沒見過的小節名")
    assert chapter_no == "陸"
    assert "某個沒見過" in title


# ── 值正規化 ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("", rs.EMPTY_BLANK), ("  ", rs.EMPTY_BLANK), (None, rs.EMPTY_BLANK),
        ("無", rs.EMPTY_NONE), ("尚無", rs.EMPTY_NONE), ("none", rs.EMPTY_NONE),
        ("-", rs.EMPTY_NA), ("—", rs.EMPTY_NA), ("N/A", rs.EMPTY_NA),
    ],
)
def test_normalize_value_routes_empties_into_three_buckets(raw, expected):
    assert rs.normalize_value(raw) == expected
    assert rs.is_empty_value(rs.normalize_value(raw))


def test_confirmed_none_is_not_the_same_as_blank():
    """**本階段最重要的一條語意分界**（外部程式審查 H-08）。

    人工版寫「傷亡：無」而 AI 版整格空白，若判成「相同」，就是把 AI 漏填
    包裝成「兩份一致」。同理，排版佔位「—」也不等於「確認為無」。
    """
    assert rs.normalize_value("無") != rs.normalize_value("")
    assert rs.normalize_value("無") != rs.normalize_value("—")
    assert rs.normalize_value("") != rs.normalize_value("—")


def test_normalize_value_strips_emphasis_and_fullwidth():
    assert rs.normalize_value("**１２３**") == "123"
    assert rs.normalize_value("計 3 處") == "計 3 處"


def test_normalize_value_does_not_equate_semantically_similar_text():
    """刻意不做語意歸一：固定規則寧可多報一筆讓人看，也不要靜靜吃掉真差異。"""
    assert rs.normalize_value("計 3 處") != rs.normalize_value("3 處")


# ── 切分 ────────────────────────────────────────────────────────

SAMPLE = """# 臺東縣災害應變中心處置報告內容(第一報-18時)

統計截止時間：115/7/10 18：00

開頭敘述段。

## 壹、災情簡要（資料來源：災情看板）

### 上班、上課情形
人事處：蘭嶼鄉停止上班。
### 人員傷亡情形：無

## 參、災害基本資料

### 風速

| 地區 | 平均風力或陣風（級） |
|---|---|
| 長濱漁港 | 平均風7級 |
| 綠島鄉 | 平均風5級 |

### 河川水位

無
"""


def test_split_chapters_captures_preamble_and_chapters():
    chapters = rs.split_chapters(SAMPLE)
    keys = [chapter.key for chapter in chapters]
    assert keys[0].startswith("?")  # 前言自成一章，不丟掉
    assert "壹" in keys and "參" in keys


def test_extract_fields_covers_table_cells_and_narrative():
    fields = {field.key: field for field in rs.extract_fields(SAMPLE)}
    table_key = "參|風速|t1|長濱漁港|平均風力或陣風（級）"
    assert table_key in fields
    assert fields[table_key].value == "平均風7級"
    assert fields[table_key].kind == "table_cell"

    narrative = [
        field for field in fields.values()
        if field.chapter_key == "壹" and field.label == "人事處"
    ]
    assert narrative and narrative[0].value.startswith("蘭嶼鄉")


def test_duplicate_row_labels_do_not_overwrite_each_other():
    """實測案例：陸章交通災情有三列都叫「道路」。三列都必須各自被比對到。"""
    text = """## 陸、災情統計

### 交通災情狀況

| 類別 | 內容 |
|---|---|
| 道路 | 甲路封閉 |
| 道路 | 乙路封閉 |
| 道路 | 丙路封閉 |
"""
    assert rs.duplicate_field_keys(text) == {}
    values = {
        field.value
        for field in rs.extract_fields(text)
        if field.label.startswith("道路") and "內容" in field.label
    }
    assert values == {"甲路封閉", "乙路封閉", "丙路封閉"}


def test_duplicate_column_names_do_not_overwrite_each_other():
    """兩個欄都叫「人數」時，第二欄不得被丟掉（外部程式審查 H-07）。

    舊行為：兩欄撞鍵、`setdefault` 保留第一格，於是第二欄從 2 改成 9
    仍然全部判「相同」——一個完全看不出來的錯誤結論。
    """
    text = """## 陸、災情統計

### 一、人命傷亡

| 類別 | 人數 | 人數 |
|---|---|---|
| 死亡 | 2 | 3 |
"""
    assert rs.duplicate_field_keys(text) == {}
    values = {
        field.key: field.value
        for field in rs.extract_fields(text)
        if "人數" in field.label
    }
    assert sorted(values.values()) == ["2", "3"], values


def test_duplicate_section_titles_do_not_overwrite_each_other():
    text = """## 伍、撤離及收容情形

### 一、撤離人數
民政處：甲鄉 10 人。
### 一、撤離人數
民政處：乙鄉 20 人。
"""
    assert rs.duplicate_field_keys(text) == {}
    values = {field.value for field in rs.extract_fields(text)}
    assert values == {"甲鄉 10 人。", "乙鄉 20 人。"}


def test_repeated_chapter_does_not_overwrite_the_first_one():
    text = """## 捌、支援縣市應變處理情形

### 一、支援情形
甲縣支援。

## 捌、支援縣市應變處理情形

### 一、支援情形
乙縣支援。
"""
    assert rs.duplicate_field_keys(text) == {}
    keys = rs.chapter_keys(text)
    assert keys.count("捌") == 1 and "捌#2" in keys
    values = {field.value for field in rs.extract_fields(text)}
    assert values == {"甲縣支援。", "乙縣支援。"}


def test_field_map_with_duplicates_surfaces_collisions(monkeypatch):
    """最後一道防線：真的撞鍵時要交出重複清單，不能回一個看起來正常的 map。"""
    text = "## 壹、災情簡要\n\n### 一\n甲：1\n"
    original = rs.extract_fields

    def _collide(value):
        fields = original(value)
        return fields + fields  # 強制製造撞鍵

    monkeypatch.setattr(rs, "extract_fields", _collide)
    mapping, duplicates = rs.field_map_with_duplicates(text)
    assert duplicates, "撞鍵必須被交出來"
    assert set(duplicates) <= set(mapping)


def test_duplicate_narrative_labels_do_not_overwrite_each_other():
    text = """## 壹、災情簡要

### 交通狀況
道路：甲路封閉。
道路：乙路封閉。
"""
    assert rs.duplicate_field_keys(text) == {}
    values = {field.value for field in rs.extract_fields(text) if "道路" in field.label}
    assert values == {"甲路封閉。", "乙路封閉。"}


def test_empty_section_yields_explicit_marker_field():
    """有標題沒內容的節要留下痕跡，讓「空的」與「不存在」分得開。"""
    text = "## 捌、支援縣市應變處理情形\n\n### 一、支援情形\n"
    fields = rs.extract_fields(text)
    assert any(field.kind == "section_body" for field in fields)


def test_summarize_structure_counts_are_derived_not_assumed():
    summary = rs.summarize_structure(SAMPLE)
    assert summary["chapter_count"] == len(rs.split_chapters(SAMPLE))
    assert summary["field_count"] == len(rs.extract_fields(SAMPLE))
    assert summary["table_count"] == 1


def test_missing_canonical_chapters_lists_absent_ones():
    missing = rs.missing_canonical_chapters(SAMPLE)
    assert "壹" not in missing and "參" not in missing
    assert {"貳", "肆", "伍", "陸", "柒", "捌"} <= set(missing)


def test_field_signature_is_stable_and_content_sensitive():
    a = rs.extract_fields(SAMPLE)
    b = rs.extract_fields(SAMPLE.replace("平均風7級", "平均風8級"))
    assert rs.field_signature(a) == rs.field_signature(rs.extract_fields(SAMPLE))
    assert rs.field_signature(a) != rs.field_signature(b)


def test_empty_input_does_not_explode():
    assert rs.split_chapters(None) == []
    assert rs.extract_fields("") == []
    assert rs.summarize_structure(None)["field_count"] == 0
