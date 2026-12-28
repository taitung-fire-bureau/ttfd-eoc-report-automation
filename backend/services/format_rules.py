"""格式規則（第一道固定規則，全程不依賴 AI）— 階段 4 / DEVLOG-060。

把 Format Gate 原本硬編碼在 `format_validation_gate.py` 常數裡的檢查外置成可設定規則，
並補上原本缺的四項：**型別、單位、schema、明確的空值政策**。

設計約束（三條，改本檔前務必先讀）：

1. **fail-safe，不 fail-open**：`agent_rules.yaml` 缺 `format_rules:` 區段或整份 YAML 讀不到時，
   一律回退到本檔的 `_DEFAULT_RULES`＝階段 4 之前的行為，**絕不**退化成「都不檢查」。
2. **阻擋力分兩級**：`blocking=True` 的違規進 `format_gate_failures`（沿用原字串格式，
   既有測試與 dashboard 都在讀）；`blocking=False` 的只進 `format_gate_warnings`。
   單位與範本用語刻意設為非阻擋——那些字是承辦人沿用十年的既有文字（見
   `docs/golden_sample/04_人工錯誤分析.md` §五），擋下來只會讓產報停擺，標記出來才是正解。
3. **純函式**：不呼叫 LLM、不做 I/O（YAML 由 `rules_library.load_rules()` 快取載入）。

規則識別碼一律以 `FMT-` 開頭，違規記錄都帶 `rule_id`，帳本與 A6 畫面才看得出是哪一條。
"""

from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any, Dict, List, Optional

from backend.utils.public_errors import public_reason
from backend.models.source_types import VALID_SOURCE_TYPES
from backend.services.rules_library import check_forbidden_terms, load_rules
from backend.services.schema_drift import (
    DriftKind,
    PathExpectation,
    SchemaExpectation,
    check_type,
    detect_schema_drift,
)

logger = logging.getLogger(__name__)

# ── 規則識別碼 ───────────────────────────────────────────────────

RULE_REQUIRED = "FMT-REQUIRED"        # 必填欄位
RULE_NULL = "FMT-NULL"                # 空值政策（併在 FMT-REQUIRED 的判定裡）
RULE_TYPE = "FMT-TYPE"                # 型別
RULE_ENUM = "FMT-ENUM"                # 列舉白名單
RULE_DATETIME = "FMT-DATETIME"        # 日期時間可解析 + 合理區間
RULE_STALE_DISASTER = "FMT-STALE-DISASTER"  # 舊災情可產稿，核准前須確認
RULE_SCHEMA = "FMT-SCHEMA"            # evidence chunk schema
RULE_UNIT = "FMT-UNIT"                # 單位一致性
RULE_TEMPLATE = "FMT-TEMPLATE"        # 已知範本錯字
RULE_FORBIDDEN = "FMT-FORBIDDEN"      # 禁用詞
RULE_EMPTY_INPUT = "FMT-EMPTY-INPUT"  # 整批 chunks 為空

ALL_RULE_IDS = (
    RULE_EMPTY_INPUT, RULE_REQUIRED, RULE_NULL, RULE_TYPE, RULE_ENUM,
    RULE_DATETIME, RULE_SCHEMA, RULE_UNIT, RULE_TEMPLATE, RULE_FORBIDDEN,
)

# ── 內建預設（＝階段 4 之前的行為；YAML 缺區段時的回退值）────────────

