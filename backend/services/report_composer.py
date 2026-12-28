"""
Report Composer — 處置報告 deterministic 組裝器（對齊人工版《鳳凰颱風處置報告》）。

為什麼存在：
    本機 LLM（gemma4:12b）無法穩定產出矩陣表格、也無法可靠做蒲福風級/雨量分級換算，
    且常殘留 [EVD-xxx] 後台代碼。政府正式處置報告要求格式嚴謹、不得杜撰。
    因此把「整份報告骨架 + 換算邏輯」抽成純函式，由程式 deterministically 組裝，
    LLM 僅（可選）用於「壹、災情簡要」的敘述潤飾。

設計原則：
    - 完整骨架：無資料來源的章節（肆/伍/陸維生管線/柒矩陣）仍照人工版渲染完整表格，
      無資料處填 0 或標準公務官話（誠實、不杜撰）。
    - 換算用程式碼：蒲福風級、雨量分級皆為純函式，可重現、可 pytest。
    - 不留機器感：正文不含 [EVD-xxx]，不附「參考來源」獨立區塊；資料來源以括號標於章節旁。

資料來源：state["raw_evidence"]（由 backend/services/dashboard_payload.py 產生）。
    rainfall content：station_name / township / rainfall_1hr / rainfall_3hr / rainfall_24hr
    wind     content：station_name / township / wind_speed / gust_speed / wind_direction
    disaster content：category / content / department / timestamp
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, List, Optional

from backend.models.evidence import SourceDescriptor
from backend.services.dispatch_sheet import compose_dispatch
from backend.services.emic_a3a_imports import compose_a3a
from backend.services.water_period import consistent_daily_total, cumulative_households
from backend.services.report_text_rules import RAIN_NOTE, WIND_NOTE
from backend.utils.time_utils import TZ_TAIPEI

# 數值來源追溯（階段 5）：只借用「怎麼把一段文字裡的數字認出來」這一件事，
# 判定邏輯全部留在 value_provenance，本檔不下任何合格與否的結論。
# 千分位須三位一組，與 value_provenance._NUMBER_RE 同一套文法（全形逗號不是千分位）。
_TRACE_NUMBER_RE = re.compile(r"-?\d+(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?")


def _trace_number(value: Any) -> Optional[float]:
    """把要寫進報告的一格值轉成可比對的數字；非數值回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None

# ── 臺東縣 16 鄉鎮市（柒矩陣 / 應變中心成立表逐列渲染用；依人工版慣用順序）──
TAITUNG_TOWNSHIPS: List[str] = [
    "臺東市", "成功鎮", "關山鎮", "卑南鄉", "大武鄉", "太麻里鄉", "東河鄉",
    "長濱鄉", "鹿野鄉", "池上鄉", "綠島鄉", "延平鄉", "海端鄉", "達仁鄉",
    "金峰鄉", "蘭嶼鄉",
]

# ── 標準公務官話 Placeholder（無災情/0 時填空，取代單一「無」）──
PLACEHOLDERS = {
    "work_school": "未提供停班停課通報，待確認。",
    "power": "未提供電力災情說明，待確認。",
    "water": "未提供供水災情說明，待確認。",
    "telecom": "未提供通訊災情說明，待確認。",
    # 撤離/收容含時間，於組裝時以 .format(time=...) 帶入
    "evacuation": "截至本報統計時間{time}，未提供疏散撤離資料，待確認。",
    "shelter": "截至本報統計時間{time}，未提供收容資料，待確認。",
}

# 柒、出動救災 縱向統計單位（每單位細分 人/車）
_RESCUE_UNITS = ["消防", "義消", "民間", "警察", "義警", "民防", "國軍", "海巡"]

# 參章雨量/風速表僅列數值最大的前 N 站（承辦回饋：全列太長，決策只需最大值）
WEATHER_TOP_N = 5


def _top_n_note(total: int) -> str:
    """表格截斷註記；讓讀者知道表格非全量測站。"""
    return f"（僅列前{WEATHER_TOP_N}大測站，其餘{total - WEATHER_TOP_N}站略）"


def rainfall_amount(c: dict):
    """雨量代表值：24hr→3hr→1hr 擇一（前5排序與參.一表格「雨量(毫米)」同源）。"""
    return c.get("rainfall_24hr") or c.get("rainfall_3hr") or c.get("rainfall_1hr") or 0


def _rainfall_amount_field(c: dict) -> Optional[str]:
    """回傳 rainfall_amount() 實際採用的欄位，不用數值大小反猜來源。"""
    for field in ("rainfall_24hr", "rainfall_3hr", "rainfall_1hr"):
        if c.get(field):
            return field
    # 三欄皆為 0 時 rainfall_amount 回 0；仍優先綁到實際存在的最高時距欄。
    return next((field for field in ("rainfall_24hr", "rainfall_3hr", "rainfall_1hr")
                 if field in c and c.get(field) is not None), None)


def _source_for_field(source: Any, field: Optional[str]) -> Optional[dict]:
    if not isinstance(source, dict) or not field:
        return None
    return {**source, "source_field": field}


def top_rainfall_rows(rainfall: list) -> list:
    """雨量前 N 大測站（參.一表格與 Agent B 評分口徑共用，DEVLOG-046）。"""
    return sorted(rainfall or [], key=lambda c: rainfall_amount(c) or 0, reverse=True)[:WEATHER_TOP_N]


def _wind_sort_key(c: dict):
    # 陣風優先降冪，同值比平均風；缺值以 -1 排最後。排序不代表特報發布。
    # （isinstance 判缺值而非 `or -1`，避免 0.0 被當缺值）
    gs = c.get("gust_speed")
    ws = c.get("wind_speed")
    return (
        gs if isinstance(gs, (int, float)) else -1,
        ws if isinstance(ws, (int, float)) else -1,
    )


def top_wind_rows(wind: list) -> list:
    """風速前 N 大測站（陣風優先；參.二表格與 Agent B 評分口徑共用，DEVLOG-046）。"""
    return sorted(wind or [], key=_wind_sort_key, reverse=True)[:WEATHER_TOP_N]

_EVD_PATTERN = re.compile(r"\s*\[EVD-[^\]]+\]")

# ── 災情看板 category → 報告章節 路由表 ──────────────────────────
# 依 mock-site/golden-sample.json 的監控分類對應人工版各章節。看板事件依此
# 路由到對應章節（而非全擠進「貳.一 案件管制」）；不在表中的分類落入案件管制。
CATEGORY_ROUTING = {
    "水位警戒": "river",                                  # 壹.六 河川水位
    "交通運輸(道路)": "traffic",                          # 壹.七 交通
    "交通運輸(鐵路、公車、船班、航空)": "traffic",
    "停班停課": "work_school",                            # 壹.二 上班、上課
    "疏散撤離": "evacuation",                             # 壹.九 / 伍.一
    "收容安置": "shelter",                                # 壹.九 / 伍.二
    "人員傷亡": "casualty",                               # 陸.一 人命傷亡（備註）
    "維生管線(電力)": "power",                            # 陸.二
    "維生管線(自來水)": "water",                          # 陸.二
    "維生管線(通訊)": "telecom",                          # 陸.二
    "重要即時訊息": "important_msg",                       # 貳.二
}


def _route_disasters(disasters: list) -> tuple[dict, list]:
    """把災情看板事件依 category 路由到章節。

    Returns:
        (routed, cases)
        - routed[section_key] = [event, …]：已分章節的事件（key 見 CATEGORY_ROUTING 值）
        - cases = [event, …]：未匹配任何章節的事件 → 進「貳.一 案件管制」catch-all
    """
    routed: dict = {}
    cases: list = []
    for d in disasters or []:
        category = (d.get("category") or "").strip()
        section = CATEGORY_ROUTING.get(category)
        if section:
            routed.setdefault(section, []).append(d)
        else:
            cases.append(d)
    return routed, cases


def _event_line(d: dict) -> str:
    """把單筆看板事件組成一行可讀敘述：「(單位) 內容」，清除 EVD 代碼。"""
    dept = (d.get("department") or "").strip()
    body = clean_evidence_codes((d.get("content") or "").strip()).replace("\n", " ")
    if dept and not body.startswith(dept):
        return f"{dept}：{body}" if body else dept
    return body or dept


def _layout_notices(events, label, *, chapter, trace=None):
    """Quick report detail blocks retain each notice and its own source time."""
    from backend.services.layout_readability import notice_heading
    lines = []
    for event in events or []:
        content = clean_evidence_codes(str(event.get('content') or '').strip())
        if not content:
            continue
        heading = '通報來源｜' + notice_heading(event, label)
        lines += ['', heading, '']
        source = event.get('_evidence_source')
        if trace is not None:
            time_source = dict(source or {})
            if time_source.get('source_field') == 'eventdetail.content':
                time_source['source_field'] = 'eventdetail.addtime'
            trace.record_text(heading, chapter=chapter, field='notice_time', source=time_source)
        for line in content.splitlines():
            lines.append(line)
            if trace is not None:
                trace.record_text(line, chapter=chapter, field='notice_content', source=source)
        if '正常停駛' in content:
            lines += ['', '原文用語待確認：「正常停駛」語意不明，須向通報單位確認；本稿未推定為正常行駛或停駛。']
    return lines


# ── 換算純函式 ──────────────────────────────────────────────────

def beaufort_level(speed_ms: Optional[float]) -> Optional[int]:
    """m/s → 蒲福風級（0–12）。None/負值回 None。

    標準對照（風速上界，含）：
        0:<0.3 1:1.5 2:3.3 3:5.4 4:7.9 5:10.7 6:13.8 7:17.1
        8:20.7 9:24.4 10:28.4 11:32.6 12:≥32.7
    """
    if speed_ms is None:
        return None
    try:
        v = float(speed_ms)
    except (ValueError, TypeError):
        return None
    if v < 0:
        return None
    upper = [0.2, 1.5, 3.3, 5.4, 7.9, 10.7, 13.8, 17.1, 20.7, 24.4, 28.4, 32.6]
    for level, bound in enumerate(upper):
        if v <= bound:
            return level
    return 12


