"""數值來源檢核（第五道檢查，全程不依賴 AI）— 階段 5 / DEVLOG-061。

要解決的問題：
    成果簡報從頭到尾主張「每一個數字，都能說出從哪裡來」，但差距表 C24 誠實標為
    **未完成**——來源標記只做到「報告層」（`report_sources` 九欄清單）與「證據層」
    （每筆 evidence 的 `SourceDescriptor`），數字本身在 `report_composer.compose_markdown()`
    變成純文字的那一刻就永遠失去身分。C25「AI 不會自己編數字」也只是部分成立：
    報告主體確實由程式組裝，但 A5 的開場白是 LLM 自然語言，**其中複述的數字沒有任何後檢查**。

本模組做的事：
    在草稿完成、進入人工審核之前，把草稿正文裡的每一個數字抓出來，判定它屬於哪一種：

        sourced      對得到 composer 記錄的來源（看板結構表 / evidence）
        derived      由已對應數值換算或加總而來（蒲福風級、柒章合計、壹章加總）
        manual       僅供舊資料相容；精確座標模式不接受報告端人工 override
        admin        行政數值（日期、時刻、報次、章節編號、電話、地址……），依白名單放行
        unsourced    以上皆非 → **E016 / P2**，要求人工確認
        not_checked  檢核本身失敗 → fail-safe，一律要求人工確認，**絕不靜靜放行**

設計約束（四條，改本檔前務必先讀）：

1. **fail-safe，不 fail-open**：任何內部例外都不得讓草稿「安靜地通過」。檢核跑不動時
   全部數值標 `not_checked` 並照樣發 E016，理由寫明「檢核未能執行」。
2. **行政數值用明確白名單，不用猜**：白名單寫在 `agent_rules.yaml:value_provenance`，
   讀不到時逐鍵回退到本檔 `_DEFAULT_RULES`（＝階段 5 上線時的行為）。
3. **數值大小不是關聯鍵**：例如「3」同時是某鄉鎮死亡數與收容所處數，兩者必須分別以
   報告 token 座標命中自己的 DB row/column；不得因同報別處也有 3 就放行。
4. **純函式**：不呼叫 LLM、不做 I/O（YAML 由 `rules_library.load_rules()` 載入）。

識別碼：草稿側每筆數值 `VP-nnnn`，composer 側每筆來源 `TV-nnnn`。
兩者在 DOCX 旁掛 JSON、帳本 `report_values` 表、state 三處都查得到（第 7 項要求）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.utils.public_errors import public_reason
from backend.isa.primitives import create_error
from backend.services.rules_library import load_rules

logger = logging.getLogger(__name__)

# ── 判定狀態 ─────────────────────────────────────────────────────

STATUS_SOURCED = "sourced"
STATUS_DERIVED = "derived"
STATUS_MANUAL = "manual"
STATUS_ADMIN = "admin"
STATUS_UNSOURCED = "unsourced"
STATUS_NOT_CHECKED = "not_checked"
STATUS_PLACEHOLDER = "no_data_placeholder"

ALL_STATUSES = (
    STATUS_SOURCED, STATUS_DERIVED, STATUS_MANUAL,
    STATUS_ADMIN, STATUS_UNSOURCED, STATUS_NOT_CHECKED, STATUS_PLACEHOLDER,
)

#: manual 僅為 legacy 純函式相容；正式精確模式不會產生 manual。
ACCOUNTED_STATUSES = (STATUS_SOURCED, STATUS_DERIVED, STATUS_MANUAL, STATUS_ADMIN)

# ── 事件碼 ───────────────────────────────────────────────────────

#: 草稿裡有業務數值對不到任何來源。P2＝需人工確認（不禁止生成）。
UNSOURCED_VALUE_CODE = "E016"
UNSOURCED_VALUE_SEVERITY = "P2"

#: AI 開場白複述了對不到來源的數字。P3＝標記不擋——因為系統已自動退回程式版開場白，
#: 問題當下就被修掉了；留碼是為了讓稽核數得出「AI 想編數字」發生過幾次。
NARRATIVE_NUMBER_CODE = "E017"
NARRATIVE_NUMBER_SEVERITY = "P3"

# ── 人工補值契約 ─────────────────────────────────────────────────

#: 人工補入數值必須齊備的欄位。缺任一欄即**不算有來源**（第 6 項要求）。
MANUAL_ENTRY_REQUIRED_FIELDS: Tuple[str, ...] = (
    "field", "value", "source", "reason", "actor", "recorded_at",
)

# ── 內建預設（YAML 缺區段時的回退值）─────────────────────────────

_DEFAULT_RULES: Dict[str, Any] = {
    # 數值比對容差。0＝必須完全相等（預設）；放寬只在有明確理由時做。
    "tolerance": 0.0,
    # 超過這個筆數的「無來源明細」不再往帳本／畫面塞，避免 payload 爆掉。
    "max_reported_unsourced": 50,
    # 行政數值白名單。以「行」為單位比對；數字的字元區間落在命中區間內即放行。
    "admin_allowlist": [
        {"category": "roc_date", "pattern": r"\d{2,4}\s*[/／]\s*\d{1,2}\s*[/／]\s*\d{1,2}"},
        {"category": "iso_date", "pattern": r"\d{4}-\d{2}-\d{2}"},
        {"category": "calendar_month_day", "pattern": r"\d{1,2}\s*月\s*\d{1,2}\s*日"},
        {"category": "calendar_month_day", "pattern": r"\d{1,2}\s*月份"},
        {"category": "clock_time", "pattern": r"\d{1,2}\s*[：:]\s*\d{2}"},
        # ⚠ 「時」不帶「分」不放行：曾放行「本區累計停電 12 時」的 12（真業務數字）。
        # composer 唯一會印出裸「N時」的地方是「(第N報-HH時)」，那個由下面 report_sequence
        # 的 `[-－]\s*\d{1,2}\s*時` 另外涵蓋，不受此收緊影響。
        {"category": "clock_time",
         "pattern": r"\d{1,2}\s*時\s*\d{1,2}\s*分(?:\s*\d{1,2}\s*秒)?"},
        {"category": "report_sequence", "pattern": r"第\s*\d+\s*報"},
        {"category": "report_sequence", "pattern": r"[-－]\s*\d{1,2}\s*時"},
        {"category": "heading_enumerator", "pattern": r"^\s*[（(]?\s*\d+\s*[）)．.、]"},
        {"category": "table_row_index", "pattern": r"^\s*\|\s*\d+\s*\|"},
        {"category": "phone", "pattern": r"[（(]\s*0\d{1,3}\s*[）)]\s*\d{6,8}"},
        {"category": "phone", "pattern": r"0800[-\s]?\d{3}[-\s]?\d{3}"},
        {"category": "phone", "pattern": r"09\d{2}[-\s]?\d{3}[-\s]?\d{3}"},
        # ⚠ 舊版裸「\d+(鄰|號|樓|巷|弄|段|路|街)」曾放行「1號橋樑中斷」的 1（真業務數字）。
        # 收緊為必須先出現路名（路/街/道），數字才算地址的一部分；「N號橋樑」「N號機組」
        # 這類非地址用語不會有路名前綴，因此不放行。
        {"category": "address",
         "pattern": r"[一-鿿]{1,6}(?:路|街|道)\s*(?:\d+\s*(?:段|巷|弄|鄰)\s*)*"
                    r"\d+\s*號(?:\s*\d+\s*樓)?"},
        {"category": "page_attachment", "pattern": r"附件\s*\d+"},
        {"category": "page_attachment", "pattern": r"第\s*\d+\s*頁"},
        # 表格截斷註記：「（僅列前5大測站，其餘3站略）」——N 由測站數推導，非業務數值。
        {"category": "truncation_note", "pattern": r"僅列前\s*\d+\s*大測站"},
        {"category": "truncation_note", "pattern": r"其餘\s*\d+\s*站略"},
        # 法規門檻：章節開頭寫死的判定標準，不是本報的觀測值。
        # ⚠ 舊版「達豪雨標準[^|\n]*」會吞掉整行行尾，放行同一行後面任何捏造數字
        # （如「達豪雨標準，本鄉撤離 999 人」的 999）。「達豪雨標準」本身無數字，
        # 底下這條「N小時...達N毫米以上」已精確覆蓋 composer 唯一會印出的門檻數字，
        # 不需要、也不可以再用萬用字元吞行尾。
        {"category": "regulatory_threshold",
         "pattern": r"\d+\s*小時(?:累積)?(?:雨量)?\s*(?:累積)?達\s*\d+\s*毫米以上"},
        {"category": "version_id", "pattern": r"v\d+(?:\.\d+)*"},
    ],
}

_CHAPTER_RE = re.compile(r"^##\s+(.+)$")
_SECTION_RE = re.compile(r"^###\s+(.+)$")
# 全形數字與標點正規化（長度 1:1，字元位移不變，因此可安全用於區間比對）
# ⚠ 只正規化全形**數字**與小數點。全形逗號「，」是中文句讀，**絕不可**當成千分位——
# 「客運：8163，20:20台東往池上停駛」會被併成 816320。實測 8 份真實報告時就踩到這個雷。
_FULLWIDTH_MAP = str.maketrans("０１２３４５６７８９．", "0123456789.")
# 千分位必須是「三位一組」才算，否則「8163,20」會被讀成一個數字。
_NUMBER_RE = re.compile(r"-?\d+(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?")


# ── 設定載入 ─────────────────────────────────────────────────────

def load_value_rules() -> Dict[str, Any]:
    """讀 `agent_rules.yaml:value_provenance`，逐鍵回退到內建預設。

    回退不是「不檢查」——是刻意的 fail-safe：設定檔壞掉時退回上線當天的行為，
    而不是退化成「都放行」。
    """
    merged: Dict[str, Any] = {
        "tolerance": _DEFAULT_RULES["tolerance"],
        "max_reported_unsourced": _DEFAULT_RULES["max_reported_unsourced"],
        "admin_allowlist": list(_DEFAULT_RULES["admin_allowlist"]),
    }
    try:
        section = (load_rules() or {}).get("value_provenance")
    except Exception as exc:  # 設定讀取失敗不得讓檢核崩掉
        logger.warning("[value_provenance] 讀取 value_provenance 失敗，改用內建預設：%s", exc)
        return merged
    if not isinstance(section, dict):
        return merged
    for key, value in section.items():
        if value is None:
            continue
        merged[key] = value
    return merged


def _compiled_allowlist(rules: Dict[str, Any]) -> List[Tuple[str, Any]]:
    """把白名單編譯成 (category, pattern)。壞掉的單一條目略過並記 warning，不整組作廢。"""
    out: List[Tuple[str, Any]] = []
    for entry in rules.get("admin_allowlist") or []:
        if not isinstance(entry, dict):
            continue
        pattern = entry.get("pattern")
        category = str(entry.get("category") or "admin")
        if not pattern:
            continue
        try:
            out.append((category, re.compile(str(pattern))))
        except re.error as exc:
            logger.warning("[value_provenance] 白名單樣式無法編譯，已略過：%s（%s）", pattern, exc)
    return out


# ── 數字擷取 ─────────────────────────────────────────────────────

def normalize_number(raw: Any) -> Optional[float]:
    """「2,763」「１２.５」「-3」→ float。無法解析回 None。"""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).translate(_FULLWIDTH_MAP).replace(",", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def value_key(value: Optional[float]) -> Optional[str]:
    """數值的比對鍵。統一到小數 6 位，避免浮點表示差異造成假性不 match。"""
    if value is None:
        return None
    return f"{value:.6f}"


def _chapter_of(lines: Sequence[str], line_no: int) -> Optional[str]:
    """往回找最近的一個章節標題，讓「無來源」訊息說得出是第幾章。"""
    for idx in range(line_no - 1, -1, -1):
        stripped = lines[idx].strip()
        match = _CHAPTER_RE.match(stripped)
        if match:
            return match.group(1).strip()
    return None


def _section_of(lines: Sequence[str], line_no: int) -> Optional[str]:
    for idx in range(line_no - 1, -1, -1):
        stripped = lines[idx].strip()
        match = _SECTION_RE.match(stripped)
        if match:
            return match.group(1).strip()
        if _CHAPTER_RE.match(stripped):
            break
    return None


def extract_numeric_tokens(text: Optional[str]) -> List[Dict[str, Any]]:
    """把文字中的阿拉伯數字逐一抓出來，保留行號與字元區間。

    刻意**只抓阿拉伯數字**：中文數字（七級風、第二十一報）在本系統裡幾乎都是
    行政或法規用語，抓進來只會製造假警報。
    """
    tokens: List[Dict[str, Any]] = []
    if not text:
        return tokens
    lines = text.splitlines()
    for line_no, line in enumerate(lines, start=1):
        normalized_line = line.translate(_FULLWIDTH_MAP)
        for match in _NUMBER_RE.finditer(normalized_line):
            value = normalize_number(match.group(0))
            if value is None:
                continue
            tokens.append({
                "raw": match.group(0),
                "value": value,
                "line_no": line_no,
                "line": line,
                "normalized_line": normalized_line,
                "start": match.start(),
                "end": match.end(),
                "chapter": _chapter_of(lines, line_no),
                "section": _section_of(lines, line_no),
            })
    return tokens


def admin_category(token: Dict[str, Any],
                   allowlist: Sequence[Tuple[str, Any]]) -> Optional[str]:
    """這個數字是否落在某條行政白名單命中的區間內？是的話回類別名。"""
    line = token.get("normalized_line") or ""
    start, end = token.get("start", 0), token.get("end", 0)
    for category, pattern in allowlist:
        for match in pattern.finditer(line):
            if match.start() <= start and end <= match.end():
                return category
    return None


# ── 人工補值 ─────────────────────────────────────────────────────

def validate_manual_entries(entries: Any) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """把人工補值分成「六欄齊全」與「被退回」兩堆。

    退回的不是丟掉——它們會被當成**沒有來源**，其數值若出現在草稿裡就報 E016。
    這是第 6 項要求的執行面：沒記操作者／原因／來源／時間，就不算有來源。
    """
    valid: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            rejected.append({"entry": entry, "missing": list(MANUAL_ENTRY_REQUIRED_FIELDS),
                             "reason": "不是物件"})
            continue
        missing = [
            field for field in MANUAL_ENTRY_REQUIRED_FIELDS
            if entry.get(field) is None
            or (isinstance(entry.get(field), str) and not entry[field].strip())
        ]
        if missing:
            rejected.append({"entry": entry, "missing": missing, "reason": "必要欄位缺漏"})
            continue
        if normalize_number(entry.get("value")) is None:
            rejected.append({"entry": entry, "missing": ["value"],
                             "reason": "value 不是可解析的數值"})
            continue
        valid.append(entry)
    return valid, rejected


# ── 索引 ─────────────────────────────────────────────────────────

def _exact_source(source: Any) -> bool:
    return isinstance(source, dict) and all(source.get(key) for key in (
        "source_system", "source_locator", "source_field", "source_record_id"
    ))


def _trace_candidate(record: Dict[str, Any]) -> Dict[str, Any]:
    placeholder = bool(record.get("placeholder"))
    derived = bool(record.get("derived"))
    exact = _exact_source(record.get("source"))
    inputs = [item for item in (record.get("source_inputs") or []) if _exact_source(item)]
    if placeholder:
        kind = STATUS_PLACEHOLDER
    elif derived and record.get("derivation") and (exact or inputs):
        kind = STATUS_DERIVED
    elif exact:
        kind = STATUS_SOURCED
    else:
        kind = STATUS_UNSOURCED
    return {
        "kind": kind,
        "trace_id": record.get("trace_id"),
        "chapter": record.get("chapter"),
        "table_id": record.get("table_id"),
        "column": record.get("column"),
        "row_label": record.get("row_label"),
        "row_key": record.get("row_key"),
        "field": record.get("field"),
        "field_class": record.get("field_class"),
        "canonical_key": record.get("canonical_key"),
        "location_id": record.get("location_id"),
        "docx_bookmark": record.get("docx_bookmark"),
        "block_type": record.get("block_type"),
        "row_index": record.get("row_index"),
        "column_index": record.get("column_index"),
        "derivation": record.get("derivation"),
        "source": record.get("source"),
        "source_inputs": inputs,
        "reason": (
            "格式骨架不代表資料庫中的 0" if placeholder else
            "缺少 report location 或 DB table/row/column" if kind == STATUS_UNSOURCED else None
        ),
    }


def build_value_index(trace_records: Optional[Sequence[Dict[str, Any]]],
                      manual_entries: Optional[Sequence[Dict[str, Any]]] = None,
                      *, allow_legacy_manual: bool = True,
                      ) -> Dict[str, List[Dict[str, Any]]]:
    """建立精確位置索引；只有全為舊 trace 時才保留相容模式。

    正式 composer 會提供 ``location_bound/line_no/start/end``，此時只建立
    ``line:start:end`` 索引；數值大小索引僅供尚未遷移的純函式測試／舊資料讀取，
    不會與精確模式混用。
    """
    index: Dict[str, List[Dict[str, Any]]] = {}
    traces = [record for record in (trace_records or []) if isinstance(record, dict)]
    # A failed binding is still a location-aware trace. Never fall back to
    # matching equal numbers when every expected location was lost.
    strict = any("location_bound" in record for record in traces)
    index["__strict__"] = [strict]  # type: ignore[list-item]
    for record in trace_records or []:
        if not isinstance(record, dict):
            continue
        if strict:
            if not record.get("location_bound"):
                continue
            key = f"@{record.get('line_no')}:{record.get('start')}:{record.get('end')}"
        else:
            key = value_key(normalize_number(record.get("value")))
        if key is None:
            continue
        candidate = _trace_candidate(record)
        # 舊 trace 沒有 SourceDescriptor；只在 legacy compatibility 模式維持原行為。
        if not strict and candidate["kind"] == STATUS_UNSOURCED:
            candidate["kind"] = STATUS_DERIVED if record.get("derived") else STATUS_SOURCED
        index.setdefault(key, []).append(candidate)
    for entry in (manual_entries or []) if allow_legacy_manual and not strict else []:
        if not isinstance(entry, dict):
            continue
        key = value_key(normalize_number(entry.get("value")))
        if key is None:
            continue
        index.setdefault(key, []).append({
            "kind": STATUS_MANUAL,
            "field": entry.get("field"),
            "source": entry.get("source"),
            "reason": entry.get("reason"),
            "actor": entry.get("actor"),
            "recorded_at": entry.get("recorded_at"),
        })
    return index


def _lookup(index: Dict[str, List[Dict[str, Any]]], value: float,
            tolerance: float, *, token: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    strict = bool((index.get("__strict__") or [False])[0])
    if strict:
        if token is None:
            return []
        key = f"@{token.get('line_no')}:{token.get('start')}:{token.get('end')}"
        return list(index.get(key) or [])
    key = value_key(value)
    if key is None:
        return []
    exact = index.get(key)
    if exact:
        return list(exact)
    if not tolerance:
        return []
    hits: List[Dict[str, Any]] = []
    for other_key, records in index.items():
        if str(other_key).startswith("__"):
            continue
        try:
            if abs(float(other_key) - value) <= tolerance:
                hits.extend(records)
        except (TypeError, ValueError):
            continue
    return hits


# ── 主檢核 ───────────────────────────────────────────────────────

def _excerpt(line: str, limit: int = 80) -> str:
    text = (line or "").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def check_text_values(text: Optional[str],
                      index: Dict[str, List[Dict[str, Any]]],
                      rules: Optional[Dict[str, Any]] = None,
                      *,
                      id_prefix: str = "VP",
                      ) -> List[Dict[str, Any]]:
    """逐一判定文字中每個數字的來源狀態，回傳可稽核的記錄清單。"""
    rules = rules or load_value_rules()
    allowlist = _compiled_allowlist(rules)
    try:
        tolerance = float(rules.get("tolerance") or 0.0)
    except (TypeError, ValueError):
        tolerance = 0.0

    records: List[Dict[str, Any]] = []
    for seq, token in enumerate(extract_numeric_tokens(text), start=1):
        category = admin_category(token, allowlist)
        if category:
            status: str = STATUS_ADMIN
            matches: List[Dict[str, Any]] = []
        else:
            matches = _lookup(index, token["value"], tolerance, token=token)
            # 精確位置只會有同一 token 的候選；候選本身缺 DB 座標也不得通過。
            status = matches[0]["kind"] if matches else STATUS_UNSOURCED
        records.append({
            "provenance_id": f"{id_prefix}-{seq:04d}",
            "rendered": token["raw"],
            "value": token["value"],
            "status": status,
            "admin_category": category,
            "chapter": token.get("chapter"),
            "section": token.get("section"),
            "line_no": token["line_no"],
            "start": token["start"],
            "end": token["end"],
            "location_id": f"L{token['line_no']}:C{token['start'] + 1}-{token['end']}",
            "excerpt": _excerpt(token["line"]),
            "matches": matches,
        })
    return records


def compute_digest(records: Sequence[Dict[str, Any]]) -> str:
    """來源清單的 canonical digest，供 DOCX 屬性與帳本互相印證。"""
    payload = [
        {"provenance_id": r.get("provenance_id"), "rendered": r.get("rendered"),
         "status": r.get("status")}
        for r in records
    ]
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def summarize(records: Sequence[Dict[str, Any]],
              rules: Optional[Dict[str, Any]] = None,
              *,
              status: Optional[str] = None,
              note: Optional[str] = None) -> Dict[str, Any]:
    """把逐筆記錄壓成可以安全塞進帳本與 API 回應的摘要。"""
    rules = rules or load_value_rules()
    try:
        limit = int(rules.get("max_reported_unsourced")
                    or _DEFAULT_RULES["max_reported_unsourced"])
    except (TypeError, ValueError):
        limit = _DEFAULT_RULES["max_reported_unsourced"]

    counts = {name: 0 for name in ALL_STATUSES}
    for record in records:
        name = record.get("status", STATUS_UNSOURCED)
        counts[name] = counts.get(name, 0) + 1

    unsourced = [
        {
            "provenance_id": r.get("provenance_id"),
            "rendered": r.get("rendered"),
            "chapter": r.get("chapter"),
            "section": r.get("section"),
            "line_no": r.get("line_no"),
            "excerpt": r.get("excerpt"),
        }
        for r in records if r.get("status") in {STATUS_UNSOURCED, STATUS_PLACEHOLDER}
    ]

    resolved_status = status
    if resolved_status is None:
        resolved_status = "unsourced_values" if unsourced else "ok"

    return {
        "status": resolved_status,
        "note": note,
        "total": len(records),
        "counts": counts,
        "unsourced_count": len(unsourced),
        "unsourced": unsourced[:limit],
        "unsourced_truncated": len(unsourced) > limit,
        "digest": compute_digest(records),
    }


def build_unsourced_error(summary: Dict[str, Any]) -> Dict[str, Any]:
    """把無來源數值摘要轉成 ActiveError（E016 / P2）。"""
    if summary.get("status") == STATUS_NOT_CHECKED:
        return create_error(
            UNSOURCED_VALUE_CODE, UNSOURCED_VALUE_SEVERITY,
            f"數值來源檢核未能執行（{summary.get('note') or '原因不明'}）："
            "本報所有數值均未經來源比對，禁止發布；請排除檢核錯誤後重新產報。",
        )
    samples = summary.get("unsourced") or []
    preview = "；".join(
        f"{s.get('chapter') or '未分章'}「{s.get('rendered')}」（第{s.get('line_no')}行）"
        for s in samples[:5]
    )
    total = summary.get("unsourced_count", 0)
    more = "" if total <= 5 else f"（另有 {total - 5} 筆）"
    return create_error(
        UNSOURCED_VALUE_CODE, UNSOURCED_VALUE_SEVERITY,
        f"草稿有 {total} 個業務數值對不到任何來源，"
        f"禁止發布；請回災情看板來源列訂正後重新產報：{preview}{more}",
    )


def build_narrative_error(offending: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """AI 開場白複述了無來源數字 → E017 / P3（已自動退回程式版開場白）。"""
    preview = "、".join(str(item.get("rendered")) for item in offending[:5])
    return create_error(
        NARRATIVE_NUMBER_CODE, NARRATIVE_NUMBER_SEVERITY,
        f"AI 開場白出現無資料來源的數字（{preview}），已改用程式組裝的開場白，"
        "報告內容不受影響。",
    )


def check_narrative_numbers(narrative: Optional[str],
                            index: Dict[str, List[Dict[str, Any]]],
                            rules: Optional[Dict[str, Any]] = None,
                            ) -> Tuple[bool, List[Dict[str, Any]]]:
    """A5 開場白後檢核。回 (是否可採用, 無來源數字清單)。

    對應差距表 C25：報告主體本來就是程式組裝的，唯一可能「編數字」的地方就是這段
    LLM 自然語言。手法沿用 QA 機器人 C7 的出處 post-check：**驗不過就退回原本的
    deterministic 版本**，不試圖修補 AI 的句子。
    """
    if not narrative or not str(narrative).strip():
        return True, []
    records = check_text_values(narrative, index, rules, id_prefix="NAR")
    offending = [r for r in records if r.get("status") == STATUS_UNSOURCED]
    return (not offending), offending


def run_value_source_check(state: Dict[str, Any]) -> Dict[str, Any]:
    """第五道檢查的主進入點。

    Returns:
        {"errors": [ActiveError], "records": [...], "summary": {...},
         "manual_rejected": [...]}

    **fail-safe**：任何例外都不會讓草稿安靜通過——改標 `not_checked` 並照樣發 E016，
    禁止發布且必須排除錯誤後重跑。「檢核跑不動」與「檢核通過」在稽核上必須
    看得出差別，人工備註不能覆寫。
    """
    try:
        rules = load_value_rules()
        draft = state.get("draft_report") or {}
        body = draft.get("body") if isinstance(draft, dict) else None
        trace_records = state.get("value_trace") or []
        manual_valid, manual_rejected = validate_manual_entries(
            state.get("manual_value_entries"))

        if not body:
            summary = summarize([], rules, status=STATUS_NOT_CHECKED,
                                note="草稿正文為空，無可檢核內容")
            return {"errors": [build_unsourced_error(summary)], "records": [],
                    "summary": summary, "manual_rejected": manual_rejected}

        # 正式路徑不接受「人工把這個數字勾成正確」的 override。合法訂正必須先寫回
        # 看板來源列，再由下一次快照產生完整 source row/field/actor/reason/time 稽核鏈。
        index = build_value_index(
            trace_records, manual_valid, allow_legacy_manual=False)
        records = check_text_values(body, index, rules)
        summary = summarize(records, rules)
        errors = [build_unsourced_error(summary)] if summary["unsourced_count"] else []
        return {"errors": errors, "records": records, "summary": summary,
                "manual_rejected": manual_rejected}
    except Exception as exc:  # noqa: BLE001 —— 檢核失敗一律轉人工，不得靜靜放行
        logger.exception("[value_provenance] 數值來源檢核失敗，改走 fail-safe：%s", exc)
        summary = summarize([], status=STATUS_NOT_CHECKED, note=public_reason(exc))
        return {"errors": [build_unsourced_error(summary)], "records": [],
                "summary": summary, "manual_rejected": []}


def describe(status: str) -> str:
    """給畫面用的白話說明。"""
    return {
        STATUS_SOURCED: "已對應到資料來源",
        STATUS_DERIVED: "由已對應數值換算或加總",
        STATUS_MANUAL: "人工補入（已記錄操作者、原因、來源、時間）",
        STATUS_ADMIN: "行政數值（日期／時刻／報次／編號等）",
        STATUS_UNSOURCED: "對不到任何來源，需人工確認",
        STATUS_NOT_CHECKED: "檢核未能執行，禁止發布並須排除錯誤後重跑",
        STATUS_PLACEHOLDER: "無資料格式骨架，不代表資料庫中的 0，禁止發布",
    }.get(status, status)