_DEFAULT_RULES: Dict[str, Any] = {
    "required_fields": ["evidence_id", "source_type", "observation_time", "content_summary"],
    # 空值政策：明確寫出每種「空」算不算缺漏，不再靠隱含的 truthiness。
    # zero_is_missing=False 修掉原本 `not chunk.get(f)` 把數值 0 當成缺漏的問題。
    "null_policy": {
        "none_is_missing": True,
        "empty_string_is_missing": True,
        "whitespace_only_is_missing": True,
        "zero_is_missing": False,
        "false_is_missing": False,
        "empty_collection_is_missing": True,
    },
    "field_types": {
        "evidence_id": "str",
        "source_type": "str",
        "observation_time": "str",
        "collection_time": "str",
        "content_summary": "str",
        "sha256_hash": "str",
        "source_path": "str",
    },
    "enums": {
        "source_type": list(VALID_SOURCE_TYPES),
    },
    "datetime": {
        "fields": ["observation_time"],
        "window_hours": 24,
        "formats": [
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%dT%H:%M:%S%z",
            "%Y-%m-%dT%H:%M:%S.%f",
            "%Y-%m-%dT%H:%M:%S.%f%z",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M:%S%z",
        ],
    },
    # 單位：命中 wrong 即標記（非阻擋）。出處：04_人工錯誤分析.md §五「UNIT 雨量單位標成釐米」。
    "units": [
        {"wrong": "釐米", "correct": "毫米", "measure": "rainfall"},
        {"wrong": "公釐/時", "correct": "毫米/小時", "measure": "rainfall"},
    ],
    # 範本用語：R-TEMPLATE-TYPO（04_人工錯誤分析.md §五建議）。非阻擋，只標記。
    "template_phrases": [
        {"wrong": "支援縣市害", "correct": "支援縣市災害"},
        {"wrong": "人名傷亡", "correct": "人員傷亡"},
    ],
    # 每條規則是否具阻擋力。未列出的規則預設阻擋（保守）。
    "blocking": {
        RULE_EMPTY_INPUT: True,
        RULE_REQUIRED: True,
        RULE_NULL: True,
        RULE_TYPE: True,
        RULE_ENUM: True,
        RULE_DATETIME: True,
        RULE_SCHEMA: True,
        RULE_FORBIDDEN: True,
        RULE_UNIT: False,
        RULE_TEMPLATE: False,
    },
}

# evidence chunk 的 schema 期望——重用 schema_drift 這套既有機制
# （原本只有 A1/A2 在用，是全系統唯一的型別/路徑檢查器，不另建平行實作）。
EVIDENCE_CHUNK_SCHEMA = SchemaExpectation(
    source_name="Evidence_Chunk",
    required_paths=[
        PathExpectation("evidence_id", "str", critical=True),
        PathExpectation("source_type", "str", critical=True),
        PathExpectation("observation_time", "str", critical=True),
        PathExpectation("content_summary", "str", critical=True),
    ],
)


def load_format_rules() -> Dict[str, Any]:
    """讀取 `agent_rules.yaml` 的 `format_rules:`；缺區段／讀不到 → 回退內建預設。

    採「逐鍵回退」而非「整包二選一」：YAML 只寫了 `units:` 時，其餘鍵仍用內建預設，
    避免設定寫一半就把既有檢查整批關掉。
    """
    merged = dict(_DEFAULT_RULES)
    try:
        section = (load_rules() or {}).get("format_rules")
    except Exception as exc:  # 防禦：設定讀取失敗不得讓 Gate 崩掉
        logger.warning("[format_rules] 讀取 format_rules 失敗，改用內建預設：%s", exc)
        return merged
    if not isinstance(section, dict):
        return merged
    for key, value in section.items():
        if value is None:
            continue
        if key == "blocking" and isinstance(value, dict):
            merged_blocking = dict(_DEFAULT_RULES["blocking"])
            merged_blocking.update(value)
            merged[key] = merged_blocking
        elif key == "null_policy" and isinstance(value, dict):
            merged_policy = dict(_DEFAULT_RULES["null_policy"])
            merged_policy.update(value)
            merged[key] = merged_policy
        else:
            merged[key] = value
    return merged


def is_blocking(rule_id: str, rules: Optional[Dict[str, Any]] = None) -> bool:
    """該規則是否具阻擋力。未登錄的規則一律視為阻擋（保守）。"""
    rules = rules if rules is not None else load_format_rules()
    return bool((rules.get("blocking") or {}).get(rule_id, True))


def _violation(rule_id: str, field: str, message: str, rules: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "rule_id": rule_id,
        "field": field,
        "message": message,
        "blocking": is_blocking(rule_id, rules),
    }


# ── 空值政策 ─────────────────────────────────────────────────────

def is_missing(value: Any, policy: Optional[Dict[str, Any]] = None) -> bool:
    """依明確的空值政策判斷「這個值算不算沒填」。

    刻意不用 `not value`：那會把數值 0 與布林 False 誤判成缺漏。
    """
    policy = policy if policy else _DEFAULT_RULES["null_policy"]
    if value is None:
        return bool(policy.get("none_is_missing", True))
    if isinstance(value, bool):
        return value is False and bool(policy.get("false_is_missing", False))
    if isinstance(value, (int, float)):
        return value == 0 and bool(policy.get("zero_is_missing", False))
    if isinstance(value, str):
        if value == "":
            return bool(policy.get("empty_string_is_missing", True))
        if not value.strip():
            return bool(policy.get("whitespace_only_is_missing", True))
        return False
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) == 0 and bool(policy.get("empty_collection_is_missing", True))
    return False


