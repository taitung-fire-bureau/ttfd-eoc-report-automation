# -*- coding: utf-8 -*-
"""report_renderer 內嵌標號 → ListBody 多層級自動編號 的單元/整合測試。

對抗樣本＝交通段（電話（02）/0800、時間12時前、(快)、日期10/2、小數10.2）不可被誤切。
"""
import os
import json
import tempfile
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.oxml.ns import qn

from backend.services.report_renderer import (
    _split_inline_enumerators,
    render_markdown_to_docx,
)
from backend.utils.hash_utils import compute_sha256


# ── _split_inline_enumerators：分類 + 剝標號 + 誤判防護 ─────────────────
def test_case_table_repeats_header_on_following_pages(tmp_path):
    output = tmp_path / "cases.docx"
    render_markdown_to_docx(
        "# 測試報告\n| 案件編號 | 災情類別 | 內容 | 處理情形 |\n"
        "|---|---|---|---|\n| 0000123 | 路樹 | 待清理 | 未結案 |\n", str(output))
    table = Document(output).tables[0]
    assert table.rows[0]._tr.find("w:trPr/w:tblHeader", table.rows[0]._tr.nsmap) is not None
    assert table.cell(1, 0).text == "0000123"


def test_electricity_three_items_all_listbody2():
    """既有回歸：(一)(二)(三) → 3 段、皆 ListBody2、標號已剝。"""
    text = "(一)電力：供電。 (二)民生用水：正常。 (三)電信：正常。"
    prefix, items = _split_inline_enumerators(text)
    assert prefix == ""
    assert [s for s, _ in items] == ["ListBody2", "ListBody2", "ListBody2"]
    assert items[0][1] == "電力：供電。"
    assert items[2][1] == "電信：正常。"


def test_mixed_levels_traffic_rail():
    """混排：一、→L1、(一)(二)→L2、1.2.→L3、二、→L1；prefix 為引言。"""
    text = ("鐵路：概況如下： 一、 西部幹線： (一) 對號列車停駛。 (二) 區間車： "
            "1. 基隆=彰化正常。 2. 彰化=枋寮機動。 二、 東部幹線：")
    prefix, items = _split_inline_enumerators(text)
    assert prefix == "鐵路：概況如下："
    levels = [s for s, _ in items]
    assert levels == [
        "ListBody1", "ListBody2", "ListBody2", "ListBody3", "ListBody3", "ListBody1",
    ]
    assert items[0][1] == "西部幹線："          # 一、 之後、(一) 之前
    assert items[3][1] == "基隆=彰化正常。"      # 1. 之後


def test_single_phone_paren_not_split():
    """單一電話（02）前是冒號（非空白）→ 不成標號；無 ≥2 標號 → 回 None。"""
    text = "服務電話：（02）0000-0000、0800-000-000。"
    assert _split_inline_enumerators(text) is None


def test_decimal_and_date_not_matched():
    """10.2（小數）、10/2（日期）皆不可被當阿拉伯標號。"""
    text = " 降雨 10.2 毫米， 10/2 停班停課。"
    assert _split_inline_enumerators(text) is None


def test_paren_with_chinese_text_not_matched():
    """(快)(12時前) 非數字標號 → 不切。"""
    text = "區間(快)車(12時前)營運。"
    assert _split_inline_enumerators(text) is None


def test_lone_marker_stays_inline():
    """句中孤立單一 (一) → <2 標號 → 不切。"""
    assert _split_inline_enumerators("依規定(一)辦理。") is None


# ── render 整合：ListBody 樣式 + numId=1 + 電話不破碎 ──────────────────
def _style_numid(doc, style_id):
    """從 styles.xml 取某段落樣式的 numPr/numId（無則 None）。"""
    for st in doc.styles.element.findall(qn("w:style")):
        if st.get(qn("w:styleId")) == style_id:
            ppr = st.find(qn("w:pPr"))
            numpr = ppr.find(qn("w:numPr")) if ppr is not None else None
            numid = numpr.find(qn("w:numId")) if numpr is not None else None
            return numid.get(qn("w:val")) if numid is not None else None
    return None