def wind_text(wind_speed: Optional[float], gust: Optional[float]) -> str:
    """輸出純文字「平均風 X 級、陣風 Y 級」。

    嚴禁輸出 m/s 數值或測站代碼。缺某一項則略過該段；皆缺回「統計中」。
    """
    parts: List[str] = []
    avg = beaufort_level(wind_speed)
    if avg is not None:
        parts.append(f"平均風{avg}級")
    g = beaufort_level(gust)
    if g is not None:
        parts.append(f"陣風{g}級")
    return "、".join(parts) if parts else "統計中"


def rainfall_class(
    hr1: Optional[float], hr3: Optional[float], hr24: Optional[float]
) -> str:
    """依中央氣象署標準回傳降雨分級；未達「大雨」回空字串。

    超大豪雨：24h ≥ 500
    大豪雨　：24h ≥ 350 或 3h ≥ 200
    豪雨　　：24h ≥ 200 或 3h ≥ 100
    大雨　　：24h ≥ 80  或 1h ≥ 40
    """
    def _f(x):
        try:
            return float(x) if x is not None else None
        except (ValueError, TypeError):
            return None

    h1, h3, h24 = _f(hr1), _f(hr3), _f(hr24)
    if h24 is not None and h24 >= 500:
        return "超大豪雨"
    if (h24 is not None and h24 >= 350) or (h3 is not None and h3 >= 200):
        return "大豪雨"
    if (h24 is not None and h24 >= 200) or (h3 is not None and h3 >= 100):
        return "豪雨"
    if (h24 is not None and h24 >= 80) or (h1 is not None and h1 >= 40):
        return "大雨"
    return ""


def clean_evidence_codes(text: str) -> str:
    """移除正文中殘留的 [EVD-xxx] 後台代碼（消除機器感）。"""
    if not text:
        return text
    return _EVD_PATTERN.sub("", text).strip()


# 標題行開頭的序號 token（壹/貳…拾 或 一/二…十 + 頓號）。只吃「行首緊接 ## 標記」的
# 那一個序號，不碰標題內文的頓號（如「電力、民生用水」）。範本A 改由 Word 自動編號後，
# composer 不再自帶序號，否則會「壹、壹、」重複。
_HEADING_SEQ_PATTERN = re.compile(
    r"(?m)^(#{2,6} )(?:[壹貳參肆伍陸柒捌玖拾]+|[一二三四五六七八九十]+)、"
)


def strip_heading_sequence(md: str) -> str:
    """拿掉 ##/### 標題行開頭的中文序號（壹、/一、），序號交給 Word 多層級清單自動產生。"""
    return _HEADING_SEQ_PATTERN.sub(r"\1", md)


# ── 時間格式 ────────────────────────────────────────────────────

def _to_minguo(iso_or_text: str) -> str:
    """ISO 時間 → 民國年『民國年/月/日 時：分』；無法解析時原樣回傳。"""
    try:
        dt = datetime.fromisoformat(iso_or_text)
    except (ValueError, TypeError):
        return iso_or_text or "統計中"
    return f"{dt.year - 1911}/{dt.month}/{dt.day} {dt.hour:02d}：{dt.minute:02d}"


def _hhmm(iso_or_text: str) -> str:
    """ISO 時間 → 『HH時MM分』；無法解析時回空字串（官話填空用）。"""
    try:
        dt = datetime.fromisoformat(iso_or_text)
    except (ValueError, TypeError):
        return ""
    return f"{dt.hour:02d}時{dt.minute:02d}分"


_CN_DIGITS = "零一二三四五六七八九"