# ── 逐項檢查 ─────────────────────────────────────────────────────

def check_required(chunk: dict, rules: Dict[str, Any]) -> List[Dict[str, Any]]:
    """必填欄位 + 空值政策。訊息沿用原格式（既有測試與 dashboard 都在讀）。"""
    policy = rules.get("null_policy") or {}
    missing = [
        f for f in (rules.get("required_fields") or [])
        if is_missing(chunk.get(f), policy)
    ]
    if not missing:
        return []
    return [_violation(
        RULE_REQUIRED, ",".join(missing),
        f"缺少必要欄位 {', '.join(missing)}", rules,
    )]


def check_types(chunk: dict, rules: Dict[str, Any]) -> List[Dict[str, Any]]:
    """型別檢查。只檢查「有填的」欄位——沒填是 FMT-REQUIRED 的事，不重複報。"""
    out: List[Dict[str, Any]] = []
    for field, expected in (rules.get("field_types") or {}).items():
        if field not in chunk:
            continue
        value = chunk.get(field)
        if value is None:
            continue
        if not check_type(value, str(expected)):
            out.append(_violation(
                RULE_TYPE, field,
                f"{field} 型別錯誤（期望 {expected}，實得 {type(value).__name__}）",
                rules,
            ))
    return out


def check_enums(chunk: dict, rules: Dict[str, Any]) -> List[Dict[str, Any]]:
    """列舉白名單。沿用原本「source_type 'X' 不在合法清單中」的訊息。"""
    out: List[Dict[str, Any]] = []
    for field, allowed in (rules.get("enums") or {}).items():
        value = chunk.get(field)
        if is_missing(value, rules.get("null_policy")):
            continue
        if value not in (allowed or []):
            out.append(_violation(
                RULE_ENUM, field,
                f"{field} '{value}' 不在合法清單中", rules,
            ))
    return out


def parse_datetime(time_str: str, formats: Optional[List[str]] = None) -> Optional[datetime]:
    """解析多種常見時間格式；全部失敗回 None。"""
    if not isinstance(time_str, str) or not time_str:
        return None
    for fmt in (formats or _DEFAULT_RULES["datetime"]["formats"]):
        try:
            return datetime.strptime(time_str, fmt)
        except ValueError:
            continue
    return None


def check_datetimes(chunk: dict, now: datetime, rules: Dict[str, Any]) -> List[Dict[str, Any]]:
    """日期時間：可解析 + 與現在的距離在 ±window_hours 內（對稱檢查，未來時間也擋）。"""
    cfg = rules.get("datetime") or {}
    formats = cfg.get("formats") or _DEFAULT_RULES["datetime"]["formats"]
    max_hours = cfg.get("window_hours", 24)
    out: List[Dict[str, Any]] = []
    for field in (cfg.get("fields") or []):
        raw = chunk.get(field)
        if is_missing(raw, rules.get("null_policy")):
            continue
        if not isinstance(raw, str):
            continue  # 型別問題由 FMT-TYPE 報，不重複
        parsed = parse_datetime(raw, formats)
        if parsed is None:
            out.append(_violation(
                RULE_DATETIME, field,
                f"{field} 格式無法解析：'{raw}'", rules,
            ))
            continue
        try:
            taipei = ZoneInfo("Asia/Taipei")
            reference = now if now.tzinfo else now.replace(tzinfo=taipei)
            observed = parsed if parsed.tzinfo else parsed.replace(tzinfo=taipei)
            age = (reference - observed).total_seconds()
            delta = abs(age)
            if delta > float(max_hours) * 3600:
                hours_diff = round(delta / 3600, 1)
                if (field == "observation_time" and age > 0
                        and chunk.get("source_type") == "Fire_Dept_Scraper"):
                    out.append({
                        "rule_id": RULE_STALE_DISASTER, "field": field,
                        "blocking": False, "requires_confirmation": True,
                        "observation_time": raw,
                        "content_summary": chunk.get("content_summary", ""),
                        "message": f"災情時效待確認：{chunk.get('content_summary', '')}；"
                                   f"最後通報 {raw}，已逾 {hours_diff} 小時。"
                                   "可繼續產稿；核准前須查證現況並填寫確認說明。",
                    })
                    continue
                out.append(_violation(
                    RULE_DATETIME, field,
                    f"{field} 超出合理範圍（與現在相差 {hours_diff} 小時，上限 {max_hours} 小時）",
                    rules,
                ))
        except Exception as exc:  # 防禦：時間比較失敗當成驗證失敗，不讓例外冒出去
            out.append(_violation(RULE_DATETIME, field, public_reason(exc), rules))
    return out