def test_render_traffic_uses_shared_report_numbering():
    md = (
        "# 測試報告\n"
        "### 交通狀況\n"
        "　　鐵路：概況如下： 一、 西部幹線： (一) 對號列車停駛。 (二) 區間車： "
        "1. 基隆=彰化正常。 2. 彰化=枋寮機動。 二、 東部幹線： "
        "服務電話：（02）0000-0000、0800-000-000。\n"
    )
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "t.docx")
        render_markdown_to_docx(md, out)
        doc = Document(out)

        used = {p.style.style_id for p in doc.paragraphs if p.text.strip()}
        # 運具母標籤落第1層 (一) → ListBody2；子項整體下移 → ListBody3/4（不再用 ListBody1）
        assert {"ListBody2", "ListBody3", "ListBody4"} <= used

        # 範本A：ListBody1-4 與章節皆綁 numId=1
        for sid in ("ListBody1", "ListBody2", "ListBody3", "ListBody4"):
            assert _style_numid(doc, sid) == "1"

        # 電話列整段保留、未被（02）誤切成獨立段
        phone_paras = [p for p in doc.paragraphs if "（02）0000" in p.text]
        assert len(phone_paras) == 1
        assert "0800-000-000" in phone_paras[0].text


# ── 全文同一多層清單 + 交通母編號─────────
def _para_numid(p):
    """取段落「直接格式」的 numPr/numId（樣式內定不算；無則 None）。"""
    pr = p._p.find(qn("w:pPr"))
    numpr = pr.find(qn("w:numPr")) if pr is not None else None
    numid = numpr.find(qn("w:numId")) if numpr is not None else None
    return numid.get(qn("w:val")) if numid is not None else None


def _para_ilvl(p):
    """取段落「直接格式」的 numPr/ilvl（無則 None）。"""
    pr = p._p.find(qn("w:pPr"))
    numpr = pr.find(qn("w:numPr")) if pr is not None else None
    ilvl = numpr.find(qn("w:ilvl")) if numpr is not None else None
    return ilvl.get(qn("w:val")) if ilvl is not None else None


def _para_left(p):
    """取段落「直接格式」的 ind/@left（無則 None）。"""
    pr = p._p.find(qn("w:pPr"))
    ind = pr.find(qn("w:ind")) if pr is not None else None
    return ind.get(qn("w:left")) if ind is not None else None


def test_section_lists_share_heading_counter_and_restart_rule():
    """跨節清單與章節共用計數器，利用父層進位重啟子層。"""
    md = (
        "# 報告\n"
        "## 甲章\n"
        "### 子節一\n"
        "(一)甲項：A。 (二)乙項：B。\n"
        "### 子節二\n"
        "(一)丙項：C。 (二)丁項：D。\n"
    )
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "t.docx")
        render_markdown_to_docx(md, out)
        doc = Document(out)
        lb2 = [p for p in doc.paragraphs if p.style.style_id == "ListBody2"]
        assert len(lb2) == 4
        ids = [_para_numid(p) for p in lb2]
        assert set(ids) == {"1"}
        assert all(_para_ilvl(p) == "2" for p in lb2)
        # Word 的預設多層規則：第二層進位時第三層歸零；標題與內文必須同 numId。
        assert _style_numid(doc, "Heading2") == "1"



def test_traffic_full_multilevel_shared_report_list():
    """交通段與全文同一清單；運具第三層 (一)，子項從第四層開始。

    船舶資料用「1.」但其實是運具的直屬首層 → 應落第四層（格式 1.），母標籤則為第三層 (一)。
    """
    md = (
        "# 報告\n"
        "## 壹章\n"
        "### 交通狀況（道路、鐵路、船舶、航空等大眾運輸）\n"
        "　　鐵路：10月2日概況： 一、 西部幹線： (一) 對號停駛。 二、 東部幹線：\n"
        "　　船舶：1.臺東-綠島停駛 2.臺東-蘭嶼停駛 3.後壁湖停駛\n"
        "　　航空：1.立榮取消 2.華信取消\n"
        "　　客運：1.東台灣停駛 2.興東停駛\n"
    )
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "t.docx")
        render_markdown_to_docx(md, out)
        doc = Document(out)
        paras = list(doc.paragraphs)
        lb = [p for p in paras if p.style.style_id.startswith("ListBody")]
        numids = {_para_numid(p) for p in lb}
        assert numids == {"1"}  # 交通段母+子與章節共用全文清單

        def find(pred):
            for k, p in enumerate(paras):
                if pred(p.text.strip()):
                    return k, p
            return None, None

        # 鐵路母標籤為全文第三層 (一)
        _, p_rail = find(lambda t: t.startswith("鐵路"))
        assert p_rail is not None and _para_ilvl(p_rail) == "2"
        # 船舶第三層 (一)，其子項第四層 1.
        k_ship, p_ship = find(lambda t: t.startswith("船舶"))
        assert p_ship is not None and _para_ilvl(p_ship) == "2"
        child = paras[k_ship + 1]
        assert "臺東-綠島" in child.text
        assert _para_ilvl(child) == "3"
        # 較深資料保留原有父子關係，對號落第五層 (1)
        _, p_dui = find(lambda t: t.startswith("對號"))
        assert p_dui is not None and _para_ilvl(p_dui) == "4"
        # 全文共用樣式尺；交通不再以段落直接格式覆蓋縮排。
        assert _para_left(p_ship) is None
        assert _para_left(child) is None
        ship_fmt = p_ship.style.paragraph_format
        assert ship_fmt.left_indent.twips == 1127
        assert ship_fmt.first_line_indent.twips == 0
        fmt = child.style.paragraph_format
        assert fmt.left_indent.twips == 1130
        assert fmt.first_line_indent.twips == 0