def _int_to_cn(n: int) -> str:
    """1–99 阿拉伯數字 → 中文報次數字（21→二十一、10→十、35→三十五）。"""
    if not isinstance(n, int) or n <= 0:
        return str(n)
    if n < 10:
        return _CN_DIGITS[n]
    if n < 20:
        return "十" + (_CN_DIGITS[n % 10] if n % 10 else "")
    return _CN_DIGITS[n // 10] + "十" + (_CN_DIGITS[n % 10] if n % 10 else "")


def _report_title(run_id: str, report_seq: Optional[int], hour: str = "") -> str:
    """臺東縣災害應變中心處置報告內容(第N報-HH時)。

    報次用中文（第二十一報）。小時優先取自 run_id 時間戳（live 格式
    RUN-YYYYMMDDHHMMSS-…）；回放時 run_id 為事件名（如「山陀兒」）無法解析 →
    改用 hour（由統計截止/彙整時間導出）。
    """
    seq = report_seq if isinstance(report_seq, int) and report_seq > 0 else 1
    h = ""
    if run_id and len(run_id) >= 14:
        try:
            h = f"{int(run_id[12:14]):02d}時"
        except (ValueError, IndexError):
            h = ""
    if not h:
        h = hour
    suffix = f"-{h}" if h else ""
    return f"臺東縣災害應變中心處置報告內容(第{_int_to_cn(seq)}報{suffix})"


# ── raw_evidence 分流 ──────────────────────────────────────────

def _split_evidence(raw_evidence: list):
    """分流 content，並以內部鍵保留 Evidence 的結構化來源。"""
    rainfall, wind, disasters = [], [], []
    for ev in raw_evidence or []:
        content = ev.get("content") or {}
        if isinstance(content, dict):
            content = dict(content)
            if ev.get("source") is not None:
                content["_evidence_source"] = ev["source"]
        stype = ev.get("source_type", "")
        if stype == "Fire_Dept_Scraper" or "category" in content:
            disasters.append(content)
        elif "wind_speed" in content or "gust_speed" in content:
            wind.append(content)
        elif any(k in content for k in ("rainfall_1hr", "rainfall_3hr", "rainfall_24hr")):
            rainfall.append(content)
    return rainfall, wind, disasters


def collect_report_sources(raw_evidence: list) -> list[dict]:
    """彙整本報有效 SourceDescriptor；壞/舊資料略過，首見順序穩定去重。"""
    sources: list[dict] = []
    seen: set[tuple] = set()
    for ev in raw_evidence or []:
        if not isinstance(ev, dict) or ev.get("source") is None:
            continue
        source = SourceDescriptor.from_dict(ev.get("source"))
        if source is None:
            continue
        data = source.to_dict()
        key = tuple(sorted(data.items()))
        if key not in seen:
            seen.add(key)
            sources.append(data)
    return sources


def _station_label(content: dict) -> str:
    label = f"{content.get('township') or ''}{content.get('station_name') or ''}".strip()
    return label or "未知測站"


def _s(v) -> str:
    """欄位值→安全表格文字：None→空、去頭尾空白、跳脫 pipe/換行。"""
    if v is None:
        return ""
    return str(v).strip().replace("|", "｜").replace("\n", " ")


class ValueTrace:
    """記錄「每個寫進報告的數字，是從哪個欄位來的」（階段 5 / DEVLOG-061）。

    為什麼要有它：本檔是全系統唯一把數字變成純文字的地方。數字一旦 join 進 Markdown
    就再也分不出它是看板哪一欄、還是程式算出來的。`value_provenance` 要做「每個數值
    都對得回來源」，就必須在**寫下去的當下**留紀錄。

    刻意的設計：
    - **完全可選**。不傳 trace 時所有 record_* 都是 no-op，`compose_markdown()` 行為零變化。
    - **只記錄，不判斷**。合不合格是 `value_provenance` 的事，本類別不下任何結論。
    - **換算與加總標 derived**。蒲福風級、柒章合計不是任何一欄的原值，硬說它「來自某欄」
      就是造假；標成 derived 並記 derivation，才誠實。
    """

    def __init__(self) -> None:
        self.records: List[dict] = []
        self._seq = 0
        self._table_seq = 0

    def _next_id(self) -> str:
        self._seq += 1
        return f"TV-{self._seq:04d}"

    def record(self, value, *, chapter: Optional[str] = None,
               table_id: Optional[str] = None, column: Optional[str] = None,
               row_label: Optional[str] = None, field: Optional[str] = None,
               source: Optional[dict] = None, derived: bool = False,
               derivation: Optional[str] = None,
               row_index: Optional[int] = None,
               column_index: Optional[int] = None,
               token_index_in_cell: int = 0,
               table_headers: Optional[Sequence[str]] = None,
               table_call_id: Optional[str] = None,
               row_key: Optional[str] = None) -> Optional[dict]:
        """記一個數值。非數值（文字、None、空字串）直接略過，回傳新增的那筆記錄。"""
        number = _trace_number(value)
        if number is None:
            return None
        record = {
            "trace_id": self._next_id(),
            "value": number,
            "rendered": _s(value),
            "chapter": chapter,
            "table_id": table_id,
            "column": column,
            "row_label": row_label,
            "field": field,
            "source": source,
            "derived": bool(derived),
            "derivation": derivation,
            "row_index": row_index,
            "column_index": column_index,
            "token_index_in_cell": token_index_in_cell,
            "table_headers": list(table_headers) if table_headers is not None else None,
            "table_call_id": table_call_id,
            "row_key": row_key,
            "location_bound": False,
        }
        self.records.append(record)
        return record

    def record_table(self, headers: Sequence[str], rows: Sequence[Sequence[Any]], *,
                     chapter: Optional[str] = None, table_id: Optional[str] = None,
                     source: Optional[dict] = None, derived: bool = False,
                     derivation: Optional[str] = None,
                     derived_row_labels: Optional[Sequence[str]] = None) -> None:
        """把表格每一個數字格記下來，欄名取表頭、列名取該列第一格。

        兩件容易漏掉、但漏掉就會誤報的事：

        1. **備註欄的文字裡也有數字**（「結構表仍停電 969 戶」「台電通報 12 處」）。
           那些數字一樣來自看板，只是沒有獨立欄位，因此文字格也要拆進去登記。
        2. **合計列與 0 骨架列不是任何一欄的原值**。合計是本表加總、0 骨架是「查無資料
           所以填 0」。兩者都標 derived 並寫明理由，不冒充成來自資料來源的數字。
        """
        derived_labels = set(derived_row_labels or ())
        self._table_seq += 1
        table_call_id = f"TBL-{self._table_seq:03d}"
        for row_index, row in enumerate(rows or []):
            cells = list(row)
            row_label = _s(cells[0]) if cells else None
            row_derived = derived or (row_label in derived_labels)
            row_derivation = derivation
            if row_label in derived_labels and not row_derivation:
                row_derivation = f"本表 {row_label} 列由同表各列加總"
            for idx, cell in enumerate(cells):
                if idx == 0:
                    continue  # 第一格是列名（鄉鎮市／項目），不是業務數值
                column = headers[idx] if idx < len(headers) else None
                if _trace_number(cell) is not None:
                    self.record(cell, chapter=chapter, table_id=table_id,
                                column=column, row_label=row_label, source=source,
                                derived=row_derived, derivation=row_derivation,
                                row_index=row_index, column_index=idx,
                                table_headers=headers, table_call_id=table_call_id)
                    continue
                # 文字格（多半是備註）——裡面的數字同樣來自看板，逐一登記。
                for record in self.record_text(cell, chapter=chapter, table_id=table_id,
                                               field=column, source=source,
                                               row_index=row_index, column_index=idx,
                                               table_headers=headers,
                                               table_call_id=table_call_id):
                    record["column"] = column
                    record["row_label"] = row_label

    def record_text(self, text: Optional[str], *, chapter: Optional[str] = None,
                    field: Optional[str] = None, table_id: Optional[str] = None,
                    source: Optional[dict] = None,
                    row_index: Optional[int] = None,
                    column_index: Optional[int] = None,
                    table_headers: Optional[Sequence[str]] = None,
                    table_call_id: Optional[str] = None,
                    row_key: Optional[str] = None) -> List[dict]:
        """把一段**來自資料來源的自由文字**裡的數字全部記下來，回傳新增的記錄。

        看板的一行式摘要（「曾停電2763戶，已修復1794戶，仍停電969戶」）與承辦人自己
        打的事件描述都屬於這類：數字確實來自資料來源，只是沒有結構化欄位。
        **只能用在真的來自 state 的文字上**——寫死的官話與法規門檻不可以走這裡。
        """
        added: List[dict] = []
        if not text:
            return added
        for token_index, match in enumerate(_TRACE_NUMBER_RE.finditer(str(text))):
            record = self.record(match.group(0), chapter=chapter, field=field,
                                 table_id=table_id, source=source,
                                 row_index=row_index, column_index=column_index,
                                 token_index_in_cell=token_index,
                                 table_headers=table_headers,
                                 table_call_id=table_call_id, row_key=row_key)
            if record is not None:
                raw_text = str(text)
                line_start = raw_text.rfind("\n", 0, match.start()) + 1
                line_end = raw_text.find("\n", match.end())
                if line_end < 0:
                    line_end = len(raw_text)
                record["text_anchor"] = raw_text[line_start:line_end].strip()
                record["token_index_in_anchor"] = len(list(_TRACE_NUMBER_RE.finditer(raw_text[line_start:match.start()])))
                added.append(record)
        return added


def _pipe_table(headers: List[str], rows: list, *,
                trace: Optional[ValueTrace] = None,
                chapter: Optional[str] = None,
                table_id: Optional[str] = None,
                source: Optional[dict] = None,
                derived: bool = False,
                derivation: Optional[str] = None,
                derived_row_labels: Optional[Sequence[str]] = None) -> List[str]:
    """組 Markdown pipe 表格（含表頭分隔列）。rows 為「值清單」的清單。

    傳入 trace 時，同時把每一格數字登記到數值來源追溯（階段 5）。
    """
    if trace is not None:
        trace.record_table(headers, rows, chapter=chapter, table_id=table_id,
                           source=source, derived=derived, derivation=derivation,
                           derived_row_labels=derived_row_labels)
    out = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for row in rows:
        out.append("| " + " | ".join(_s(c) for c in row) + " |")
    return out


# ── 各章節組裝 ──────────────────────────────────────────────────

def _item(title: str, text: Optional[str]) -> str:
    """壹章一行式子節：有摘要文字→『### 標題\\n文字』，否則→『### 標題：無』。"""
    body = (text or "").strip()
    return f"### {title}\n{body}" if body else f"### {title}：未提供，待確認"


def _section_1(
    routed: dict, work_school: str, evac_time: str, summary: Optional[dict] = None,
    traffic_summary: Optional[str] = None, trace: Optional[ValueTrace] = None,
    layout_state: Optional[Mapping[str, Any]] = None,
) -> str:
    """壹、災情簡要（鏡像人工版第21報 7 項：上班上課 / 電力 / 人命傷亡情形 /
    警戒區域劃設 / 河川水位 / 交通狀況 / 疏散收容）。

    一行式子節優先用 summary（報次總表摘要欄）；河川/交通/疏散在缺摘要時退回
    routed 事件，再退回官話/「無」。
    """
    summary = summary or {}
    evac = PLACEHOLDERS["evacuation"].format(time=evac_time or "（統計時間）")
    shelter = PLACEHOLDERS["shelter"].format(time=evac_time or "（統計時間）")

    # 上班、上課：有「停班停課」事件則逐筆列事件本身；不再硬 prepend「正常上班」官話，
    # 否則會出現「本縣今日正常上班、正常上課」與停班停課事件並陳的矛盾。無事件才退回摘要/官話。
    work_events = routed.get("work_school") or []
    if work_events:
        work_block = "\n".join(f"　　{_event_line(d)}" for d in work_events)
    else:
        work_block = work_school or PLACEHOLDERS["work_school"]

    # 河川水位：摘要 > routed 事件 > 「無」
    river_events = routed.get("river") or []
    if (summary.get("river") or "").strip():
        river_block = "### 河川水位\n" + summary["river"].strip()
    elif river_events:
        river_block = "### 河川水位\n" + "\n".join(f"　　{_event_line(d)}" for d in river_events)
    else:
        river_block = "### 河川水位：未提供，待確認"

    # 交通：DB 回溯帶 traffic_summary（道路處數＋大眾運輸分項一行摘要，明細在陸.三）優先；
    # 否則退回 routed 事件逐筆（live/golden 流程，零回歸）；皆無 → 「海運：無…」。
    traffic_events = routed.get("traffic") or []
    traffic_header = "### 交通狀況（道路、鐵路、船舶、航空等大眾運輸）"
    from backend.services.traffic_source import transport_sections
    transit_parts = []
    for event in traffic_events:
        if event.get("category") != "交通運輸(鐵路、公車、船班、航空)":
            continue
        sections = transport_sections(event.get("content"))
        # 未辨識格式仍保留原通報，不因分段失敗漏掉整份資料。
        if not sections and (event.get("content") or "").strip():
            sections = [("大眾運輸", event["content"].strip())]
        for mode, excerpt in sections:
            line = f"{event.get('department') or '通報單位未提供'}｜{mode}：" + (
                " ".join(excerpt.split()) if excerpt else "未提供運行情況，待確認")
            transit_parts.append((line, event.get("_evidence_source")))
    traffic_road_text = ""
    if transit_parts:
        traffic_road_text = "\n".join(line for line in (traffic_summary or "").splitlines()
                                      if line.strip().startswith("道路："))
        if not traffic_road_text:
            traffic_road_text = "\n".join(_event_line(event) for event in traffic_events
                                          if event.get("category") == "交通運輸(道路)")
        traffic_block = "\n".join([traffic_header, traffic_road_text,
                                    *(line for line, _ in transit_parts)])
    elif (traffic_summary or "").strip():
        traffic_block = traffic_header + "\n" + (traffic_summary or "")
    elif traffic_events:
        traffic_block = traffic_header + "\n" + "\n".join(f"　　{_event_line(d)}" for d in traffic_events)
    else:
        traffic_block = traffic_header + "\n　　未提供交通狀況資料，待確認。"

    # 疏散收容：摘要 > routed 事件 > 官話
    if (summary.get("shelter") or "").strip():
        evac_shelter = summary["shelter"].strip()
    else:
        evac_events = routed.get("evacuation") or []
        shelter_events = routed.get("shelter") or []
        evac_text = "；".join(_event_line(d) for d in evac_events) if evac_events else evac
        shelter_text = "；".join(_event_line(d) for d in shelter_events) if shelter_events else shelter
        evac_shelter = f"{evac_text}{shelter_text}"

    if layout_state is not None:
        from backend.services.layout_readability import summary_overrides
        overrides = summary_overrides(layout_state, routed)
        summary = {**summary, **{key: overrides[key] for key in ('power', 'shelter', 'warning_zone')}}
        evac_shelter = overrides['shelter']
        traffic_block = traffic_header + '\n' + overrides['traffic']
        transit_parts = []  # Full source notices are rendered once in chapter six.

    # 階段 5：壹章全是「一行式摘要」自由文字，數字直接嵌在句子裡而非表格欄位。
    # 這些文字本身來自看板（summary_* / routed 事件），因此逐句登記；
    # 官話 placeholder（「截至今日15時00分止…」）只含時刻，由行政白名單放行，不在此登記。
    if trace is not None:
        chapter = "壹、災情簡要"
        for field, text in (
            ("work_school", work_block),
            ("summary_power", summary.get("power")),
            ("summary_casualty", summary.get("casualty")),
            ("warning_zone", summary.get("warning_zone")),
            ("summary_river", river_block),
            ("traffic_summary", traffic_block),
            ("summary_shelter", evac_shelter),
        ):
            if layout_state is not None and field in overrides['_fragments']:
                for fragment, source in overrides['_fragments'][field]:
                    trace.record_text(fragment, chapter=chapter, field=field, source=source)
                continue
            if field == "traffic_summary" and transit_parts:
                trace.record_text(traffic_road_text, chapter=chapter, field=field,
                                  source={"origin": "state", "state_key": field})
                for line, source in transit_parts:
                    trace.record_text(line, chapter=chapter, field="transit_notice", source=source)
                continue
            if field == "summary_power" and text and "(三)電信：" in text:
                power_water, telecom = text.split("(三)電信：", 1)
                trace.record_text(power_water, chapter=chapter, field=field,
                                  source={"origin": "state", "state_key": field})
                # 電信原文必須對到同單位的完整通報，不能借用電力／用水的衍生來源。
                matches = [event for event in routed.get("telecom", [])
                           if " ".join(_event_line(event).split()) == telecom.strip()]
                source = matches[0].get("_evidence_source") if len(matches) == 1 else None
                trace.record_text(telecom, chapter=chapter, field="summary_telecom",
                                  source=source)
                continue
            if field == "work_school" and work_events:
                for event in work_events:
                    trace.record_text(_event_line(event), chapter=chapter, field=field,
                                      source=event.get("_evidence_source"))
                continue
            trace.record_text(text, chapter=chapter, field=field,
                              source={"origin": "state", "state_key": field})

    return "\n".join([
        ("## 壹、災情簡要（依各來源通報時點摘述）" if layout_state is not None
         else "## 壹、災情簡要（資料來源：災情看板）"),
        "",
        "### 上班、上課情形",
        work_block,
        _item("電力、民生用水、電信災情", summary.get("power")),
        _item("人員傷亡情形", summary.get("casualty")),
        _item("警戒區域劃設", summary.get("warning_zone")),
        river_block,
        traffic_block,
        "### 疏散收容人數",
        evac_shelter,
        "",
    ])


def _section_2(cases: list, routed: dict, case_remark: Optional[str] = None,
               case_summary: Optional[str] = None,
               trace: Optional[ValueTrace] = None, emic_selection=None) -> str:
    """貳、重點處置作為 — 案件管制（未路由事件）+ 案件備註長文 + 重要即時訊息（路由事件）。

    case_remark：案件管制下方的自由長文（如貨輪處置紀實）；空則不渲染（向後相容）。
    case_summary：給值時，案件管制改印**單行彙總描述**（如「未結案件詳如附件」）、不列逐案表格；
        鏡像後期人工版「只報總數＋詳如附件」實務（EMIC 案號/結案狀態不在 DB，逐列無法對齊）。
        空（live 流程預設）則維持逐案表格，行為與舊版相同。
    """
    lines = [
        "## 貳、重點處置作為（資料來源：本縣災害主管機關）",
        "",
        "### 一、案件管制（資料來源：各單位原始通報；詳見來源證據）",
        "",
    ]
    if emic_selection is not None:
        from backend.services.emic_cases import markdown as case_markdown
        lines = lines[:2] + [case_markdown(emic_selection)]
    elif case_summary and case_summary.strip():
        if trace is not None:
            trace.record_text(case_summary, chapter="貳、重點處置作為",
                              field="case_control_summary",
                              source={"origin": "state", "state_key": "case_control_summary"})
        lines.append(f"　　{case_summary.strip()}")
    else:
        lines += ["| 案件編號 | 災情類別 | 內容 | 處理情形 |", "|---|---|---|---|"]
        if cases:
            for i, d in enumerate(cases, start=1):
                category = (d.get("category") or "").strip() or "—"
                dept = (d.get("department") or "").strip()
                body = clean_evidence_codes((d.get("content") or "").strip())
                if dept and not body.startswith(dept):
                    body = f"{dept}：{body}"
                body = body.replace("|", "｜").replace("\n", " ")
                # 案件編號 i 是渲染時產生的列序號（行政數值，由白名單放行）；
                # 案件內容的數字則來自看板事件本文，逐案登記。
                if trace is not None:
                    trace.record_text(body, chapter="貳、重點處置作為", field="disaster_content",
                                      table_id="cases",
                                      source=d.get("_evidence_source"),
                                      row_index=i - 1, column_index=2,
                                      table_headers=("案件編號", "災情類別", "內容", "處理情形"),
                                      table_call_id="cases", row_key=str(i))
                lines.append(f"| {i} | {category} | {body} | 詳見通報內容，狀態待確認 |")
        else:
            lines.append("|  |  |  |  |")

    # 案件管制表下方備註長文（貨輪處置紀實等）逐行縮排輸出
    if case_remark and case_remark.strip():
        if trace is not None:
            trace.record_text(case_remark, chapter="貳、重點處置作為", field="case_remark",
                              source={"origin": "state", "state_key": "case_remark"})
        lines.append("")
        for ln in case_remark.split("\n"):
            ln = ln.strip()
            if ln:
                lines.append(f"　　{clean_evidence_codes(ln)}")

    # 二、重要即時訊息：有「重要即時訊息」事件則逐筆列，否則「無」
    msg_events = routed.get("important_msg") or []
    lines.append("")
    if msg_events:
        lines.append("### 二、重要即時訊息")
        msg_lines = [_event_line(d) for d in msg_events]
        if trace is not None:
            for text, event in zip(msg_lines, msg_events):
                trace.record_text(text, chapter="貳、重點處置作為", field="important_msg",
                                  source=event.get("_evidence_source"))
        lines += [f"　　{text}" for text in msg_lines]
    else:
        lines += ["### 二、重要即時訊息", "", "未提供重要即時訊息資料，待確認。"]
    lines.append("")
    return "\n".join(lines)


def _weather_freshness_notice(rows: list) -> Optional[str]:
    """氣象備援命中時的正文警語（DEVLOG-059 / 差距表 C18）。

    只有 `data_freshness` 是 fallback／stale 的列才會出現；即時資料一個字都不加。
    寧可話說死也不要讓備援值長得跟即時值一模一樣——這是「過期備援不得冒充即時」
    在正文層的落實，前端 badge 只擋得住看畫面的人，看 docx 的人擋不住。
    """
    times = {
        "stale": [],
        "fallback": [],
    }
    for row in rows or []:
        freshness = (row or {}).get("data_freshness")
        if freshness in times:
            times[freshness].append(row.get("obs_time"))
    for freshness, label in (("stale", "過期備援"), ("fallback", "備援")):
        stamps = [t for t in times[freshness] if t]
        if not stamps:
            continue
        return (
            f"＊本節數值取自中央氣象署歷史觀測備援（資料時間 {max(stamps)}，{label}），"
            "非本報時點即時觀測值。"
        )
    return None


def _layout_weather_notice(item: str, selections: Optional[dict]) -> Optional[str]:
    selection = (selections or {}).get(item)
    if not selection:
        return None
    if selection.get("status") in {"live_observations", "saved_observations"}:
        time_label = datetime.fromisoformat(selection["observation_time"]).astimezone(TZ_TAIPEI).strftime("%Y/%m/%d %H:%M")
        access = "本次重新擷取的觀測" if selection['status'] == 'live_observations' else "保存觀測備援"
        warnings = ' '.join(selection.get('warnings', []))
        return (f"＊本節採用中央氣象署{access}（資料時間 {time_label}，臺北時間），"
                f"依同時刻有效觀測列前五名。{warnings}")
    if selection.get("status") == "unavailable":
        return "＊本次未取得可用氣象觀測或期限內備援，數值待確認。"
    if selection.get("status") == "board_insufficient":
        return (f"＊本報可用看板資料僅 {selection['board_count']} 筆，尚不足前五名；"
                "未取得可採用的同時刻完整觀測。")
    return None


def _section_3(
    rainfall: list,
    wind: list,
    river_levels: Optional[list] = None,
    flooding: Optional[list] = None,
    water_facility: Optional[list] = None,
    trace: Optional[ValueTrace] = None,
    water_events: Optional[list] = None,
    taipower_outages: Optional[dict] = None,
    weather_selection: Optional[dict] = None,
    wra_river_levels: Optional[dict] = None,
    river_selection: Optional[dict] = None,
    water_facility_notices: Optional[list] = None,
    layout_state: Optional[Mapping[str, Any]] = None,
) -> str:
    """參、災害基本資料 — 雨量（自動分級）+ 風速（蒲福風級文字）
    + 河川水位表 + 地區淹水 + 水利設施損害（鏡像人工版第21報；無資料→「無」）。
    """
    lines = ["## 參、災害基本資料", ""]

    # 一、雨量
    lines += [
        "### 一、雨量" + RAIN_NOTE.strip(),
        "",
        "| 地區 | 降雨標準定義（豪雨、大豪雨、超大豪雨） | 雨量(毫米) |",
        "|---|---|---|",
    ]
    if rainfall:
        _rain_headers = ("地區", "降雨標準定義（豪雨、大豪雨、超大豪雨）", "雨量(毫米)")
        for _row_index, c in enumerate(top_rainfall_rows(rainfall)):
            cls = rainfall_class(
                c.get("rainfall_1hr"), c.get("rainfall_3hr"), c.get("rainfall_24hr")
            ) or "—"
            amt = rainfall_amount(c)
            amount_field = _rainfall_amount_field(c)
            # 雨量是 evidence 的原值，且 `_split_evidence` 已把九欄來源留在 `_evidence_source`
            # ——這是全報告唯一能直接掛上真實 SourceDescriptor 的數字。
            if trace is not None:
                record = trace.record(
                    amt, chapter="參、災害基本資料", table_id="rainfall",
                    column="雨量(毫米)", row_label=_station_label(c),
                    field=amount_field or "rainfall",
                    source=_source_for_field(c.get("_evidence_source"), amount_field),
                    row_index=_row_index, column_index=2,
                    table_headers=_rain_headers, table_call_id="rainfall",
                    row_key=_station_label(c),
                    derivation=None if amount_field else "CWA 雨量欄位缺漏，依格式填 0 骨架",
                )
            lines.append(f"| {_station_label(c)} | {cls} | {amt} |")
        if len(rainfall) > WEATHER_TOP_N:
            lines.append("")
            lines.append(_top_n_note(len(rainfall)))
    else:
        lines.append("| 統計中 | — | — |")
    notice = _weather_freshness_notice(rainfall)
    if notice:
        lines += ["", notice]
    if notice := _layout_weather_notice("rainfall", weather_selection):
        lines += ["", notice]
    lines.append("")

    # 二、風速
    lines += [
        "### 二、風速" + WIND_NOTE.strip(),
        "",
        "| 地區 | 平均風力或陣風（級） |",
        "|---|---|",
    ]
    if wind:
        _wind_headers = ("地區", "平均風力或陣風（級）")
        for _row_index, c in enumerate(top_wind_rows(wind)):
            text = wind_text(c.get("wind_speed"), c.get("gust_speed"))
            # 風速寫進報告的是**蒲福風級**，不是原始 m/s（15.5 m/s → 7 級）。
            # 硬說「7」來自 wind_speed 欄位是造假，因此標 derived 並寫明換算依據。
            if trace is not None:
                added = trace.record_text(
                    text, chapter="參、災害基本資料", table_id="wind", field="beaufort_level",
                    source=None,
                    row_index=_row_index, column_index=1,
                    table_headers=_wind_headers, table_call_id="wind",
                    row_key=_station_label(c))
                input_fields = [
                    ("wind_speed", c.get("wind_speed")),
                    ("gust_speed", c.get("gust_speed")),
                ]
                input_fields = [(field, value) for field, value in input_fields
                                if beaufort_level(value) is not None]
                for record, (input_field, input_value) in zip(added, input_fields):
                    input_source = _source_for_field(c.get("_evidence_source"), input_field)
                    record["derived"] = True
                    record["row_label"] = _station_label(c)
                    record["source"] = input_source
                    record["source_inputs"] = [input_source] if input_source else []
                    record["derivation"] = f"beaufort_level({input_field}={input_value})"
            lines.append(f"| {_station_label(c)} | {text} |")
        if len(wind) > WEATHER_TOP_N:
            lines.append("")
            lines.append(_top_n_note(len(wind)))
    else:
        lines.append("| 統計中 | 統計中 |")
    notice = _weather_freshness_notice(wind)
    if notice:
        lines += ["", notice]
    if notice := _layout_weather_notice("wind", weather_selection):
        lines += ["", notice]
    lines.append("")

    # 三、河川水位（詳細表；壹章為一行摘要，本處為逐站表）
    if river_selection is not None:
        from backend.services.layout_river import markdown as river_selection_markdown
        lines += river_selection_markdown(river_selection, river_levels or [])
    elif wra_river_levels is not None:
        from backend.services.wra_river_levels import river_markdown
        lines += river_markdown(wra_river_levels)
    elif river_levels:
        lines += ["### 三、河川水位（資料來源：水利署第八河川分署、建設處）", ""]
        lines += _pipe_table(
            ["河川名稱", "水位站名稱", "警戒值", "最高水位"],
            [[r.get("河川名稱"), r.get("水位站名稱"), r.get("警戒值"), r.get("最高水位")]
             for r in river_levels],
            trace=trace, chapter='參、災害基本資料', table_id='river_levels',
        )
    else:
        lines += ["### 三、河川水位（資料來源：水利署第八河川分署、建設處）", ""]
        lines.append("未提供河川水位資料，待確認。")
    lines.append("")

    # 四、地區淹水情形
    # 兩種來源：①DB 看板回溯（board_export）給 floodview 概況欄位（區域/淹水/已退/退水中）；
    # ②golden xlsx 回溯給人工版逐點明細（鄉鎮市/淹水地點/…）。以欄位鍵「區域」辨識來源。
    lines += ["### 四、地區淹水情形（資料來源：建設處）", ""]
    if flooding and "區域" in flooding[0]:
        lines += _pipe_table(
            ["區域", "淹水", "已退", "退水中", "備註"],
            [[r.get("區域"), r.get("淹水"), r.get("已退"), r.get("退水中"), r.get("備註")]
             for r in flooding],
            trace=trace, chapter='參、災害基本資料', table_id='flooding',
        )
    elif flooding:
        lines += _pipe_table(
            ["鄉鎮市", "淹水地點", "開始淹水時間", "最深(cm)", "消退時間", "備註"],
            [[r.get("鄉鎮市"), r.get("淹水地點"), r.get("開始淹水時間"),
              r.get("最深cm"), r.get("消退時間"), r.get("備註")] for r in flooding],
            trace=trace, chapter='參、災害基本資料', table_id='flooding',
        )
    else:
        if layout_state is not None:
            from backend.services.layout_readability import flooding_references
            refs = flooding_references(layout_state)
            lines.append('尚未取得完整地區淹水統計，待確認。')
            if refs:
                lines.append('已取得含淹水相關敘述的通報，詳' + '、'.join(refs) +
                             '；發生與退水狀態依原通報時點判讀，不推算淹水處數或水深。')
        else:
            lines.append("未提供地區淹水資料，待確認。")
    lines.append("")

    # 五、水利設施損害搶修情形；版型草稿的停電資訊接在本節之後。
    # 同上雙來源：①DB water 給供水戶數（影響戶數/已修復/待修復）；②golden 逐設施損害。
    # 以欄位鍵「影響戶數」辨識 DB 來源（兩者皆有「單位別」，故不以其判別）。
    lines += ["### 五、水利設施損害搶修情形（資料來源：水利署第八河川分署、建設處）", ""]
    if water_facility and "影響戶數" in water_facility[0]:
        lines += _pipe_table(
            ["單位別", "影響戶數", "已修復", "待修復", "說明"],
            [[r.get("單位別"), r.get("影響戶數"), r.get("已修復"), r.get("待修復"), r.get("說明")]
             for r in water_facility],
            trace=trace, chapter='參、災害基本資料', table_id='water_facility',
        )
        for row in water_facility:
            unit = str(row.get('單位別') or '').strip()
            value = str(row.get('影響戶數') or '').replace(',', '').strip()
            if not unit or not value.isdigit():
                continue
            matching = [event for event in (water_events or [])
                        if str(event.get('department') or '').strip() == unit]
            # Only compare an explicitly stated cumulative outage count from the same unit.
            # This is a discrepancy notice, not a replacement for either source value.
            counts = [number for event in matching
                      for number in cumulative_households(event.get('content') or '')]
            if counts and any(number != int(value) for number in counts):
                arithmetic = any(consistent_daily_total(event.get('content') or '') for event in matching)
                context = '文字已列每日停水戶數加總與所列累計一致，並非加總錯誤；仍須確認是否包含重複用戶及統計範圍。' if arithmetic else '每日與累計數字不能直接視為錯誤。'
                lines += ['', f'供水統計期間待確認：{context}本表未明示採當日或累計，請核對統計期間；來源更新時間不等於統計期間。本表保留來源原值，文字通報詳見「災情統計／維生管線災情」。']
                break
    elif water_facility:
        lines += _pipe_table(
            ["單位別", "設施名稱", "設施地點", "損壞情形", "發生時間", "修復時間", "備註"],
            [[r.get(k) for k in ("單位別", "設施名稱", "設施地點", "損壞情形",
                                 "發生時間", "修復時間", "備註")] for r in water_facility],
            trace=trace, chapter='參、災害基本資料', table_id='water_facility',
        )
    elif water_facility_notices:
        for index, notice in enumerate(water_facility_notices, start=1):
            source = notice.get('source') or {}
            access = '災情看板匯出備份' if source.get('source_mode') == 'fallback' else '災情看板資料庫'
            department = notice.get('department') or '未提供單位'
            category = notice.get('category') or '未提供分類'
            reported_at = str(notice.get('reported_at') or '未提供')[:19].replace('T', ' ').replace('-', '/')
            content = str(notice.get('content') or '')
            lines += ['', f'({_int_to_cn(index)})來源：{access}／{department}；原分類：{category}；'
                      f'登錄時間：{reported_at}（臺北時間）。以下保留通報全文，逐設施損害明細尚未提供：', '', content]
            if trace is not None:
                trace.record_text(content, chapter='參、災害基本資料', field='water_facility_notice',
                                  source=source, row_index=index - 1)
                trace.record_text(reported_at, chapter='參、災害基本資料', field='water_facility_notice_time',
                                  source={**source, 'source_field': 'eventdetail.addtime'}, row_index=index - 1)
    else:
        lines.append("未提供水利設施損害資料，待確認。")
    lines.append("")
    if taipower_outages is not None:
        from backend.services.taipower_outages import outage_markdown
        lines += outage_markdown(taipower_outages)
    return "\n".join(lines)


# 登山聯繫：報告列名 → golden「登山聯繫」分頁的（件次欄, 人數欄）
_CLIMBING_PAIRS = [
    ("經勸導未上山", "未上山件次", "未上山人數"),
    ("勸導前已入山", "已入山件次", "已入山人數"),
    ("經聯繫已下山", "已下山件次", "已下山人數"),
    ("經聯繫正下山中", "正下山件次", "正下山人數"),
    ("經聯繫就地避難", "就地避難件次", "就地避難人數"),
    ("尚未聯繫上", "尚未聯繫件次", "尚未聯繫人數"),
]


def _section_4(
    emergency_setup: Optional[list] = None,
    debris_flow: Optional[list] = None,
    climbing_liaison=None,
    fisher_relocation: Optional[str] = None,
    warning_zone: Optional[str] = None,
    work_school: Optional[str] = None,
    trace: Optional[ValueTrace] = None,
    work_events: Optional[list] = None,
    debris_events: Optional[list] = None,
) -> str:
    """肆、應變作為（鏡像人工版第21報 6 子節）：成立應變中心 / 警戒區域劃設 /
    土石流警戒 / 登山聯繫 / 漁工安置 / 各地停止上班上課。無資料→骨架/0/「無」。
    """
    lines = ["## 肆、應變作為", ""]

    # 一、成立災害應變中心
    lines += ["### 一、各鄉鎮市成立災害應變中心情形（資料來源：災害主管機關）", ""]
    if emergency_setup:
        rows = [[r.get("類別"), r.get("成立數"), r.get("鄉鎮市名稱")] for r in emergency_setup]
    else:
        rows = [[label, "未提供", "待確認"] for label in ("一級開設", "二級開設", "三級常設", "未開設")]
    lines += _pipe_table(["類別", "成立數", "鄉鎮市名稱"], rows,
                         trace=trace, chapter="肆、應變作為", table_id="emergency_setup",
                         derived=True,
                         derivation=("由 citycenter 各層級鄉鎮清單計數；未開設為 16 鄉鎮扣除已開設"
                         if emergency_setup
                         else "查無應變中心成立資料，標示未提供"))
    lines.append("")

    # 二、警戒區域劃設
    wz = (warning_zone or "").strip()
    if trace is not None:
        trace.record_text(wz, chapter="肆、應變作為", field="warning_zone",
                          source={"origin": "state", "state_key": "warning_zone"})
    lines += ["### 二、警戒區域劃設（資料來源：公告管制）", "", wz or "未提供警戒區域劃設資料，待確認。", ""]

    # 三、土石流警戒區發佈情形
    lines += ["### 三、土石流警戒區發佈情形（資料來源：農業處）", ""]
    if debris_flow:
        lines += _pipe_table(
            ["警戒色", "鄉鎮市", "村里", "數量"],
            [[r.get("警戒色"), r.get("鄉鎮市"), r.get("村里"), r.get("數量")] for r in debris_flow],
            trace=trace, chapter='肆、應變作為', table_id='debris_flow',
        )
    if debris_events:
        # 表格空白不能推論無警戒；保留同次快照的原始通報及數值來源。
        for event in debris_events:
            text = _event_line(event)
            lines.append(text)
            if trace is not None:
                trace.record_text(text, chapter="肆、應變作為", field="debris_notice",
                                  source=event.get("_evidence_source"))
    elif not debris_flow:
        lines.append("未提供土石流警戒資料，待確認。")
    lines.append("")

    # 四、登山聯繫
    lines += ["### 四、登山聯繫與入山民眾處置（資料來源：警察局）", ""]
    cl = climbing_liaison[0] if isinstance(climbing_liaison, list) and climbing_liaison else climbing_liaison
    if cl:
        rows = [[label, cl.get(kc) if cl.get(kc) not in (None, "") else "未提供",
                 cl.get(kp) if cl.get(kp) not in (None, "") else "未提供"]
                for label, kc, kp in _CLIMBING_PAIRS]
    else:
        rows = [[label, "未提供", "未提供"] for label, _kc, _kp in _CLIMBING_PAIRS]
    lines += _pipe_table(["項目", "件次", "人數"], rows,
                         trace=trace, chapter="肆、應變作為", table_id="climbing_liaison")
    lines.append("")

    # 五、漁工安置
    fr = (fisher_relocation or "").strip()
    if trace is not None:
        trace.record_text(fr, chapter="肆、應變作為", field="fisher_relocation",
                          source={"origin": "state", "state_key": "fisher_relocation"})
    lines += ["### 五、漁工安置（資料來源：海巡署東部分署）", "", fr or "未提供漁工安置資料，待確認。", ""]

    # 六、各地停止上班上課情形
    work_block = work_school or PLACEHOLDERS["work_school"]
    if trace is not None:
        if work_events:
            for event in work_events:
                trace.record_text(_event_line(event), chapter="肆、應變作為", field="work_school",
                                  source=event.get("_evidence_source"))
        else:
            trace.record_text(work_block, chapter="肆、應變作為", field="work_school",
                              source={"origin": "state", "state_key": "work_school"})
    lines += ["### 六、各地停止上班上課情形（資料來源：人事處）", "", work_block, ""]
    return "\n".join(lines)


def _section_5(
    evac_time: str,
    routed: dict,
    evacuation_rows: Optional[list] = None,
    shelter_rows: Optional[list] = None,
    trace: Optional[ValueTrace] = None,
    layout_preview: bool = False,
) -> str:
    """伍、撤離及收容情形 — 有結構化列則渲染表格（鏡像人工版第21報），
    否則退回 routed 事件文字、再退回標準官話。
    """
    lines = ["## 伍、撤離及收容情形", "", "### 一、撤離人數（資料來源：民政處）", ""]
    if evacuation_rows:
        lines += _pipe_table(
            ["鄉鎮市", "村里", "地點", "預計撤離", "實際撤離", "累計撤離", "撤離時間", "收容處所", "備註"],
            [[r.get(k) for k in ("鄉鎮市", "村里", "地點", "預計撤離", "實際撤離",
                                 "累計撤離", "撤離時間", "收容處所", "備註")] for r in evacuation_rows],
            trace=trace, chapter='伍、撤離及收容情形', table_id='evacuation_rows',
        )
    else:
        evac = PLACEHOLDERS["evacuation"].format(time=evac_time or "（統計時間）")
        evac_events = routed.get("evacuation") or []
        evac_text = "；".join(_event_line(d) for d in evac_events) if evac_events else evac
        if layout_preview and evac_events:
            lines += _layout_notices(evac_events, '撤離通報原文', chapter='伍、撤離及收容情形', trace=trace)
        elif trace is not None and evac_events:
            trace.record_text(evac_text, chapter="伍、撤離及收容情形", field="evacuation",
                              source={"origin": "state", "state_key": "raw_evidence"})
        if not (layout_preview and evac_events):
            lines.append(evac_text)
    lines += ["", "### 二、收容情形（資料來源：社會處）", ""]
    if shelter_rows:
        lines += _pipe_table(
            ["鄉鎮市", "收容場所", "收容男", "收容女", "收容合計", "聯絡人", "聯絡電話"],
            [[r.get(k) for k in ("鄉鎮市", "收容場所", "收容男", "收容女",
                                 "收容合計", "聯絡人", "聯絡電話")] for r in shelter_rows],
            trace=trace, chapter='伍、撤離及收容情形', table_id='shelter_rows',
        )
    else:
        shelter = PLACEHOLDERS["shelter"].format(time=evac_time or "（統計時間）")
        shelter_events = routed.get("shelter") or []
        shelter_text = ("；".join(_event_line(d) for d in shelter_events)
                        if shelter_events else shelter)
        if layout_preview and shelter_events:
            lines.append('未取得實際收容人數的結構化明細；以下通報所列容量及整備數量不代表實際收容人數。')
            lines += _layout_notices(shelter_events, '收容通報原文', chapter='伍、撤離及收容情形', trace=trace)
        elif trace is not None and shelter_events:
            trace.record_text(shelter_text, chapter="伍、撤離及收容情形", field="shelter",
                              source={"origin": "state", "state_key": "raw_evidence"})
        if not (layout_preview and shelter_events):
            lines.append(shelter_text)
    lines.append("")
    return "\n".join(lines)


def _lifeline_note(routed: dict, key: str, default: str) -> str:
    """維生管線備註：有對應路由事件則填事件文字（不杜撰數字），否則預設官話。"""
    events = routed.get(key) or []
    if not events:
        return default
    note = "；".join(_event_line(d) for d in events)
    return note.replace("|", "｜") or default


# 維生管線骨架：保證電力/自來水/電信三列恆存（鏡像人工版固定格式）。
# (canonical 標籤, golden「單位別」比對關鍵字, 無資料官話)
_LIFELINE_SKELETON = [
    ("電力", ("電力",), PLACEHOLDERS["power"]),
    ("自來水", ("自來水", "供水"), PLACEHOLDERS["water"]),
    ("電信（市話）", ("市話",), PLACEHOLDERS["telecom"]),
]


def _num_or_zero(v) -> str:
    """數值→字串（去浮點 .0 尾）；None/空→'0'。"""
    if v in (None, ""):
        return "0"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _num_or_missing(value) -> str:
    return "未提供" if value in (None, "") else _num_or_zero(value)


def _lifeline_remark(raw, default: str) -> str:
    """維生管線備註：golden 有實質文字才用，'0'/空/0 一律退回官話（守不杜撰、不顯 0）。"""
    note = "" if raw is None else str(raw).strip()
    if note in ("", "0"):
        return default
    return note.replace("|", "｜")


def _lifeline_data_rows(lifeline_rows: list) -> list:
    """把 golden 維生列併入電力/自來水/電信骨架；未匹配的額外列（如電信基地台）接後面。

    回傳「[項目, 影響數目, 搶修完成, 尚待修復, 備註]」列清單。
    """
    rows = list(lifeline_rows or [])
    used: set = set()
    out: list = []
    for label, keys, default in _LIFELINE_SKELETON:
        match_idx = None
        for i, r in enumerate(rows):
            if i in used:
                continue
            unit = str(r.get("單位別") or "")
            if any(k in unit for k in keys):
                match_idx = i
                break
        if match_idx is None:
            out.append([label, "未提供", "未提供", "未提供", "未提供"])
        else:
            r = rows[match_idx]
            used.add(match_idx)
            out.append([label, _num_or_missing(r.get("影響數目")),
                        _num_or_missing(r.get("搶修完成")), _num_or_missing(r.get("尚待修復")),
                        _lifeline_remark(r.get("備註"), default)])
    # 額外列（不在三骨架內，如電信基地台）：保留單位別原文，備註比照官話
    for i, r in enumerate(rows):
        if i in used:
            continue
        unit = (str(r.get("單位別") or "").strip()) or "其他"
        default = PLACEHOLDERS["telecom"] if "電" in unit else ""
        out.append([unit, _num_or_missing(r.get("影響數目")),
                    _num_or_missing(r.get("搶修完成")), _num_or_missing(r.get("尚待修復")),
                    _lifeline_remark(r.get("備註"), default)])
    return out



def _power_dual_remark(electricity: dict, power_ft: str, power_unit: str,
                       default_note: str) -> str:
    """陸.二 電力備註雙軌：台電自由文字「仍停電N戶」≠ 結構表尚待修復 → 並陳（待人工確認），
    與壹.二／壹開頭同口徑；一致或無自由文字 → 用結構表備註。"""
    base = _lifeline_remark(electricity.get("備註"), default_note)
    f = _num_or_zero(electricity.get("尚待修復"))
    m = re.search(r"仍停電\s*([\d,]+)\s*戶", power_ft or "")
    if not m or str(int(m.group(1).replace(",", ""))) == f:
        return base
    seg = next((s.strip() for s in re.split(r"[。\n；]", power_ft) if "仍停電" in s),
               (power_ft or "").strip())
    src = f"自由文字（{power_unit}）" if power_unit else "自由文字"
    return f"結構表仍停電 {f} 戶；{src}{seg}（資料來源落差，待人工確認）"


def _section_6(
    routed: dict,
    casualty_rows: Optional[list] = None,
    lifeline_rows: Optional[list] = None,
    traffic_incidents: Optional[list] = None,
    electricity: Optional[dict] = None,
    power_ft: Optional[str] = None,
    power_unit: Optional[str] = None,
    trace: Optional[ValueTrace] = None,
    layout_preview: bool = False,
) -> str:
    """陸、災情統計 — 人命傷亡 + 維生管線災情 + 交通災情狀況（鏡像人工版第21報）。

    有結構化列則渲染實際數字；維生管線缺少數量時標示未提供，
    並把 routed 事件文字填進備註。
    """
    lines = ["## 陸、災情統計", "", "### 一、人命傷亡（資料來源：衛生局）", ""]
    if casualty_rows:
        lines += _pipe_table(
            ["鄉鎮市別", "死亡（人）", "失蹤（人）", "受傷（人）", "備註"],
            [[r.get("鄉鎮市別"), r.get("死亡"), r.get("失蹤"), r.get("受傷"), r.get("備註")]
             for r in casualty_rows],
            trace=trace, chapter="陸、災情統計", table_id="casualty_rows",
        )
    else:
        casualty_note = "；".join(_event_line(d) for d in (routed.get("casualty") or [])).replace("|", "｜")
        lines += _pipe_table(
            ["鄉鎮市別", "死亡（人）", "失蹤（人）", "受傷（人）", "備註"],
            [["臺東縣", "未提供", "未提供", "未提供", casualty_note or "待確認"], ["合計", "未提供", "未提供", "未提供", "資料未齊，不計算合計"]],
            trace=trace, chapter="陸、災情統計", table_id="casualty_rows",
            derived=True, derivation="查無人命傷亡結構列，標示未提供",
        )
    lines.append("")

    # 二、維生管線災情（恆保證電力/自來水/電信三列骨架；有 golden 列則填入對應列）
    lines += ["### 二、維生管線災情（資料來源：中華電信、台灣電力公司、自來水公司）", ""]
    if lifeline_rows:
        data_rows = _lifeline_data_rows(lifeline_rows)
    else:
        # 電力：DB 看板回溯有 electricity 結構列（每報 carry-forward 最新快照）→ 數值＋備註取結構表；
        # 無結構列才退回 routed 自由文字／官話。自來水/電信維持 routed 自由文字 fallback。
        power_note = _lifeline_note(routed, "power", "未提供")
        if electricity:
            power_row = ["電力", _num_or_missing(electricity.get("影響數目")),
                         _num_or_missing(electricity.get("搶修完成")),
                         _num_or_missing(electricity.get("尚待修復")),
                         _power_dual_remark(electricity, power_ft or "",
                                            power_unit or "", power_note)]
        else:
            power_row = ["電力", "未提供", "未提供", "未提供", power_note]
        data_rows = [
            power_row,
            ["自來水", "未提供", "未提供", "未提供", _lifeline_note(routed, "water", "未提供")],
            ["電信（市話）", "未提供", "未提供", "未提供", "未提供"],
        ]
        # 通訊自由文字可能是基地臺或混合通報，不能冒充市話結構資料。
        # 固定市話骨架保留；原文另列，沿用電信備註的逐筆來源綁定。
        if routed.get("telecom"):
            data_rows.append(["電信", "未提供", "未提供", "未提供",
                              _lifeline_note(routed, "telecom", "未提供")])
    layout_notes = []
    if layout_preview and not lifeline_rows:
        for row in data_rows:
            key = {'電力': 'power', '自來水': 'water', '電信': 'telecom'}.get(row[0])
            if key and routed.get(key) and not (key == 'power' and electricity):
                row[4] = '已取得文字通報，原文及來源時間詳下列。'
                layout_notes.append((row[0], routed[key]))
    before_lifeline = len(trace.records) if trace is not None else 0
    lines += _pipe_table(
        ["項目", "影響數目", "搶修完成（戶、處）", "尚待修復（戶、處）", "備註"],
        data_rows,
        trace=trace, chapter="陸、災情統計", table_id="lifeline_rows",
    )
    if trace is not None and not lifeline_rows:
        # 同一格可含多筆通報，依生成的文字順序保留各通報的來源。
        note_sources = {}
        for label, key in (("自來水", "water"), ("電信", "telecom"), ("電力", "power")):
            if label == "電力" and electricity:
                continue  # 結構備註由 registry 的 electricity.remark 對應。
            note_sources[label] = [event.get("_evidence_source")
                                  for event in routed.get(key) or []
                                  for _ in _TRACE_NUMBER_RE.finditer(_event_line(event))]
        for record in trace.records[before_lifeline:]:
            sources = note_sources.get(record.get("row_label"), [])
            index = record.get("token_index_in_cell") or 0
            if record.get("column") == "備註" and index < len(sources):
                record["source"] = sources[index]
    lines.append("")

    if layout_preview:
        lines.append('數量未提供不代表無災情；文字通報保留原文，各段故障及恢復狀態依原通報時點判讀。')
        for label, events in layout_notes:
            lines += _layout_notices(events, label + '通報原文', chapter='陸、災情統計', trace=trace)

    # 三、交通災情狀況
    lines += ["### 三、交通災情狀況（資料來源：公路局、建設處、原住民族行政處、交觀處）", ""]
    if layout_preview:
        road_events = [event for event in routed.get('traffic', [])
                       if event.get('category') == '交通運輸(道路)']
        # Older snapshots may only contain the already selected table rows.
        if not road_events:
            road_events = [{'department': row.get('來源單位'), 'content': row.get('內容')}
                           for row in traffic_incidents or []]
        transit_events = [event for event in routed.get('traffic', [])
                          if event.get('category') != '交通運輸(道路)']
        lines += _layout_notices(road_events, '道路通報原文', chapter='陸、災情統計', trace=trace)
        lines += _layout_notices(transit_events, '大眾運輸通報原文', chapter='陸、災情統計', trace=trace)
        if not road_events and not transit_events:
            lines.append('未取得交通災情通報，待確認。')
    elif traffic_incidents:
        lines += _pipe_table(
            ["類別", "內容", "來源單位"],
            [[r.get("類別"), r.get("內容"), r.get("來源單位")] for r in traffic_incidents],
            trace=trace, chapter='陸、災情統計', table_id='traffic_incidents',
        )
    else:
        lines.append("無")
    lines.append("")
    return "\n".join(lines)


def _section_7(equipment_dispatch: Optional[list] = None,
               county_total: Optional[dict] = None,
               trace: Optional[ValueTrace] = None) -> str:
    """柒、出動救災人員及裝備情形 — 按鄉鎮市細分巨大矩陣。

    有結構化列則填實際人車數；缺資料標示「未提供」，不得推定為零。
    出動裝備分頁欄名（消防人/消防車…）依 _RESCUE_UNITS 順序對齊報表欄位。
    county_total：看板無鄉鎮列時的 EMIC A3 縣級總量備援（鍵名同鄉鎮列）——
    鄉鎮明細維持「未提供」、僅「合計」列填縣級數字並於表末標註來源。
    """
    unit_cols = []
    sheet_keys = []
    for u in _RESCUE_UNITS:
        unit_cols += [f"{u}(人)", f"{u}(車)"]
        sheet_keys += [f"{u}人", f"{u}車"]
    header = ["鄉鎮市", "受困(人)", "搶救(人)", "送水(次)"] + unit_cols
    data_keys = ["受困人數", "搶救人數", "送水次"] + sheet_keys
    ndata = len(data_keys)

    lines = [
        "## 柒、出動救災人員及裝備情形",
        "（資料來源：國軍、消防局、警察局、海巡署東部分署）",
        "",
    ]
    rows = []
    if equipment_dispatch:
        # 人工版鄉鎮市名常見變體（台↔臺、金鋒→金峰 來源錯字）→ 正規化後才對得上 TAITUNG_TOWNSHIPS，
        # 否則整列查無、誤歸 0（臺東市為縣治、資源最多，影響最大）。
        def _norm_township(name: str) -> str:
            return _s(name).replace("台", "臺").replace("金鋒", "金峰")
        by_town = {_norm_township(r.get("鄉鎮市")): r for r in equipment_dispatch}
        totals: list[float] = [0] * ndata
        complete = [True] * ndata
        for town in TAITUNG_TOWNSHIPS:
            r = by_town.get(town)
            cells = []
            for i, k in enumerate(data_keys):
                v = r.get(k) if r else None
                cells.append(str(v) if v not in (None, "") else "未提供")
                # 缺鄉鎮、缺欄位或非數值內容，都不能冒充完整的縣級合計。
                try:
                    numeric = float(str(v).replace(",", ""))
                    if not math.isfinite(numeric):
                        raise ValueError("non-finite dispatch count")
                    totals[i] += numeric
                except (TypeError, ValueError):
                    complete[i] = False
            rows.append([town] + cells)
        rows.append(["合計"] + [
            _num_or_zero(t) if complete[i] else "資料未齊"
            for i, t in enumerate(totals)
        ])
    else:
        missing = ["未提供"] * ndata
        for town in TAITUNG_TOWNSHIPS:
            rows.append([town] + missing)
        if county_total:
            rows.append(["合計"] + [
                _num_or_zero(county_total[k])
                if county_total.get(k) not in (None, "") else "未提供"
                for k in data_keys
            ])
        else:
            rows.append(["合計"] + missing)
    if trace is not None:
        chapter7 = "柒、出動救災人員及裝備情形"
        before = len(trace.records)
        trace.record_table(
            header, rows, chapter=chapter7, table_id="equipment_dispatch",
            source={"origin": "state", "state_key": "equipment_dispatch"},
            derived=False,
        )
        # 同一次 table call 才能保留合計列真正的 row_index=16；再逐筆改合計列的來源性質。
        for record in trace.records[before:]:
            if record.get("row_label") != "合計":
                if (equipment_dispatch
                        and _norm_township(record.get("row_label")) not in by_town):
                    record["derived"] = False
                    record["derivation"] = "看板無該鄉鎮出動列，依格式填 0 骨架"
                    record["source"] = None
                    continue
                if (equipment_dispatch
                        and record.get("column") in {"海巡(人)", "海巡(車)"}):
                    record["derived"] = True
                    record["derivation"] = (
                        f"由 rescue.other 自由文字解析 {record.get('column')} 數量"
                    )
                continue
            if equipment_dispatch:
                record["derived"] = True
                record["source"] = None
                record["derivation"] = "柒章合計列由 16 鄉鎮市各列加總"
            elif county_total:
                record["table_id"] = "equipment_dispatch_county_total"
                column_index = int(record.get("column_index") or 0)
                data_key = data_keys[column_index - 1] if 1 <= column_index <= len(data_keys) else None
                has_value = bool(
                    data_key and isinstance(county_total, dict)
                    and data_key in county_total and county_total.get(data_key) not in (None, "")
                )
                record["derived"] = False
                record["derivation"] = (
                    None if has_value else "EMIC 合計欄位缺漏，依格式填 0 骨架"
                )
                record["source"] = (
                    county_total.get("_source") if has_value else None
                )
            else:
                record["derivation"] = "查無任何出動人車資料，合計列填 0 骨架"
    lines += _pipe_table(header, rows)
    if any(cell in {"未提供", "資料未齊"} for row in rows for cell in row[1:]):
        lines.append("")
        lines.append("（未提供表示來源未提供該欄資料，不代表無出動；資料未齊時不計算合計，請洽來源單位補報。）")
    if not equipment_dispatch and county_total:
        lines.append("")
        lines.append("（合計來源：EMIC A3 出動人車裝備通報表，僅縣級總量）")
    lines.append("")
    return "\n".join(lines)


def _section_8(notices: Optional[list] = None, *, trace: Optional[ValueTrace] = None) -> str:
    chapter = '捌、支援縣市應變處理情形'
    lines = [f'## {chapter}', '']
    if not notices:
        return '\n'.join(lines + ['未提供支援縣市應變處理資料，待確認。', ''])
    for index, notice in enumerate(notices):
        category = notice.get('category') or '未提供分類'
        department = notice.get('department') or '未提供單位'
        source = notice.get('source') or {}
        content = str(notice.get('content') or '').strip()
        lines += [f'### 【{category}／{department}】', '']
        if source:
            access = '災情看板匯出備份' if source.get('source_mode') == 'fallback' else '災情看板資料庫'
            reported_at = str(notice.get('reported_at') or '未提供')[:19].replace('T', ' ').replace('-', '/')
            lines += [f'來源：{access}；登錄時間：{reported_at}（臺北時間）。', '']
            if trace is not None:
                trace.record_text(reported_at, chapter=chapter, field='support_notice_time',
                                  source={**source, 'source_field': 'eventdetail.addtime'}, row_index=index)
        lines += [content or '未取得此單位的文字通報，待確認。', '']
        if content and trace is not None:
            trace.record_text(content, chapter=chapter, field='support_notice', source=source, row_index=index)
    return '\n'.join(lines)


# ── 主函式 ──────────────────────────────────────────────────────

def compose_markdown(state: Mapping[str, Any], *, narrative: Optional[str] = None,
                     trace: Optional[ValueTrace] = None) -> str:
    """從 EOCState deterministically 組裝完整處置報告 Markdown（壹~捌）。

    Args:
        state: 含 raw_evidence / d_state_vector / run_id / report_seq。
        narrative: 可選的「壹、災情簡要」開頭敘述（LLM 潤飾結果）；會先清除 EVD 代碼。
                   None/空 時用 deterministic 官話。
        trace: 可選的數值來源追溯收集器（階段 5）。傳入時每個寫進報告的數字都會被登記；
               不傳則完全不做額外工作，行為與階段 5 之前完全相同。
    Returns:
        完整 Markdown 字串。標題用 Markdown 標題語法（# / ## / ###）以套用 .doc CSS 字級。
        正文不含 [EVD-xxx]，不附「參考來源」區塊。
    """
    raw_evidence = state.get("raw_evidence") or []
    d_state = state.get("d_state_vector") or {}
    run_id = state.get("run_id", "")
    report_seq = state.get("report_seq")

    rainfall, wind, disasters = _split_evidence(raw_evidence)
    routed, cases = _route_disasters(disasters)

    source_cutoff_iso = d_state.get("timestamp") or ""
    layout_time = state.get("layout_generated_at") if state.get("layout_preview") else None
    cutoff_iso = layout_time or source_cutoff_iso
    cutoff_minguo = _to_minguo(cutoff_iso) if cutoff_iso else "統計中"
    if state.get('layout_preview') and state.get('layout_board_unavailable') and not layout_time:
        cutoff_minguo = '看板資料未取得，待確認'
    # 彙整時間：優先用 state.compiled_time（回溯產報帶入歷史時刻）；live 執行無此欄則用 now()
    compiled_iso = layout_time or state.get("compiled_time") or datetime.now().astimezone().isoformat()
    compiled_minguo = _to_minguo(compiled_iso)
    evac_time = _hhmm(source_cutoff_iso)
    # 報告標題小時：run_id 為事件名（回放）無法解析時間時，改由統計截止/彙整時間取小時。
    title_hour = ""
    for _iso in (cutoff_iso, compiled_iso):
        if not _iso:
            continue
        try:
            title_hour = f"{datetime.fromisoformat(_iso).hour:02d}時"
            break
        except (ValueError, TypeError):
            continue

    # 上班上課：優先用 state.work_school（回溯產報帶入人工版實況）；缺則用 deterministic 官話。
    # 有停班停課路由事件時改用事件文字，餵給壹.二（fallback）與肆.六，兩處同口徑、消除矛盾。
    work_school = state.get("work_school") or PLACEHOLDERS["work_school"]
    work_school_events = routed.get("work_school") or []
    if work_school_events:
        work_school = "\n".join(_event_line(d) for d in work_school_events)
    opening = clean_evidence_codes(narrative) if narrative else ""

    # 報次總表一行式摘要（回放帶入；live 無此欄 → 各 section 回退 routed/官話/「無」）
    power_summary = state.get("summary_power")
    telecom_events = routed.get("telecom") or []
    if power_summary and "(三)電信：" in power_summary and len(telecom_events) == 1:
        # enrichment 與採集可能取得不同版本；摘要與明細統一引用本次 Evidence。
        # 不以數字相同或片段相似放寬來源比對，也不修改來源原文。
        power_summary = power_summary.split("(三)電信：", 1)[0] + "(三)電信：" + " ".join(_event_line(telecom_events[0]).split())
    summary1 = {
        "power": power_summary,
        "casualty": state.get("summary_casualty"),
        "warning_zone": state.get("warning_zone"),
        "river": state.get("summary_river"),
        "shelter": state.get("summary_shelter"),
    }

    title = _report_title("" if layout_time else run_id, report_seq, title_hour)
    if state.get('layout_preview'):
        event = str(state.get('layout_event') or run_id or '').strip()
        if event and not event.startswith('RUN-') and event != '版型預覽':
            event = event.removesuffix('災害應變中心')
            title = title.replace('臺東縣災害應變中心', f'臺東縣{event}災害應變中心', 1)
    if state.get('layout_preview') and state.get('layout_board_unavailable'):
        title = '臺東縣災害應變中心處置報告內容（版型草稿－看板報次未取得）'
    parts = [
        f"# {title}",
        "",
        (f"本次彙整時間：{compiled_minguo}" if state.get('layout_preview') else
         f"統計截止時間：{cutoff_minguo}　　彙整時間：{compiled_minguo}"),
        "",
    ]
    if state.get('layout_preview'):
        parts += ['各來源日期與時點不同，依各節標示判讀；登錄及擷取時間不等於觀測或發生時間。', '']
    if opening:
        parts += [opening, ""]
    parts += [
        _section_1(routed, work_school, evac_time, summary=summary1,
                   traffic_summary=state.get("traffic_summary"), trace=trace,
                   layout_state=state if state.get('layout_preview') else None),
        _section_2(cases, routed, state.get("case_remark"),
                   state.get("case_control_summary"), trace=trace,
                   emic_selection=state.get('layout_emic_cases') if state.get('layout_preview') else None),
        _section_3(rainfall, wind, state.get("river_levels"),
                   state.get("flooding"), state.get("water_facility"), trace=trace,
                   water_events=[] if state.get("layout_preview") else routed.get("water"),
                   taipower_outages=state.get("taipower_outages"),
                   wra_river_levels=state.get("wra_river_levels") if state.get("layout_preview") else None,
                   river_selection=state.get("layout_river_selection") if state.get("layout_preview") else None,
                   water_facility_notices=state.get("water_facility_notices"),
                   weather_selection=state.get("layout_weather_selection") if state.get("layout_preview") else None,
                   layout_state=state if state.get('layout_preview') else None),
        _section_4(state.get("emergency_setup"), state.get("debris_flow"),
                   state.get("climbing_liaison"), state.get("fisher_relocation"),
                   state.get("warning_zone"), work_school, trace=trace, work_events=work_school_events,
                   debris_events=[event for event in disasters if event.get("category") == "土石流警戒"]),
        _section_5(evac_time, routed, state.get("evacuation_rows"),
                   state.get("shelter_rows"), trace=trace, layout_preview=bool(state.get('layout_preview'))),
        _section_6(routed, state.get("casualty_rows"), state.get("lifeline_rows"),
                   state.get("traffic_incidents"), state.get("electricity"),
                   state.get("power_ft"), state.get("power_unit"), trace=trace,
                   layout_preview=bool(state.get('layout_preview'))),
        (compose_a3a(state['emic_a3a_import'], trace=trace)
         if state.get('layout_preview') and state.get('emic_a3a_import') else compose_dispatch(
            state["dispatch_sheet"], trace=trace) if state.get("dispatch_sheet") else
         _section_7(state.get("equipment_dispatch"),
                   state.get("equipment_dispatch_county_total"), trace=trace)),
        _section_8(state.get('support_notices'), trace=trace),
    ]
    body = "\n".join(parts)
    # 標題序號交給範本A 的 Word 多層級清單自動產生 → 先拿掉文字序號避免雙重編號。
    body = strip_heading_sequence(body)
    # 最後保險：全文不留任何 EVD 代碼。
    return clean_evidence_codes(body)


def compose_markdown_with_sources(
    state: Mapping[str, Any], *, narrative: Optional[str] = None
) -> tuple[str, list[dict]]:
    """回傳可見 Markdown 與旁掛用來源；來源不會寫入正文。"""
    markdown = compose_markdown(state, narrative=narrative)
    return markdown, collect_report_sources(state.get("raw_evidence") or [])


def compose_markdown_with_values(
    state: Mapping[str, Any], *, narrative: Optional[str] = None
) -> tuple[str, list[dict]]:
    """回傳可見 Markdown 與**逐一數值的來源追溯**（階段 5 / DEVLOG-061）。

    與 `compose_markdown_with_sources` 是同一個模式：正文完全不變，追溯資料旁掛。
    追溯清單交給 `backend/services/value_provenance.py` 判定「草稿裡的每個數字是否
    都說得出從哪裡來」，本函式不下任何判斷。

    ⚠ 追溯只涵蓋 composer 寫進去的數字。LLM 開場白的數字**刻意不在此列**——
    那正是要被檢查出來的東西（差距表 C25）。
    """
    trace = ValueTrace()
    markdown = compose_markdown(state, narrative=narrative, trace=trace)
    # 來源判定只接受「報告 token 座標 ↔ 資料欄位座標」的精確關聯。這兩步若綁不到
    # 會留下 location_bound=False/source=None，value_source_gate 會 fail closed；
    # 絕不再退回用相同數值大小猜來源。
    from backend.services.report_value_contract import apply_contract, bind_report_locations

    records = bind_report_locations(markdown, trace.records)
    records = apply_contract(records, state)
    return markdown, records