def check_schema(chunk: dict, rules: Dict[str, Any]) -> List[Dict[str, Any]]:
    """chunk 結構檢查——重用 schema_drift。

    只回報 TYPE_MISMATCH：MISSING_REQUIRED / EMPTY_REQUIRED 已由 FMT-REQUIRED 覆蓋，
    兩邊都報會讓同一件事在 A6 畫面上出現兩次。
    """
    out: List[Dict[str, Any]] = []
    try:
        events = detect_schema_drift(chunk, EVIDENCE_CHUNK_SCHEMA)
    except Exception as exc:  # 防禦：schema 比對失敗不得讓 Gate 崩掉
        logger.warning("[format_rules] schema 比對失敗（skip）：%s", exc)
        return out
    for ev in events:
        if ev.kind != DriftKind.TYPE_MISMATCH:
            continue
        out.append(_violation(
            RULE_SCHEMA, ev.path,
            f"schema 不符：{ev.path} 期望 {ev.expected_type}，實得 {ev.actual_repr}",
            rules,
        ))
    return out


def check_units(text: str, rules: Dict[str, Any]) -> List[Dict[str, Any]]:
    """單位一致性（非阻擋）：命中已知錯誤單位即標記正確寫法。"""
    if not text or not isinstance(text, str):
        return []
    out: List[Dict[str, Any]] = []
    for entry in (rules.get("units") or []):
        wrong = (entry or {}).get("wrong")
        if wrong and wrong in text:
            out.append(_violation(
                RULE_UNIT, "content_summary",
                f"單位用語「{wrong}」建議改為「{entry.get('correct', '')}」",
                rules,
            ))
    return out


def check_template_phrases(text: str, rules: Dict[str, Any]) -> List[Dict[str, Any]]:
    """已知範本錯字（非阻擋）：R-TEMPLATE-TYPO。

    ⚠ 只收「錯字不是正確寫法之子字串」的條目。像「台東 → 臺東」這種，
    正確寫法本身不含錯字、可安全比對；但若日後有人加了 correct 含 wrong 的條目
    （例：wrong=傷亡、correct=人員傷亡），逐字比對會對正確文字誤報，故此處排除。
    """
    if not text or not isinstance(text, str):
        return []
    out: List[Dict[str, Any]] = []
    for entry in (rules.get("template_phrases") or []):
        wrong = (entry or {}).get("wrong")
        correct = (entry or {}).get("correct", "")
        if not wrong or wrong not in text:
            continue
        if correct and wrong in correct:
            # 錯字是正確寫法的子字串 → 無法用字面比對區分，跳過不誤報
            continue
        out.append(_violation(
            RULE_TEMPLATE, "content_summary",
            f"範本用語「{wrong}」應為「{correct}」",
            rules,
        ))
    return out


def check_forbidden(
    text: str,
    context_type: Optional[str],
    rules: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """禁用詞（阻擋）——沿用 rules_library，訊息格式與階段 4 之前完全一致。"""
    out: List[Dict[str, Any]] = []
    for hit in check_forbidden_terms(text or "", context_type=context_type):
        out.append(_violation(
            RULE_FORBIDDEN, "content_summary",
            f"禁用詞「{hit['term']}」（{hit['reason']}，{hit['severity']}）",
            rules,
        ))
    return out


# ── 對外主入口 ───────────────────────────────────────────────────

def validate_chunk(
    chunk: dict,
    now: datetime,
    rules: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """對單筆 evidence chunk 跑完整套格式規則，回傳違規清單（含 rule_id / blocking）。"""
    rules = rules if rules is not None else load_format_rules()
    if not isinstance(chunk, dict):
        return [_violation(
            RULE_SCHEMA, "",
            f"chunk 型別錯誤（期望 dict，實得 {type(chunk).__name__}）",
            rules,
        )]

    summary = chunk.get("content_summary")
    summary_text = summary if isinstance(summary, str) else ""
    context_type = chunk.get("context_type")

    violations: List[Dict[str, Any]] = []
    violations += check_required(chunk, rules)
    violations += check_types(chunk, rules)
    violations += check_enums(chunk, rules)
    violations += check_datetimes(chunk, now, rules)
    violations += check_schema(chunk, rules)
    violations += check_units(summary_text, rules)
    violations += check_template_phrases(summary_text, rules)
    violations += check_forbidden(summary_text, context_type, rules)
    return violations
