"""處置報告數值的精確位置、來源欄位與跨報規則契約。

這個模組刻意把三種原本混在一起的識別拆開：

* ``report_location``：數字實際出現在報告哪一行、哪個字元區間、哪張表哪一格。
* ``source``：該格資料來自哪個系統、資料表、row id 與欄位。
* ``canonical_key``：跨報時用來辨識「同一業務欄位」的穩定鍵。

任何一層缺少都不能宣稱「已驗到來源」。特別是 ``value`` 本身從來不是關聯鍵；
死亡 3 人與收容所 3 處即使數值相同，也有不同的 location/source/canonical key。
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from typing import Any, Mapping, MutableMapping, Optional, Sequence


_NUMBER_RE = re.compile(r"-?\d+(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?")
_CHAPTER_RE = re.compile(r"^##\s+(.+)$")
_HEADING_PREFIX_RE = re.compile(r"^(?:[壹貳參肆伍陸柒捌玖拾]+|[一二三四五六七八九十]+)、\s*")


def _heading_key(value: Any) -> str:
    return _HEADING_PREFIX_RE.sub("", str(value or "").strip())


def _same_chapter(left: Any, right: Any) -> bool:
    a, b = _heading_key(left), _heading_key(right)
    return bool(a and b and (a == b or a.startswith(b) or b.startswith(a)))


# table_id -> (state key, report column -> source/raw field, stable row-key columns)
# 這張表就是「處置報告哪一格對應看板哪一欄」的可執行定義；不是文件中的約略描述。
TABLE_CONTRACTS: dict[str, dict[str, Any]] = {
    "equipment_dispatch_sheet": {
        "source_table": "Google Sheet 國軍", "fields": {}, "row_keys": ("鄉鎮市",),
        "use_rendered_row_label": True,
    },
    "river_levels": {
        "state_key": "river_levels", "source_table": "river",
        "fields": {"警戒值": "low", "最高水位": "height"},
        "row_keys": ("河川名稱", "水位站名稱"),
        "classes": {"警戒值": "snapshot", "最高水位": "snapshot"},
    },
    "flooding": {
        "state_key": "flooding", "source_table": "floodview",
        "fields": {"淹水": "over", "已退": "recovered", "退水中": "recovering", "備註": "remark"},
        "row_keys": ("區域",),
        "classes": {"淹水": "snapshot", "已退": "cumulative_review", "退水中": "snapshot"},
    },
    "water_facility": {
        "state_key": "water_facility", "source_table": "water",
        "fields": {"影響戶數": "affect", "已修復": "repaired", "待修復": "forrepaire", "說明": "remark"},
        "row_keys": ("單位別",),
        "classes": {"影響戶數": "cumulative_review", "已修復": "cumulative_review", "待修復": "snapshot"},
    },
    "emergency_setup": {
        "state_key": "emergency_setup", "source_table": "citycenter",
        "fields": {"成立數": "level*_city", "鄉鎮市名稱": "level*_city"},
        "row_keys": ("類別",),
        "classes": {"成立數": "snapshot"},
    },
    "debris_flow": {
        "state_key": "debris_flow", "source_table": "stone{color}",
        "fields": {"數量": "number"}, "row_keys": ("警戒色", "鄉鎮市", "村里"),
        "classes": {"數量": "snapshot"},
    },
    "climbing_liaison": {
        "state_key": "climbing_liaison", "source_table": "mountcontact",
        "fields": {"件次": "mapped_mountcontact_field", "人數": "mapped_mountcontact_field"},
        "row_keys": ("項目",), "classes": {"件次": "snapshot", "人數": "snapshot"},
    },
    "evacuation_rows": {
        "state_key": "evacuation_rows", "source_table": "evacuation",
        "fields": {"預計撤離": "predict", "實際撤離": "real", "累計撤離": "total", "撤離時間": "dotime", "地點": "point", "收容處所": "house", "備註": "remark"},
        "row_keys": ("鄉鎮市", "村里"),
        "classes": {"預計撤離": "snapshot", "實際撤離": "snapshot", "累計撤離": "cumulative_strict"},
    },
    "shelter_rows": {
        "state_key": "shelter_rows", "source_table": "shelter",
        "fields": {"收容男": "accept_m", "收容女": "accept_w", "收容合計": "accept_total", "聯絡電話": "phone"},
        "row_keys": ("鄉鎮市", "收容場所"),
        "classes": {"收容男": "snapshot", "收容女": "snapshot", "收容合計": "snapshot"},
    },
    "casualty_rows": {
        "state_key": "casualty_rows", "source_table": "casualties",
        "fields": {"死亡（人）": "death", "失蹤（人）": "missing", "受傷（人）": "injured", "備註": "remark"},
        "row_keys": ("鄉鎮市別",),
        "classes": {"死亡（人）": "cumulative_review", "失蹤（人）": "cumulative_review", "受傷（人）": "cumulative_review"},
    },
    "lifeline_rows": {
        "state_key": "lifeline_rows", "source_table": "electricity",
        "fields": {"影響數目": "affect", "搶修完成（戶、處）": "repaired", "尚待修復（戶、處）": "forrepaire", "備註": "remark"},
        "row_keys": ("項目",),
        "classes": {"影響數目": "cumulative_review", "搶修完成（戶、處）": "cumulative_review", "尚待修復（戶、處）": "snapshot"},
    },
    "traffic_incidents": {
        "state_key": "traffic_incidents", "source_table": "eventdetail",
        "fields": {"內容": "content"}, "row_keys": ("類別", "來源單位"),
        "classes": {},
    },
    "equipment_dispatch": {
        "state_key": "equipment_dispatch", "source_table": "rescue",
        "fields": {
            "受困(人)": "trap", "搶救(人)": "victims", "送水(次)": "water",
            "消防(人)": "fire1_p", "消防(車)": "fire1_c",
            "義消(人)": "fire2_p", "義消(車)": "fire2_c",
            "民間(人)": "rescue_p", "民間(車)": "rescue_c",
            "警察(人)": "police1_p", "警察(車)": "police1_c",
            "義警(人)": "police2_p", "義警(車)": "police2_c",
            "民防(人)": "folk_p", "民防(車)": "folk_c",
            "國軍(人)": "army_p", "國軍(車)": "army_c",
            "海巡(人)": "other", "海巡(車)": "other",
        },
        "row_keys": ("鄉鎮市",), "classes": {}, "use_rendered_row_label": True,
    },
    "equipment_dispatch_county_total": {
        "state_key": "equipment_dispatch_county_total", "source_table": "ERA2_A3",
        "fields": {
            "受困(人)": "trapped", "搶救(人)": "rescues", "送水(次)": "water_supplies",
            "消防(人)": "fire_staff", "消防(車)": "fire_vehicles",
            "義消(人)": "fire_vol_staff", "義消(車)": "fire_vol_vehicles",
            "民間(人)": "folk_staff", "民間(車)": "folk_vehicles",
            "警察(人)": "police_staff", "警察(車)": "police_vehicles",
            "義警(人)": "police_vol_staff", "義警(車)": "police_vol_vehicles",
            "民防(人)": "military_vol_staff", "民防(車)": "military_vol_vehicles",
            "國軍(人)": "military_staff", "國軍(車)": "military_vehicles",
            "海巡(人)": "ocean_staff", "海巡(車)": "ocean_vehicles",
        },
        "row_keys": ("鄉鎮市",), "classes": {}, "force_source_field": True,
    },
}


TEXT_FIELD_CONTRACTS: dict[str, dict[str, Any]] = {
    "support_notice": {"source_table": "eventdetail", "source_field": "content", "class": "text"},
    "support_notice_time": {"source_table": "eventdetail", "source_field": "addtime", "class": "text"},
    "case_control_summary": {"source_table": "eventdetail", "source_field": "content", "class": "snapshot"},
    "disaster_content": {"source_table": "eventdetail", "source_field": "content", "class": "snapshot"},
    "case_remark": {"source_table": "eventdetail", "source_field": "content", "class": "snapshot"},
    "important_msg": {"source_table": "eventdetail", "source_field": "content", "class": "snapshot"},
    "warning_zone": {"source_table": "eventdetail", "source_field": "content", "class": "snapshot"},
    "work_school": {"source_table": "eventdetail", "source_field": "content", "class": "snapshot"},
    "fisher_relocation": {"source_table": "fisherman", "source_field": "total", "class": "cumulative_review"},
    "summary_power": {"derived_from": ("lifeline_rows", "water_facility")},
    "summary_casualty": {"derived_from": ("casualty_rows",)},
    "summary_river": {"derived_from": ("river_levels",)},
    "summary_shelter": {"derived_from": ("evacuation_rows", "shelter_rows")},
    "traffic_summary": {"derived_from": ("traffic_incidents",)},
}


def _cell_spans(line: str) -> list[tuple[int, int, str]]:
    """回 Markdown pipe-table 各 cell 的 (start, end, text)。composer 會把資料內 | 轉全形。"""
    pipes = [idx for idx, char in enumerate(line) if char == "|"]
    spans: list[tuple[int, int, str]] = []
    for left, right in zip(pipes, pipes[1:]):
        start, end = left + 1, right
        while start < end and line[start].isspace():
            start += 1
        while end > start and line[end - 1].isspace():
            end -= 1
        spans.append((start, end, line[start:end]))
    return spans


def _markdown_tables(markdown: str) -> list[dict[str, Any]]:
    lines = markdown.splitlines()
    chapter: Optional[str] = None
    tables: list[dict[str, Any]] = []
    idx = 0
    while idx < len(lines):
        heading = _CHAPTER_RE.match(lines[idx].strip())
        if heading:
            chapter = heading.group(1).strip()
        if (idx + 1 < len(lines) and lines[idx].lstrip().startswith("|")
                and re.match(r"^\s*\|(?:\s*:?-+:?\s*\|)+\s*$", lines[idx + 1])):
            headers = [cell[2] for cell in _cell_spans(lines[idx])]
            rows: list[dict[str, Any]] = []
            row_idx = idx + 2
            while row_idx < len(lines) and lines[row_idx].lstrip().startswith("|"):
                rows.append({"line_no": row_idx + 1, "line": lines[row_idx],
                             "cells": _cell_spans(lines[row_idx])})
                row_idx += 1
            tables.append({"chapter": chapter, "headers": headers, "header_line": idx + 1,
                           "rows": rows, "used": False})
            idx = row_idx
            continue
        idx += 1
    return tables


def _token_span(text: str, token_index: int, expected: Any = None) -> Optional[tuple[int, int]]:
    matches = list(_NUMBER_RE.finditer(text.translate(str.maketrans("０１２３４５６７８９．", "0123456789."))))
    if 0 <= token_index < len(matches):
        m = matches[token_index]
        return m.start(), m.end()
    expected_s = str(expected) if expected is not None else None
    for m in matches:
        if expected_s is None or m.group(0).replace(",", "") == expected_s.replace(",", ""):
            return m.start(), m.end()
    return None


def bind_report_locations(markdown: str, records: Sequence[MutableMapping[str, Any]]) -> list[dict]:
    """把 composer trace 綁到 Markdown 的確切 token；不以數值大小尋找來源。

    表格以 ``headers + row_index + column_index + token_index_in_cell`` 定位；非表格文字
    才依 trace 產生順序，在同一章節內向後尋找該段的下一個 token。綁不到就保留
    ``location_bound=False``，下游必須 fail closed。
    """
    tables = _markdown_tables(markdown)
    lines = markdown.splitlines()
    table_groups: dict[str, list[MutableMapping[str, Any]]] = defaultdict(list)
    free: list[MutableMapping[str, Any]] = []
    for record in records:
        # 再次定位失敗時不得沿用舊座標。
        record["location_bound"] = False
        for key in ("line_no", "start", "end", "location_id", "docx_bookmark"):
            record.pop(key, None)
        if record.get("table_headers") is not None and record.get("row_index") is not None:
            table_groups[str(record.get("table_call_id"))].append(record)
        else:
            free.append(record)

    for group in table_groups.values():
        sample = group[0]
        headers = list(sample.get("table_headers") or [])
        chapter = sample.get("chapter")
        table = next((
            t for t in tables
            if not t["used"] and t["headers"] == headers
            and (not chapter or _same_chapter(t.get("chapter"), chapter))
        ), None)
        if table is None:
            continue
        table["used"] = True
        for record in group:
            ri = int(record.get("row_index") or 0)
            ci = int(record.get("column_index") or 0)
            if ri >= len(table["rows"]) or ci >= len(table["rows"][ri]["cells"]):
                continue
            row = table["rows"][ri]
            cell_start, _cell_end, cell_text = row["cells"][ci]
            span = _token_span(cell_text, int(record.get("token_index_in_cell") or 0),
                               record.get("rendered"))
            if span is None:
                continue
            start, end = cell_start + span[0], cell_start + span[1]
            _set_location(record, row["line_no"], start, end, row["line"], table, ri, ci)

    # 非表格 trace 依章節與既有順序綁定；游標分章，避免標題中的報次 3 誤綁死亡 3。
    cursors: dict[str, tuple[int, int]] = {}
    for record in free:
        chapter = _heading_key(record.get("chapter"))
        start_line, start_char = cursors.get(chapter, (0, 0))
        chapter_started = not chapter
        hit = None
        for line_idx, line in enumerate(lines):
            heading = _CHAPTER_RE.match(line.strip())
            if heading:
                current = _heading_key(heading.group(1))
                if chapter_started and chapter and not _same_chapter(current, chapter):
                    break
                chapter_started = _same_chapter(current, chapter)
            if not chapter_started or line_idx < start_line:
                continue
            begin = start_char if line_idx == start_line else 0
            anchor = record.get("text_anchor")
            if anchor:
                anchor_start = line.find(anchor)
                if anchor_start < 0:
                    continue
                span = _token_span(anchor, int(record.get("token_index_in_anchor") or 0), record.get("rendered"))
                if span is None or anchor_start + span[0] < begin:
                    continue
                hit = (line_idx, anchor_start + span[0], anchor_start + span[1], line)
                break
            candidates = list(_NUMBER_RE.finditer(line.translate(str.maketrans("０１２３４５６７８９．", "0123456789.")), begin))
            rendered = str(record.get("rendered") or "").replace(",", "")
            match = next((m for m in candidates if m.group(0).replace(",", "") == rendered), None)
            if match:
                hit = (line_idx, match.start(), match.end(), line)
                break
        if hit:
            line_idx, start, end, line = hit
            _set_location(record, line_idx + 1, start, end, line, None, None, None)
            cursors[chapter] = (line_idx, end)

    return [dict(record) for record in records]


def _set_location(record: MutableMapping[str, Any], line_no: int, start: int, end: int,
                  line: str, table: Optional[Mapping[str, Any]], row_index: Optional[int],
                  column_index: Optional[int]) -> None:
    location_id = f"L{line_no}:C{start + 1}-{end}"
    bookmark = "vp_" + hashlib.sha1(
        f"{record.get('trace_id')}|{location_id}".encode("utf-8")
    ).hexdigest()[:12]
    record.update({
        "location_bound": True,
        "location_id": location_id,
        "line_no": line_no,
        "start": start,
        "end": end,
        "excerpt": line.strip()[:160],
        "block_type": "table" if table else "paragraph",
        "table_header_line": table.get("header_line") if table else None,
        "row_index": row_index if row_index is not None else record.get("row_index"),
        "column_index": column_index if column_index is not None else record.get("column_index"),
        "docx_bookmark": bookmark,
    })


def canonical_row_key(record: Mapping[str, Any]) -> str:
    """跨報穩定列鍵。合計列不與明細列混用。"""
    explicit = record.get("row_key")
    if explicit:
        return str(explicit)
    return str(record.get("row_label") or f"row-{record.get('row_index', 0)}")


def apply_contract(records: Sequence[MutableMapping[str, Any]], state: Mapping[str, Any]) -> list[dict]:
    """依可執行欄位表補上來源座標、欄位分類與跨報 canonical key。"""
    registry = state.get("_value_source_registry") or {}
    for record in records:
        table_id = str(record.get("table_id") or "")
        column = str(record.get("column") or record.get("field") or "")
        contract = TABLE_CONTRACTS.get(table_id) or {}
        source_field = (contract.get("fields") or {}).get(column)
        row_key = canonical_row_key(record)
        state_rows = state.get(contract.get("state_key")) if contract.get("state_key") else None
        row_index = record.get("row_index")
        if (not contract.get("use_rendered_row_label")
                and isinstance(state_rows, list) and isinstance(row_index, int)
                and row_index < len(state_rows)):
            state_row = state_rows[row_index]
            if isinstance(state_row, dict):
                key_parts = [str(state_row.get(key) or "").strip()
                             for key in (contract.get("row_keys") or ())]
                if any(key_parts):
                    row_key = "/".join(key_parts)
        registry_key = f"{table_id}|{record.get('row_index', 0)}|{column}"
        source = registry.get(registry_key)
        if source is None and isinstance(record.get("source"), dict):
            candidate = record.get("source") or {}
            # 舊的 {origin:state,state_key:...} 不是資料來源座標，不能當作來源通過。
            if all(candidate.get(k) for k in
                   ("source_system", "source_locator", "source_field", "source_record_id")):
                source = candidate
        if source is not None and source_field and contract.get("force_source_field"):
            source = dict(source)
            source["source_field"] = f"{contract.get('source_table')}.{source_field}"
        record["source"] = source
        record["source_table"] = contract.get("source_table")
        record["source_field"] = source_field or (source or {}).get("source_field")
        record["row_key"] = row_key
        record["field_class"] = (contract.get("classes") or {}).get(column, "snapshot")
        if source_field in {"remark", "content", "phone", "dotime", "point", "house"}:
            record["field_class"] = "text"
        record["canonical_key"] = f"{table_id}:{row_key}:{column}"
        derivation = str(record.get("derivation") or "")
        if "查無" in derivation or "骨架" in derivation:
            record["placeholder"] = True
            record["field_class"] = "no_data_placeholder"

        if record.get("derived") and not record.get("source_inputs"):
            inputs = []
            prefix = f"{table_id}|"
            for key, descriptor in registry.items():
                same_total_column = (
                    table_id != "equipment_dispatch"
                    or not record.get("row_label") == "合計"
                    or str(key).endswith(f"|{column}")
                )
                if (str(key).startswith(prefix) and same_total_column
                        and descriptor not in inputs):
                    inputs.append(descriptor)
            if inputs:
                record["source_inputs"] = inputs

        if not table_id:
            text_contract = TEXT_FIELD_CONTRACTS.get(str(record.get("field") or ""), {})
            text_source = registry.get(f"text|{record.get('field')}")
            if text_source is not None:
                record["source"] = text_source
            record["source_table"] = text_contract.get("source_table")
            record["source_field"] = text_contract.get("source_field")
            record["field_class"] = text_contract.get("class", record.get("field_class", "snapshot"))
            record["canonical_key"] = (
                f"text:{record.get('field') or 'unknown'}:{record.get('location_id') or record.get('trace_id')}"
            )
            derived_from = text_contract.get("derived_from")
            if derived_from:
                record["derived"] = True
                record["derivation"] = record.get("derivation") or (
                    "依 " + ", ".join(derived_from) + " 結構欄位規則彙整"
                )
                inputs = []
                prefixes = tuple(f"{name}|" for name in derived_from)
                for key, descriptor in registry.items():
                    if str(key).startswith(prefixes) and descriptor not in inputs:
                        inputs.append(descriptor)
                record["source_inputs"] = inputs
    return [dict(record) for record in records]