def test_report_hierarchy_normalizes_inline_and_multiline_lists(tmp_path):
    md = """# 測試報告
## 壹、災情簡要
### 二、電力、民生用水、電信災情
(一)電力：待確認。(二)民生用水：正常。(三)電信：10月23日 1:基地台修復。 2:市話障礙。
### 四、警戒區域劃設
一、公告管制。
二、持續巡查。
## 貳、重點處置
### 一、重要訊息
業務單位：一、第一項。 二、第二項。
#### (一)後續作業
1.通知。\n2.確認。
"""
    out = tmp_path / "hierarchy.docx"
    render_markdown_to_docx(md, str(out))
    doc = Document(out)
    para = {p.text: p for p in doc.paragraphs}
    assert "壹、災情簡要" not in para  # 防止 Word 自動號碼外又多一個手打號碼
    assert para["災情簡要"].style.style_id == "Heading1"
    assert para["電力、民生用水、電信災情"].style.style_id == "Heading2"
    for text in ("電力：待確認。", "民生用水：正常。", "電信：10月23日",
                 "公告管制。", "持續巡查。", "第一項。", "第二項。"):
        assert para[text].style.style_id == "ListBody2"  # 第三層 (一)
    for text in ("基地台修復。", "市話障礙。", "通知。", "確認。"):
        assert para[text].style.style_id == "ListBody3"  # 第四層 1.
    assert _para_numid(para["公告管制。"]) == _para_numid(para["持續巡查。"])  # 跨行續號
    assert _para_numid(para["第一項。"]) == _para_numid(para["公告管制。"]) == "1"
    for heading, body in (("Heading2", "ListBody1"), ("Heading3", "ListBody2"),
                          ("Heading4", "ListBody3")):
        assert next(s for s in doc.styles if s.style_id == heading).paragraph_format.left_indent == next(s for s in doc.styles if s.style_id == body).paragraph_format.left_indent
        assert next(s for s in doc.styles if s.style_id == heading).paragraph_format.first_line_indent == next(s for s in doc.styles if s.style_id == body).paragraph_format.first_line_indent


def test_split_items_keep_repeated_values_at_their_original_positions(tmp_path):
    md = "## 災情簡要\n### 電力與用水\n(一)停電 8 戶。(二)停水 8 戶。\n"
    line = md.splitlines()[2]
    entries = [{"provenance_id": name, "rendered": "8", "line_no": 3,
                "start": pos, "end": pos + 1, "matches": [{"docx_bookmark": name}]}
               for name, pos in (("vp_power", line.index("8")), ("vp_water", line.rindex("8")))]
    out = tmp_path / "positions.docx"
    render_markdown_to_docx(md, str(out), value_provenance=entries)
    paragraphs = {p.text: p for p in Document(out).paragraphs}
    for text, name in (("停電 8 戶。", "vp_power"), ("停水 8 戶。", "vp_water")):
        assert [b.get(qn("w:name")) for b in paragraphs[text]._p.findall(qn("w:bookmarkStart"))] == [name]


@pytest.mark.parametrize("text", ["時間 12:30，雨量 10.2 毫米。", "服務電話：（03）1234567。",
                                  "1.2 公里"])
def test_non_list_numbers_are_preserved(text):
    assert _split_inline_enumerators(text) is None


