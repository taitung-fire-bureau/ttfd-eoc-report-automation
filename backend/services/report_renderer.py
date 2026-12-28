# -*- coding: utf-8 -*-
"""
report_renderer.py — 把 report_composer 產出的 Markdown「上妝」成處置報告外觀的 .docx。

為什麼存在：
    composer 只到 Markdown 就停（# / ## / ### / #### … + 內文 + pipe 表格），且**不再寫序號文字**。
    本模組把這份 Markdown 套上 `docx_template/範本A_自動編號.docx` 內定義的「樣式 (Styles)」——
    標楷體、字級、縮排、對齊全由樣式驅動，**序號(壹/一/(一)/1./(1)) 由 Word 多層級清單自動產生**——
    產出承辦可直接續編（按 Enter 自動長下一號）的 .docx。對照 docs：build_template.py（樣式來源）。

Markdown→樣式對應（Heading1-5 各綁多層級清單 numId=1 的 ilvl 0-4）：
    # 標題            → Title      （主標題：標楷體16pt粗置中，非清單）
    統計截止時間…      → Subtitle   （副標：12pt靠右）
    ## …             → Heading1   （第一層 壹、：Word 自動產序號）
    ### …            → Heading2   （第二層 一、）
    #### …           → Heading3   （第三層 (一)）
    ##### …          → Heading4   （第四層 1.）
    ###### …         → Heading5   （第五層 (1)）
    | a | b |        → 表格        （pipe table；框線+標題列底色；儲存格承 TableText=12pt 置中、
                                    中文標楷體+英數 Times New Roman、表頭承 TableHeader=粗體；
                                    固定版面平均欄寬，寬表自動換行不溢 A4）
    其餘非空行         → BodyText   （內文：14pt，縮排）

內文標號依所在標題的下一層開始；行內與跨行清單使用相同規則。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, List, Optional

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Twips

from backend.models.evidence import SourceDescriptor
from backend.services.privacy import PrivacyLevel, redact_text
from backend.utils.hash_utils import compute_sha256

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_TEMPLATE = os.path.normpath(
    os.path.join(_THIS_DIR, "..", "..", "docx_template", "範本A_自動編號.docx")
)


def rendering_fingerprint() -> str:
    """草稿快取同時識別排版程式及範本，改版不覆蓋舊檔，也不誤用舊格式。"""
    import hashlib
    digest = hashlib.sha256(Path(__file__).read_bytes())
    digest.update(Path(_DEFAULT_TEMPLATE).read_bytes())
    return digest.hexdigest()[:12]


# A4 可用內文寬度（twips）：pgSz 11906 − 左右邊界各 1134（對應 build_template.py SECTPR）。
# 表格採固定版面、平均欄寬填滿此寬度，寬矩陣表（柒 20 欄）靠縮字級 + 自動換行不溢 A4。
_USABLE_WIDTH = 11906 - 1134 - 1134


def _prepare_sources(sources: Any) -> list[dict]:
    """正規化、去敏與去重匯出來源；舊/壞資料略過而不阻斷匯出。"""
    prepared: list[dict] = []
    seen: set[str] = set()
    for item in sources if isinstance(sources, (list, tuple)) else []:
        if isinstance(item, dict) and "source" in item:
            candidate = item.get("source")
        elif isinstance(item, dict) and "source_system" in item:
            candidate = item
        else:
            continue
        source = SourceDescriptor.from_dict(candidate)
        if source is None:
            continue
        data = source.to_dict()
        reason = data.get("fallback_reason")
        if reason:
            data["fallback_reason"] = redact_text(
                str(reason), PrivacyLevel.L2_INTERNAL
            )
        canonical = json.dumps(
            data, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        if canonical not in seen:
            seen.add(canonical)
            prepared.append(data)
    return prepared


def _canonical_sources_json(sources: list[dict]) -> str:
    return json.dumps(
        sources, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def _style_by_id(doc, style_id: str):
    """以 styleId 取樣式物件（避免內建名稱 BabelFish 對不上）。"""
    for s in doc.styles:
        if s.style_id == style_id:
            return s
    return None


def _clear_body(doc) -> None:
    """移除範本內的 placeholder 段落，保留 sectPr。"""
    for p in list(doc.paragraphs):
        p._element.getparent().remove(p._element)


def _set_table_borders(table) -> None:
    tbl = table._tbl
    tblPr = tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement("w:" + edge)
        e.set(qn("w:val"), "single")
        e.set(qn("w:sz"), "4")
        e.set(qn("w:space"), "0")
        e.set(qn("w:color"), "000000")
        borders.append(e)
    tblPr.append(borders)


def _set_fixed_layout(table) -> None:
    """固定版面：Word 才會嚴格遵守 cell.width（autofit 會無視欄寬而溢出）。"""
    tblPr = table._tbl.tblPr
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tblPr.append(layout)


def _shade_cell(cell, fill: str) -> None:
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:fill"), fill)
    cell._tc.get_or_add_tcPr().append(shd)


def _split_pipe_row(line: str) -> List[str]:
    cells = line.strip().strip("|").split("|")
    return [c.strip() for c in cells]


def _is_sep_row(line: str) -> bool:
    return bool(re.match(r"^\s*\|?\s*:?-{2,}", line)) and set(line.strip()) <= set("|-: ")


def _dispatch_header(table, headers):
    """Three-level merged header, retaining all original data cells/bookmarks."""
    from docx.shared import Pt
    for _ in range(2):
        row = table.add_row()
        table._tbl.remove(row._tr)
        table._tbl.insert(2, row._tr)
    labels = ["鄉鎮市", "受困人數\n（人）", "搶救災民人數\n（人）", "支援送水勤務\n（次）"]
    for col, label in enumerate(labels):
        table.cell(0, col).merge(table.cell(2, col)).text = label
    table.cell(0, 4).merge(table.cell(0, len(headers)-1)).text = "出動救災人員裝備（人次、輛次、艘次、架次）"
    col = 4
    while col < len(headers):
        if headers[col] == "其他":
            table.cell(1, col).merge(table.cell(2, col)).text = "其他"
            col += 1
        else:
            label = headers[col].split("(", 1)[0]
            end = col
            while end < len(headers) and headers[end].startswith(label + "("):
                table.cell(2, end).text = headers[end].split("(", 1)[1].rstrip(")")
                end += 1
            display_label = {"民間": "民間\n救難\n團體", "海巡": "其他\n（海巡）"}.get(label, label)
            table.cell(1, col).merge(table.cell(1, end-1)).text = display_label
            col = end
    styled_cells = set()
    for index, row in enumerate(table.rows):
        if index < 3:
            repeat = OxmlElement("w:tblHeader")
            row._tr.get_or_add_trPr().append(repeat)
        for cell in row.cells:
            if cell._tc in styled_cells:
                continue
            styled_cells.add(cell._tc)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            if index < 3:
                for old in list(cell._tc.get_or_add_tcPr().findall(qn("w:shd"))):
                    cell._tc.get_or_add_tcPr().remove(old)
                _shade_cell(cell, "FFFFFF")
            margins = OxmlElement("w:tcMar")
            for edge in ("left", "right"):
                margin = OxmlElement("w:" + edge)
                margin.set(qn("w:w"), "30")
                margin.set(qn("w:type"), "dxa")
                margins.append(margin)
            cell._tc.get_or_add_tcPr().append(margins)
            for paragraph in cell.paragraphs:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                for run in paragraph.runs:
                    run.font.size = Pt(9)
                    if index < 3:
                        run.bold = True


# 章節及內文共同使用 numId=1：壹、→一、→(一)→1.；更深既有資料保留 (1)。
# 原始內文序號只表示相對層級，實際樣式依所在標題決定。
# 日期、小數、時間及電話不作序號；行首單一項及句號後緊接標號也會拆段。
_CN_NUM = "一二三四五六七八九十百零兩"
_MARKER_RE = re.compile(
    r"(?:^|(?<=[\s　。；;：:]))"
    r"(?:"
    r"(?P<l1>[" + _CN_NUM + r"]{1,4}[、．])"
    r"|(?P<l2>[(（][" + _CN_NUM + r"]{1,4}[)）])"
    r"|(?P<l3>[1-9]\d?[.、:：](?!\d))"
    r"|(?P<l4>[(（][1-9]\d?[)）])"
    r")"
)
_LEVEL_STYLE = {"l1": "ListBody1", "l2": "ListBody2", "l3": "ListBody3", "l4": "ListBody4"}
# 保留常數供他處 import 相容（舊懸掛縮排已移入 ListBody 樣式，renderer 不再手動設）。
_BODY_LEFT = 850
_ITEM_HANG = 567
# 內文樣式索引比整份報告的 Word ilvl 小 1（ListBody2 對應第三層 ilvl=2）。
_STYLE_ILVL = {"ListBody1": 0, "ListBody2": 1, "ListBody3": 2, "ListBody4": 3}
_ILVL_STYLE = {value: key for key, value in _STYLE_ILVL.items()}


def _enumerator_spans(text: str, *, quick_layout: bool = False):
    """回傳原文座標；只在句首／分隔邊界識別，不把小數、時間或電話拆開。"""
    if quick_layout:
        # Known malformed road-list prefixes; preserve original character
        # offsets for value bookmarks and never consume decimal measures/dates.
        repaired = re.match(r'^\s*[1-9]\d?(?:\.(?=\d+(?:縣道|鄉道|省道))|(?=(?:臺|台)東縣))', text)
        if repaired:
            start, end = repaired.end(), len(text.rstrip())
            return '', [('ListBody3', text[start:end], start, end)]
    matches = list(_MARKER_RE.finditer(text))
    if not matches:
        return None
    prefix = text[:matches[0].start()].strip()
    if len(matches) == 1 and prefix and not prefix.endswith(("：", ":")):
        return None
    items = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        start = match.end()
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if start < end:
            items.append((_LEVEL_STYLE[match.lastgroup], text[start:end], start, end))
    return (prefix, items) if items else None


def _split_inline_enumerators(text: str):
    """把行首或行內標號切成 (prefix, [(style_id, 子項文字)…])。

    子項文字已剝掉標號（號碼交給 Word ListBody 樣式自動產生）。
    """
    split = _enumerator_spans(text)
    if split is None:
        return None
    prefix, items = split
    return prefix, [(style, segment) for style, segment, _start, _end in items]


def _apply_numpr(p, ilvl: int, numid: int) -> None:
    """段落直接格式寫 numPr（ilvl + numId）；與標題共用 numId=1，層級在父層進位時歸零。"""
    pPr = p._p.get_or_add_pPr()
    numPr = pPr.get_or_add_numPr()  # 依 successors 插在 pPr 正確位置
    for tag in ("w:ilvl", "w:numId"):  # 清掉舊值再寫（冪等）
        existing = numPr.find(qn(tag))
        if existing is not None:
            numPr.remove(existing)
    ilvl_el = OxmlElement("w:ilvl")
    ilvl_el.set(qn("w:val"), str(ilvl))
    numId_el = OxmlElement("w:numId")
    numId_el.set(qn("w:val"), str(numid))
    numPr.append(ilvl_el)   # 先 ilvl
    numPr.append(numId_el)  # 後 numId（CT_NumPr 順序）
    return None



#: python-docx 的 core property 硬上限就是 255 字元，超過直接 ValueError。
#: 階段 5 加了三個欄位後實測會爆掉（262 字元）——那會讓**每一份 DOCX 都產不出來**。
_CORE_PROP_MAX = 255


def _build_properties_blob(workflow_run_id, sources_digest, source_count,
                           value_digest, value_count, unsourced_count) -> str:
    """組文件屬性 JSON，並保證不超過 255 字元。

    超長時逐步縮短 digest（完整值本來就在旁掛 JSON 與帳本裡，屬性欄只是對帳用的指紋），
    最後才退到最小欄位組合。**寧可少帶幾個字，也不能讓報告產不出來。**
    """
    def _blob(sd, vd, minimal=False):
        payload = {
            "workflow_run_id": workflow_run_id,
            "sources_digest": sd,
            "source_count": source_count,
        }
        if not minimal:
            payload.update({
                "value_provenance_digest": vd,
                "value_count": value_count,
                "unsourced_value_count": unsourced_count,
            })
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    for src_len, val_len in ((64, 64), (64, 16), (32, 16), (16, 16)):
        blob = _blob((sources_digest or "")[:src_len], (value_digest or "")[:val_len])
        if len(blob) <= _CORE_PROP_MAX:
            return blob
    blob = _blob((sources_digest or "")[:16], "", minimal=True)
    return blob if len(blob) <= _CORE_PROP_MAX else blob[:_CORE_PROP_MAX]


def _prepare_value_provenance(records: Optional[list]) -> list:
    """把逐一數值來源整理成旁掛 JSON。

    刻意只留「回查得到來源」需要的欄位——`matches` 原封搬出去會讓檔案膨脹好幾倍，
    而承辦人真正要問的只有一句：**這個數字是哪張表、哪一欄、哪一列來的。**
    """
    out: list = []
    for record in records or []:
        if not isinstance(record, dict):
            continue
        matches = record.get("matches") or []
        first = matches[0] if matches and isinstance(matches[0], dict) else {}
        source = first.get("source") if isinstance(first.get("source"), dict) else {}
        out.append({
            "provenance_id": record.get("provenance_id"),
            "rendered": record.get("rendered"),
            "status": record.get("status"),
            "admin_category": record.get("admin_category"),
            "chapter": record.get("chapter"),
            "section": record.get("section"),
            "line_no": record.get("line_no"),
            "start": record.get("start"),
            "end": record.get("end"),
            "location_id": record.get("location_id"),
            "block_type": first.get("block_type") or record.get("block_type"),
            "row_index": first.get("row_index"),
            "column_index": first.get("column_index"),
            "docx_bookmark": first.get("docx_bookmark"),
            "canonical_key": first.get("canonical_key"),
            "field_class": first.get("field_class"),
            "table_id": first.get("table_id"),
            "column": first.get("column"),
            "row_label": first.get("row_label"),
            "field": first.get("field"),
            "derivation": first.get("derivation"),
            "source_system": source.get("source_system"),
            "source_mode": source.get("source_mode"),
            "source_locator": source.get("source_locator"),
            "source_field": source.get("source_field"),
            "source_ref": source.get("source_record_id"),
            "match_count": len(matches),
        })
    return out


def compute_value_provenance_digest(records: Optional[list]) -> str:
    """數值來源清單的 canonical digest，供 DOCX 屬性與帳本互相印證。"""
    from backend.services.value_provenance import compute_digest
    return compute_digest(records or [])


def render_markdown_to_docx(
    md: str,
    out_path: str,
    template_path: Optional[str] = None,
    *,
    workflow_run_id: Optional[str] = None,
    sources: Optional[list] = None,
    value_provenance: Optional[list] = None,
    quick_layout: bool = False,
) -> str:
    """輸出 DOCX，並把來源寫入隱藏文件屬性與旁掛檔。

    旁掛兩份（都不進正文、不影響任何排版）：
      - `<out>.sources.json`  報告層的九欄來源清單（階段 1）
      - `<out>.values.json`   **逐一數值**的來源（階段 5 / DEVLOG-061）——
        拿 DOCX 上任何一個數字，都能用 `provenance_id` 回查它是哪張表哪一欄來的。
    """
    template_path = template_path or _DEFAULT_TEMPLATE
    doc = Document(template_path)
    _clear_body(doc)
    export_sources = _prepare_sources(sources)
    sources_digest = compute_sha256(_canonical_sources_json(export_sources))
    export_values = _prepare_value_provenance(value_provenance)
    value_digest = compute_value_provenance_digest(value_provenance)
    unsourced_count = sum(
        1 for item in export_values
        if item.get("status") in {"unsourced", "no_data_placeholder"})
    doc.core_properties.comments = _build_properties_blob(
        workflow_run_id, sources_digest, len(export_sources),
        value_digest, len(export_values), unsourced_count,
    )

    sid = {k: _style_by_id(doc, k) for k in
           ("Title", "Subtitle", "Heading1", "Heading2", "Heading3", "Heading4",
            "Heading5", "BodyText", "Normal", "TableText", "TableHeader",
            "ListBody1", "ListBody2", "ListBody3", "ListBody4")}

    values_by_line: dict[int, list[dict]] = {}
    for entry in export_values:
        if isinstance(entry.get("line_no"), int):
            values_by_line.setdefault(entry["line_no"], []).append(entry)
    bookmark_seq = 0

    def write_text(paragraph, text: str, entries: Optional[list] = None) -> None:
        """寫文字並把該 Markdown 行的每個數值包成可點名的 Word bookmark。"""
        nonlocal bookmark_seq
        candidates = []
        cursor = 0
        for entry in sorted(entries or [], key=lambda item: (item.get("start") or 0)):
            rendered = str(entry.get("rendered") or "")
            if not rendered:
                continue
            pos = text.find(rendered, cursor)
            if pos < 0:
                pos = text.find(rendered)
            if pos < 0:
                continue
            candidates.append((pos, pos + len(rendered), entry))
            cursor = pos + len(rendered)
        cursor = 0
        for start, end, entry in candidates:
            if start > cursor:
                paragraph.add_run(text[cursor:start])
            bookmark_seq += 1
            name = entry.get("docx_bookmark") or f"vp_{bookmark_seq:06d}"
            entry["docx_bookmark"] = name
            begin = OxmlElement("w:bookmarkStart")
            begin.set(qn("w:id"), str(bookmark_seq))
            begin.set(qn("w:name"), str(name))
            paragraph._p.append(begin)
            paragraph.add_run(text[start:end])
            finish = OxmlElement("w:bookmarkEnd")
            finish.set(qn("w:id"), str(bookmark_seq))
            paragraph._p.append(finish)
            cursor = end
        if cursor < len(text):
            paragraph.add_run(text[cursor:])

    def add_para(text: str, style_id: str, hang_twips: int = 0,
                 left_twips: Optional[int] = None, numid: Optional[int] = None,
                 source_line_no: Optional[int] = None,
                 source_span: Optional[tuple[int, int]] = None) -> None:
        p = doc.add_paragraph()
        st = sid.get(style_id) or sid.get("Normal")
        if st is not None:
            p.style = st
        if hang_twips:  # 子項懸掛縮排：首行(標號)凸出，折行文字對齊在文字下方
            pf = p.paragraph_format
            pf.left_indent = Twips(_BODY_LEFT + hang_twips)
            pf.first_line_indent = Twips(-hang_twips)
        elif left_twips is not None:  # 覆寫樣式左縮排（保留供需指定縮排的呼叫端使用）
            pf = p.paragraph_format
            pf.left_indent = Twips(left_twips)
            pf.first_line_indent = Twips(0)
        if numid is not None:  # 與 Heading1-5 共用全文清單及縮排
            _apply_numpr(p, _STYLE_ILVL[style_id] + 1, numid)
        if text:
            if quick_layout:
                # Source notices occasionally contain a stray Markdown tick.
                # Replace with a space so all numeric source offsets stay valid.
                text = text.replace('`', ' ')
            entries = values_by_line.get(source_line_no or -1, [])
            if source_span is not None:
                start, end = source_span
                entries = [entry for entry in entries
                           if isinstance(entry.get("start"), int)
                           and start <= entry["start"] < end
                           and (entry.get("end") or entry["start"]) <= end]
            write_text(p, text, entries)

    lines = md.splitlines()
    i = 0
    n = len(lines)
    # 開設句等「前言」內文排在第一個「## 壹、」之前；人工版把它放在「壹、」標題之下當章節
    # 引言（壹／開設句／一、）。故第一個 H1 之前的內文先緩衝進 preamble、不即時輸出，
    # 待輸出「壹、」標題後再 flush 成 BodyText（承接章節之下）。
    preamble: List[tuple[int, str]] = []
    first_h1_done = False
    # 交通運具為第三層 (一)，細項依相對層級接續；章節進位由同一 Word 清單重啟。
    in_traffic = False
    traffic_mode_numid: Optional[int] = None
    heading_level = 1
    group_numid: Optional[int] = None
    body_marker_order: list[int] = []

    def add_items(items, line_no, base_ilvl, numid, order, offset=0):
        for source_style, segment, start, end in items:
            rank = _STYLE_ILVL[source_style]
            # 原資料可從「一、」「1.」或「(1)」起頭；依相對層級接續所在章節。
            while order and order[-1] > rank:
                order.pop()
            if not order or order[-1] != rank:
                order.append(rank)
            ilvl = min(base_ilvl + len(order) - 1, 3)
            add_para(segment, _ILVL_STYLE[ilvl], numid=numid,
                     source_line_no=line_no, source_span=(offset + start, offset + end))

    while i < n:
        line = lines[i]
        stripped = line.strip()

        # ── 表格區塊（連續 pipe 行）──
        if stripped.startswith("|"):
            block = []
            while i < n and lines[i].strip().startswith("|"):
                block.append((i + 1, lines[i]))
                i += 1
            rows = [(line_no, row) for line_no, row in block if not _is_sep_row(row)]
            if rows:
                matrix = [_split_pipe_row(row) for _line_no, row in rows]
                ncol = max(len(r) for r in matrix)
                table = doc.add_table(rows=len(matrix), cols=ncol)
                table.autofit = False
                _set_fixed_layout(table)
                _set_table_borders(table)
                # 欄寬：依各欄「內容最長字數」比例分配——長文欄（備註、地點、時間敘述、
                # 長清單…）自動加寬，短資料欄（數量/0/警戒色…）自動縮窄；同一欄名在不同
                # 表的寬窄隨內容而異（如「村里」在土石流長、在撤離短），故不寫死欄名。
                # 夾在 [3,15] 字：短欄不致過細、長欄不致獨吞整列；總和 = 可用寬度（不溢 A4）。
                # 具名表格用「人工核定欄寬比例」鎖定外觀（承辦逐欄美編結果；同一欄名在
                # 不同表寬窄需求相反，無法靠單一公式，故按標題列指定）。未登錄的表 → 依
                # 各欄內容長度自動分配（長文寬、短資料窄）。比例為相對值，總和=可用寬度。
                _TABLE_RATIOS = {
                    # 陸、一 人命傷亡：死亡/失蹤/受傷數字欄窄、備註寬（標題可折兩行）
                    ("鄉鎮市別", "死亡（人）", "失蹤（人）", "受傷（人）", "備註"):
                        (4, 3, 3, 3, 14),
                    # 肆、三 土石流：村里（村里清單）寬，其餘窄
                    ("警戒色", "鄉鎮市", "村里", "數量"): (3, 4, 12, 3),
                    # 伍、一 撤離人數：鄉鎮市/村里/數字欄略寬、撤離時間窄、長文欄寬
                    ("鄉鎮市", "村里", "地點", "預計撤離", "實際撤離", "累計撤離",
                     "撤離時間", "收容處所", "備註"): (6, 6, 7, 4, 4, 4, 6, 7, 10),
                    # 伍、二 收容情形：收容場所(名稱)最寬、聯絡人寬於聯絡電話、人數欄窄
                    ("鄉鎮市", "收容場所", "收容男", "收容女", "收容合計",
                     "聯絡人", "聯絡電話"): (4, 7, 3, 3, 3, 6, 4),
                    # 陸、三 交通災情狀況：內容(長文)最寬、類別與來源單位窄
                    ("類別", "內容", "來源單位"): (3, 12, 4),
                    ("案件編號", "災情類別", "內容", "處理情形"): (6, 4, 10, 8),
                    # 台電村里明細：戶數欄可折標題，修復日期時間保留閱讀寬度。
                    ("鄉鎮", "村里", "目前停電", "曾經停電", "已復電（推算）", "預計修復時間"):
                        (4, 4, 4, 4, 5, 10),
                    ("水位站", "水位(公尺)", "一級警戒", "二級警戒", "三級警戒", "狀態"):
                        (6, 5, 4, 4, 4, 6),
                    ("河川名稱", "水位站", "水位(公尺)", "一級警戒", "二級警戒", "三級警戒", "狀態"):
                        (4, 6, 5, 4, 4, 4, 6),
                }
                header_key = tuple(c.strip() for c in matrix[0]) if matrix else ()
                is_dispatch = (header_key[:4] == ("鄉鎮市", "受困(人)", "搶救(人)", "送水(次)")
                               and ncol in (16, 19, 20))
                ratios = _TABLE_RATIOS.get(header_key)
                if is_dispatch:
                    ratios = [1.4, 2.1, 2.1, 2.1] + [1] * (ncol-4)
                    if header_key[-1] == "其他":
                        ratios[-1] = 5
                if ratios and len(ratios) == ncol:
                    total_c: float = sum(ratios)
                    col_widths = [int(_USABLE_WIDTH * r / total_c) for r in ratios]
                elif ncol > 1:
                    col_chars: list[float] = []
                    for j in range(ncol):
                        head = len(matrix[0][j].strip()) if j < len(matrix[0]) else 0
                        data = max((len(r[j].strip()) for r in matrix[1:] if j < len(r)),
                                   default=0)
                        # 以資料內容為主、標題只折半計入（短資料、長標題欄不被標題撐寬）。
                        col_chars.append(max(3, min(15, max(data, head * 0.6))))
                    total_c = sum(col_chars, 0.0)
                    col_widths = [int(_USABLE_WIDTH * c / total_c) for c in col_chars]
                else:
                    col_widths = [_USABLE_WIDTH // ncol] * ncol  # 單欄：滿版
                for ri, row in enumerate(matrix):
                    if ri == 0 and is_dispatch:
                        for column, width in zip(table.columns, col_widths):
                            column.width = Twips(width)
                    is_header = ri == 0
                    cell_style = sid.get("TableHeader" if is_header else "TableText") \
                        or sid.get("TableText") or sid.get("Normal")
                    for ci in range(ncol):
                        cell = table.cell(ri, ci)
                        cell.width = Twips(col_widths[ci])
                        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                        cell.text = ""
                        cell_text = row[ci] if ci < len(row) else ""
                        line_no = rows[ri][0]
                        cell_entries = [
                            entry for entry in values_by_line.get(line_no, [])
                            if entry.get("column_index") in (None, ci)
                        ]
                        write_text(cell.paragraphs[0], cell_text, cell_entries)
                        for cp in cell.paragraphs:
                            if cell_style is not None:
                                cp.style = cell_style  # bold 由 TableHeader 樣式驅動，不設手動 run
                            if header_key == ("類別", "內容", "來源單位") and not is_header and ci == 1:
                                cp.alignment = WD_ALIGN_PARAGRAPH.LEFT
                        if is_header:  # 標題列底色
                            _shade_cell(cell, "D9D9D9")
                if is_dispatch:
                    _dispatch_header(table, list(header_key))
                elif header_key == ("案件編號", "災情類別", "內容", "處理情形"):
                    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
                doc.add_paragraph()  # 表格後空行
            continue

        if not stripped:
            i += 1
            continue

        # Quick-report source captions are metadata, not another numbered level.
        # Reset relative source-list depth without advancing the chapter hierarchy.
        if quick_layout and stripped.startswith('通報來源｜'):
            add_para(stripped, 'BodyText', source_line_no=i + 1)
            doc.paragraphs[-1].paragraph_format.keep_with_next = True
            body_marker_order = []
            group_numid = None
            i += 1
            continue

        # ── 標題層級（範本A：序號由 Word 多層級清單自動產生，文字不含序號）──
        heading = re.match(r"^(#{2,6})\s+(.+)$", stripped)
        if heading:
            heading_level = len(heading[1]) - 1
            htext = re.sub(
                r"^(?:[壹貳參肆伍陸柒捌玖拾一二三四五六七八九十]+[、．]|"
                r"[(（][一二三四五六七八九十\d]+[)）]|\d+[.、])\s*", "", heading[2])
            add_para(htext, f"Heading{heading_level}", source_line_no=i + 1)
            group_numid = None
            body_marker_order = []
            in_traffic = heading_level == 2 and htext.startswith("交通狀況")
            if in_traffic:
                traffic_mode_numid = 1
            if heading_level == 1 and not first_h1_done:  # 第一章下 flush 前言
                # 開設句直屬第一章，保留原範本的 567 twips 左縮排。
                for source_line_no, ptext in preamble:
                    add_para(ptext, "BodyText", left_twips=567, source_line_no=source_line_no)
                preamble = []
                first_h1_done = True
        elif stripped.startswith("# "):
            add_para(stripped[2:].strip(), "Title", source_line_no=i + 1)
        elif quick_layout and stripped.startswith("本次彙整時間"):
            add_para(stripped, "Subtitle", source_line_no=i + 1)
        elif stripped.startswith("統計截止時間"):
            # composer 把「統計截止時間…」與「彙整時間…」併成一行；人工版為兩行靠右副標。
            # 偵測「彙整時間」拆成兩段 Subtitle（各自靠右、各佔一行）。
            split_at = stripped.find("彙整時間")
            if split_at > 0:
                add_para(stripped[:split_at].strip(), "Subtitle", source_line_no=i + 1)
                add_para(stripped[split_at:].strip(), "Subtitle", source_line_no=i + 1)
            else:
                add_para(stripped, "Subtitle", source_line_no=i + 1)
        elif in_traffic and "　　" not in stripped and "：" in stripped:
            # 交通段運具行（前導全形空白已被 strip；fallback 多段行含「　　」走下方一般分支）。
            # 以首個「：」切出母標籤（鐵路/船舶…）作第三層 (一)；
            # 子項依相對深度從第四層 1. 開始，上層進位時下層重編。
            # 先切標籤亦修正「船舶：1.」冒號緊貼首項被吞的問題（rest 首標號落行首即可被切）。
            label, rest = stripped.split("：", 1)
            rest = rest.strip()
            split = _enumerator_spans(rest, quick_layout=quick_layout)
            rest_offset = line.index("：") + 1
            rest_offset += len(line[rest_offset:]) - len(line[rest_offset:].lstrip())
            if split:
                prefix, items = split
                # 引言（如鐵路「10月2日…」）併進母標籤，避免另排非編號行、亦免硬編碼縮排
                mode_text = label + "：" + prefix if prefix else label + "："
                add_para(mode_text, "ListBody2", numid=traffic_mode_numid,
                         source_line_no=i + 1, source_span=(0, rest_offset + len(prefix)))
                add_items(items, i + 1, 2, traffic_mode_numid, [], rest_offset)
            else:  # 運具無子項標號（如「鐵路：無」「南迴線：全線停駛」）→ 整行當母標籤
                add_para(stripped, "ListBody2", numid=traffic_mode_numid,
                         source_line_no=i + 1)
        else:
            raw = line.rstrip()
            split = _enumerator_spans(raw, quick_layout=quick_layout)
            if split:  # 行首單項或行內標號 → 各自成段、剝標號、套 ListBody 樣式（Word 自動長號）
                prefix, items = split
                if prefix:
                    add_para(prefix, "BodyText", source_line_no=i + 1,
                             source_span=(0, items[0][2]))
                if group_numid is None:
                    group_numid = 1
                add_items(items, i + 1, min(heading_level - 1, 3),
                          group_numid, body_marker_order)
            elif not first_h1_done:
                # 前言（開設句排在第一個「壹、」之前）→ 緩衝，待輸出「壹、」標題後再 flush
                # 到標題之下（比照人工版 壹／開設句／一、），不在頂部即時輸出。
                preamble.append((i + 1, raw))
            else:
                # 章節內文（如「人事處：…」「建設處：…」）去掉前導全形空白 →
                # 對齊 BodyText 樣式左縮排（標題文字欄），不再比標題多縮一級。
                # 子層縮排感由 ListBody/交通段分支處理，不靠此分支的前導空白。
                add_para(raw.lstrip("　"), "BodyText", source_line_no=i + 1)
        i += 1

    # 防呆：若整份沒有任何「## 」標題，殘留前言仍要輸出（不吞內文）。
    for source_line_no, ptext in preamble:
        add_para(ptext, "BodyText", source_line_no=source_line_no)

    doc.save(out_path)
    sidecar_path = Path(f"{out_path}.sources.json")
    sidecar_path.write_text(
        json.dumps(export_sources, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    Path(f"{out_path}.values.json").write_text(
        json.dumps(export_values, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return out_path


# ── 示範：用 composer 真實輸出產一份對照樣本 ─────────────────────────
def _demo_state() -> dict:
    """模擬第二十一報重點（示意資料；格式才是重點，內容可換成真實 golden state）。"""
    return {
        "run_id": "20241002150000",
        "report_seq": 21,
        "cutoff_time": "2024-10-02T15:00:00+08:00",
        "compiled_time": "2024-10-02T15:30:00+08:00",
        "work_school": "本縣今日（10/2）全縣停止上班、停止上課。",
        "raw_evidence": [
            {"type": "disaster", "category": "停班停課", "department": "人事處",
             "content": "本縣今日（10/2）全縣停止上班、停止上課。",
             "timestamp": "2024-10-02T08:00:00+08:00"},
            {"type": "disaster", "category": "水位警戒", "department": "水利處",
             "content": "尚無縣管河川達警戒水位。",
             "timestamp": "2024-10-02T14:00:00+08:00"},
            {"type": "disaster", "category": "交通運輸(鐵路、公車、船班、航空)",
             "department": "臺鐵", "content": "南迴線全線停駛；東部幹線對號列車停駛。",
             "timestamp": "2024-10-02T12:00:00+08:00"},
        ],
    }


# ⚠ 信任邊界（階段 6 code review H-05）：以下 CLI 直接把任意 Markdown 渲染成範本 A
# DOCX，**不經發布閘**。它是開發／維運工具，dashboard 與服務帳號都不得呼叫它；
# 正式輸出一律走 `/api/report-docx`（發布閘）→ `/api/board/download`（交付憑證）。

if __name__ == "__main__":
    from backend.services.report_composer import compose_markdown

    md = compose_markdown(_demo_state())
    out = os.path.join(
        _THIS_DIR, "..", "..", "docx_template", "樣本_第二十一報_系統產製.docx"
    )
    out = os.path.normpath(out)
    render_markdown_to_docx(md, out)
    print("wrote", out)