def test_list_item_starting_with_year_is_preserved():
    assert _split_inline_enumerators("（1）2026活動照常。 (2)2026演習延期。")[1] == [
        ("ListBody4", "2026活動照常。"), ("ListBody4", "2026演習延期。")]


def test_word_list_geometry_aligns_third_and_fourth_levels_without_a_suffix(tmp_path):
    """第三、四階編號右緣、首行正文與續行同線；各階後置字元不標示。"""
    out = tmp_path / "indent.docx"
    render_markdown_to_docx(
        "## 第一章\n### 第一節\n(一)母項。 1.子項。 (1)2026活動照常。\n", str(out))
    doc = Document(out)
    levels = doc.part.numbering_part.element.findall(qn("w:abstractNum"))[0].findall(qn("w:lvl"))
    # 第三、四階改用編號右緣；14pt (一)／1. 左緣仍約 1／1.5 cm。
    expected = (0, 283, 1127, 1130, 1134)
    assert len(levels) == len(expected)
    styles = {s.style_id: s for s in doc.styles}
    for index, position in enumerate(expected):
        level = levels[index]
        assert level.find(qn("w:suff")).get(qn("w:val")) == "nothing"
        indent = level.find(qn("w:pPr")).find(qn("w:ind"))
        text_position = int(indent.get(qn("w:left")))
        hanging = int(indent.get(qn("w:hanging"), "0"))
        assert text_position - hanging == position
        if index in (2, 3):
            assert level.find(qn("w:lvlJc")).get(qn("w:val")) == "right"
            assert hanging == 0
            assert indent.get(qn("w:firstLine")) == "0"
            assert level.find(qn("w:pPr")).find(qn("w:tabs")) is None
        elif index == 4:
            assert hanging == 560
            assert indent.get(qn("w:firstLine")) is None
            tab = level.find(qn("w:pPr")).find(qn("w:tabs")).find(qn("w:tab"))
            assert tab.get(qn("w:val")) == "num"
            assert int(tab.get(qn("w:pos"))) == text_position
        elif index == 1:
            assert hanging == 560  # 14pt 的「一、」兩個全形字；續行對齊頓號後。
            assert indent.get(qn("w:firstLine")) is None
        else:
            assert hanging == 0
            assert indent.get(qn("w:firstLine")) == "0"
        paired_styles = [f"Heading{index + 1}"]
        if index:
            paired_styles.append(f"ListBody{index}")
        for name in paired_styles:
            paragraph = styles[name].paragraph_format
            assert paragraph.left_indent.twips == text_position
            assert paragraph.first_line_indent.twips == -hanging
            if index == 1:
                ppr = styles[name].element.find(qn("w:pPr"))
                assert ppr.find(qn("w:snapToGrid")).get(qn("w:val")) == "0"
                spacing = ppr.find(qn("w:spacing"))
                assert spacing.get(qn("w:line")) == ("440" if name == "Heading2" else "500")
                assert spacing.get(qn("w:lineRule")) == "exact"
            if index in (2, 3):
                # 不得殘留會使續行右移的舊 900／420 twips 懸掛或定位點。
                assert len(paragraph.tab_stops) == 0
                assert paragraph.first_line_indent.twips == 0
            if index == 4:
                assert paragraph.tab_stops[0].position.twips == text_position
                ppr = styles[name].element.find(qn("w:pPr"))
                assert ppr.find(qn("w:tabs")).find(qn("w:tab")).get(qn("w:val")) == "num"
                tags = [element.tag for element in ppr]
                assert tags.index(qn("w:tabs")) < tags.index(qn("w:spacing")) < tags.index(qn("w:ind"))
    assert styles["BodyText"].paragraph_format.left_indent.twips == 850


def _visible_docx_content(path):
    doc = Document(str(path))
    paragraphs = [p.text for p in doc.paragraphs]
    tables = [
        [[cell.text for cell in row.cells] for row in table.rows]
        for table in doc.tables
    ]
    return paragraphs, tables


def test_source_export_is_hidden_and_sidecar_has_nine_fields(tmp_path):
    md = "# 測試報告\n## 災情簡要\n### 雨量\n臺東市 12 毫米。\n"
    baseline = tmp_path / "baseline.docx"
    sourced = tmp_path / "sourced.docx"
    source = {
        "source_system": "MANUAL",
        "source_mode": "manual",
        "source_locator": "人工輸入表單",
        "source_field": "rainfall_1hr",
        "source_record_id": "MANUAL-001",
        "observation_time": "2026-08-26T09:00:00+08:00",
        "fetched_at": "2026-08-26T09:01:00+08:00",
        "fallback_reason": None,
        "workflow_run_id": "RUN-EXPORT-001",
    }

    render_markdown_to_docx(md, str(baseline))
    render_markdown_to_docx(
        md,
        str(sourced),
        workflow_run_id="RUN-EXPORT-001",
        sources=[source],
    )

    assert _visible_docx_content(baseline) == _visible_docx_content(sourced)
    with zipfile.ZipFile(baseline) as baseline_zip, zipfile.ZipFile(sourced) as sourced_zip:
        assert baseline_zip.read("word/document.xml") == sourced_zip.read("word/document.xml")
        assert set(baseline_zip.namelist()) == set(sourced_zip.namelist())
        changed_parts = {
            name
            for name in baseline_zip.namelist()
            if baseline_zip.read(name) != sourced_zip.read(name)
        }
        assert changed_parts == {"docProps/core.xml"}
    exported = json.loads(Path(f"{sourced}.sources.json").read_text(encoding="utf-8"))
    assert exported == [source]
    assert len(exported[0]) == 9

    props = json.loads(Document(str(sourced)).core_properties.comments)
    canonical = json.dumps(
        exported, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    # DEVLOG-061：屬性欄多帶數值來源摘要。原三欄的語意與值都不變（既有稽核腳本相依），
    # 只是後面多接三個階段 5 的欄位。
    assert props["workflow_run_id"] == "RUN-EXPORT-001"
    assert props["sources_digest"] == compute_sha256(canonical)
    assert props["source_count"] == 1
    assert props["value_count"] == 0
    assert props["unsourced_value_count"] == 0
    assert set(props) == {
        "workflow_run_id", "sources_digest", "source_count",
        "value_provenance_digest", "value_count", "unsourced_value_count",
    }


def test_fallback_reason_is_redacted_before_export(tmp_path):
    out = tmp_path / "fallback.docx"
    source = {
        "source_system": "TTFD_BOARD_TSV",
        "source_mode": "fallback",
        "source_locator": "board snapshot",
        "source_field": "content",
        "source_record_id": "row-1",
        "observation_time": "2026-08-26T09:00:00+08:00",
        "fetched_at": "2026-08-26T09:01:00+08:00",
        "fallback_reason": "看板連線失敗，承辦身分證 A123456789",
        "workflow_run_id": "RUN-EXPORT-002",
    }

    render_markdown_to_docx("# 測試", str(out), sources=[source])

    exported = json.loads(Path(f"{out}.sources.json").read_text(encoding="utf-8"))
    assert "A123456789" not in exported[0]["fallback_reason"]


def test_numeric_token_has_docx_bookmark_and_exact_sidecar_coordinates(tmp_path):
    out = tmp_path / "bookmark.docx"
    source = {
        "source_system": "TTFD_BOARD_DB", "source_mode": "primary",
        "source_locator": "TTFD disaster dashboard DB",
        "source_field": "casualties.death", "source_record_id": "casualties#7",
    }
    records = [{
        "provenance_id": "VP-0001", "rendered": "3", "status": "sourced",
        "chapter": "災情統計", "section": "人命傷亡", "line_no": 5,
        "start": 8, "end": 9, "location_id": "L5:C9-9",
        "matches": [{
            "table_id": "casualty_rows", "column": "死亡（人）", "row_label": "臺東市",
            "row_index": 0, "column_index": 1, "canonical_key": "casualty_rows:臺東市:死亡（人）",
            "field_class": "cumulative_review", "docx_bookmark": "vp_death_3",
            "source": source,
        }],
    }]
    markdown = "## 災情統計\n\n| 鄉鎮市別 | 死亡（人） |\n|---|---|\n| 臺東市 | 3 |"
    render_markdown_to_docx(markdown, str(out), value_provenance=records)

    sidecar = json.loads(Path(f"{out}.values.json").read_text(encoding="utf-8"))
    assert sidecar[0]["location_id"] == "L5:C9-9"
    assert sidecar[0]["source_field"] == "casualties.death"
    assert sidecar[0]["docx_bookmark"] == "vp_death_3"
    with zipfile.ZipFile(out) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert 'w:name="vp_death_3"' in xml
