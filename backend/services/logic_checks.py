"""邏輯自洽檢查（第二道固定規則，全程不依賴 AI）— 階段 4 / DEVLOG-060。

`agent_rules.yaml` 的 `logic_constraints:` 從民國 115 年起就只有 id / name / severity
三個欄位、**沒有任何 Python 讀取者**（差距表 C13 已記載）。本模組把它變成可執行規則：
YAML 每條加上 `check:`（對應本檔 `CHECK_REGISTRY` 的一個函式）與 `params:`，A3 逐條跑。

覆蓋的五類資料異常（對應本階段需求 B）：

| 需求            | 規則                                  |
|-----------------|---------------------------------------|
| 非法負值        | LC006                                 |
| 明顯超出合理範圍 | LC003（雨量時距單調性）＋既有 E005     |
| 總數與分項不一致 | LC007（收容合計＝男＋女）、LC010（累計≥實際）|
| 關鍵欄位缺漏    | LC008                                 |
| 已知單位／模板錯誤 | LC009 → E014                         |

三條原有 YAML 條目（LC001 傷亡≤受影響人數、LC002 撤離≤行政區人口、LC005 CWA/TTFD 差距）
**所需的基準資料本系統目前並不具備**，一律回 `skip` 並附理由，
不假裝有在檢查——這也是本模組的核心原則：

> **skip 一律帶理由並落進 `state["logic_check_results"]`，不做「靜靜不跑」。**

嚴重度：`fail` 時依 YAML 的 `severity` 產生 ActiveError。P1/P2 會觸發 Hard Gate
（`should_trigger_hard_gate`），P3 只標記。預設事件碼 E013；LC009 用 E014。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.utils.public_errors import public_reason
from backend.isa.primitives import create_error
from backend.services.format_rules import load_format_rules
from backend.services.rules_library import load_rules

logger = logging.getLogger(__name__)

DEFAULT_LOGIC_CODE = "E013"
TEMPLATE_LOGIC_CODE = "E014"

STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_SKIP = "skip"

# 單筆檢查回傳：(status, findings, skip_reason)
Outcome = Tuple[str, List[str], Optional[str]]

# ── 內建規則（YAML 缺 check: 欄位時的回退定義）───────────────────────
#
# 與 agent_rules.yaml 的 logic_constraints 逐條對應。YAML 有寫 check/params 就以 YAML 為準，
# 沒寫就用這裡的預設——確保「YAML 只有 id/name/severity」的舊格式也能跑起來。

_BUILTIN_SPECS: Dict[str, Dict[str, Any]] = {
    "LC001": {"check": "not_supported", "severity": "P1",
              "reason": "需要「受影響人數」基準欄位，系統目前無此資料來源"},
    "LC002": {"check": "not_supported", "severity": "P1",
              "reason": "需要行政區總人口基準表，系統目前未匯入"},
    "LC003": {"check": "rainfall_window_monotonic", "severity": "P2"},
    "LC004": {"check": "response_level_order", "severity": "P2"},
    "LC005": {"check": "not_supported", "severity": "P1",
              "reason": "需要 CWA 與 TTFD 同測站同欄位的成對數值，正式路徑未成對取得"},
    "LC006": {"check": "non_negative", "severity": "P2"},
    "LC007": {"check": "table_sum", "severity": "P2"},
    "LC008": {"check": "required_row_fields", "severity": "P3"},
    "LC009": {"check": "template_terms", "severity": "P3", "code": TEMPLATE_LOGIC_CODE},
    "LC010": {"check": "row_field_order", "severity": "P2"},
}

# 內建的補充條目：YAML 沒有 LC006～LC010 時仍要跑（本階段新增的五條）
_EXTRA_RULE_IDS = ("LC006", "LC007", "LC008", "LC009", "LC010")

_BUILTIN_NAMES: Dict[str, str] = {
    "LC006": "數值欄位不得為負",
    "LC007": "合計欄必須等於分項加總",
    "LC008": "關鍵欄位缺漏",
    "LC009": "已知範本／單位用語錯誤",
    "LC010": "累計值不得小於本期實際值",
}


# ── 數值輔助 ─────────────────────────────────────────────────────

def to_number(value: Any) -> Optional[float]:
    """把看板字串儲存格轉成數值；空字串／非數值 → None（＝「沒填」，不是 0）。

    刻意與 `board_export._to_int`（非數值回 0）不同：本模組要能區分
    「填了 0」與「根本沒填」，否則負值檢查與合計檢查都會誤判。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _rows(state: dict, key: str) -> List[dict]:
    rows = state.get(key) if isinstance(state, dict) else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _has_any_rows(state: dict, keys: List[str]) -> bool:
    return any(_rows(state, k) for k in keys)


# ── 各檢查實作 ───────────────────────────────────────────────────

def _check_not_supported(state: dict, raw_evidence: list, params: dict) -> Outcome:
    """基準資料不存在的規則：一律 skip 並說明缺什麼，不假裝有檢查。"""
    return STATUS_SKIP, [], params.get("reason") or "所需基準資料不存在"


def _check_non_negative(state: dict, raw_evidence: list, params: dict) -> Outcome:
    """LC006 非法負值：看板結構表數值欄與 evidence content 數值欄一律不得為負。"""
    targets: List[Dict[str, Any]] = params.get("tables") or [
        {"rows": "casualty_rows", "label": "人命傷亡", "key": "鄉鎮市別",
         "fields": ["死亡", "失蹤", "受傷"]},
        {"rows": "evacuation_rows", "label": "撤離", "key": "鄉鎮市",
         "fields": ["預計撤離", "實際撤離", "累計撤離"]},
        {"rows": "shelter_rows", "label": "收容", "key": "鄉鎮市",
         "fields": ["收容男", "收容女", "收容合計"]},
    ]
    evidence_fields: List[str] = params.get("evidence_fields") or [
        "rainfall_10min", "rainfall_1hr", "rainfall_3hr", "rainfall_24hr",
        "wind_speed", "evacuation_count", "casualty_count",
    ]

    checked = False
    findings: List[str] = []

    for spec in targets:
        rows = _rows(state, spec.get("rows", ""))
        if not rows:
            continue
        checked = True
        for row in rows:
            who = str(row.get(spec.get("key", "")) or "未標示")
            for field in spec.get("fields", []):
                num = to_number(row.get(field))
                if num is not None and num < 0:
                    findings.append(
                        f"{spec.get('label')}「{who}」的「{field}」為負值（{num:g}）"
                    )

    for ev in (raw_evidence or []):
        if not isinstance(ev, dict):
            continue
        content = ev.get("content")
        if not isinstance(content, dict):
            continue
        for field in evidence_fields:
            if field not in content:
                continue
            checked = True
            num = to_number(content.get(field))
            if num is not None and num < 0:
                findings.append(
                    f"證據 {ev.get('evidence_id') or '(無 id)'} 的「{field}」為負值（{num:g}）"
                )

    if not checked:
        return STATUS_SKIP, [], "本報無可檢查的數值欄位（看板結構表與 evidence content 皆無對應鍵）"
    return (STATUS_FAIL, findings, None) if findings else (STATUS_PASS, [], None)


def _check_table_sum(state: dict, raw_evidence: list, params: dict) -> Outcome:
    """LC007 合計欄 ≠ 分項加總。

    目前唯一「合計與分項同列並存」且逐列可驗的是收容表（收容合計＝收容男＋收容女）。
    其餘章節的合計列由 composer 自行加總產生，沒有獨立的人工合計欄可對照。
    """
    specs: List[Dict[str, Any]] = params.get("sums") or [
        {"rows": "shelter_rows", "label": "收容", "key": "收容場所",
         "total": "收容合計", "parts": ["收容男", "收容女"]},
    ]
    checked = False
    findings: List[str] = []
    for spec in specs:
        rows = _rows(state, spec.get("rows", ""))
        if not rows:
            continue
        for row in rows:
            total = to_number(row.get(spec.get("total", "")))
            parts = [to_number(row.get(f)) for f in spec.get("parts", [])]
            if total is None or any(p is None for p in parts):
                continue  # 有欄位沒填 → 不是「不一致」，是缺漏（LC008 的事）
            checked = True
            part_sum = sum(p for p in parts if p is not None)
            if abs(total - part_sum) > 1e-9:
                who = str(row.get(spec.get("key", "")) or "未標示")
                detail = " + ".join(
                    f"{f}={to_number(row.get(f)):g}" for f in spec.get("parts", [])
                )
                findings.append(
                    f"{spec.get('label')}「{who}」合計不符："
                    f"{spec.get('total')}={total:g}，但分項 {detail} = {part_sum:g}"
                )
    if not checked:
        return STATUS_SKIP, [], "本報無「合計與分項同列並存」的結構表可驗算"
    return (STATUS_FAIL, findings, None) if findings else (STATUS_PASS, [], None)


def _check_row_field_order(state: dict, raw_evidence: list, params: dict) -> Outcome:
    """LC010 同列內的大小關係：累計撤離不得小於本期實際撤離。"""
    specs: List[Dict[str, Any]] = params.get("orders") or [
        {"rows": "evacuation_rows", "label": "撤離", "key": "村里",
         "greater": "累計撤離", "lesser": "實際撤離"},
    ]
    checked = False
    findings: List[str] = []
    for spec in specs:
        for row in _rows(state, spec.get("rows", "")):
            big = to_number(row.get(spec.get("greater", "")))
            small = to_number(row.get(spec.get("lesser", "")))
            if big is None or small is None:
                continue
            checked = True
            if big < small:
                who = str(row.get(spec.get("key", "")) or "未標示")
                findings.append(
                    f"{spec.get('label')}「{who}」：{spec.get('greater')}={big:g} "
                    f"小於 {spec.get('lesser')}={small:g}（累計值不可能小於本期實際值）"
                )
    if not checked:
        return STATUS_SKIP, [], "本報撤離表無「累計／實際」成對數值可比"
    return (STATUS_FAIL, findings, None) if findings else (STATUS_PASS, [], None)


def _check_rainfall_window_monotonic(state: dict, raw_evidence: list, params: dict) -> Outcome:
    """LC003 雨量時距單調性：累積時距越長，累積量不可能越少。

    這是「明顯超出合理範圍」的跨欄位版本——單點極值由既有 E005 覆蓋，
    此處抓的是 10min / 1hr / 3hr / 24hr 之間互相矛盾的組合（多半是單位或欄位填錯）。
    """
    ladder: List[str] = params.get("ladder") or [
        "rainfall_10min", "rainfall_1hr", "rainfall_3hr", "rainfall_24hr",
    ]
    tolerance = float(params.get("tolerance", 0.0))
    checked = False
    findings: List[str] = []
    for ev in (raw_evidence or []):
        if not isinstance(ev, dict):
            continue
        content = ev.get("content")
        if not isinstance(content, dict):
            continue
        values = [(name, to_number(content.get(name))) for name in ladder]
        present = [(n, v) for n, v in values if v is not None]
        if len(present) < 2:
            continue
        checked = True
        for i in range(len(present) - 1):
            short_name, short_v = present[i]
            long_name, long_v = present[i + 1]
            if long_v + tolerance < short_v:
                where = content.get("township") or content.get("station_name") or ""
                findings.append(
                    f"雨量時距矛盾{f'（{where}）' if where else ''}："
                    f"{long_name}={long_v:g} 小於 {short_name}={short_v:g}"
                    "（累積時距較長者不可能較少）"
                )
    if not checked:
        return STATUS_SKIP, [], "本報 evidence 未提供兩個以上可比的雨量時距欄位"
    return (STATUS_FAIL, findings, None) if findings else (STATUS_PASS, [], None)


def _check_response_level_order(state: dict, raw_evidence: list, params: dict) -> Outcome:
    """LC004 開設級別順序：與上一報比較，級別不得無故跳兩級。

    級別以「數字越小越嚴重」排序（一級 > 二級 > 三級）。缺本報或上一報級別 → skip。
    """
    mapping: Dict[str, int] = params.get("levels") or {
        "一級": 1, "二級": 2, "三級": 3,
        "1": 1, "2": 2, "3": 3,
    }

    def _level_of(value: Any) -> Optional[int]:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        for key, num in mapping.items():
            if key in text:
                return num
        return None

    current = _level_of(state.get("emergency_response_level"))
    previous_state = state.get("previous_d_state")
    previous = None
    if isinstance(previous_state, dict):
        previous = _level_of(previous_state.get("emergency_response_level"))
    if current is None or previous is None:
        return STATUS_SKIP, [], "本報或上一報未記錄開設級別，無從比較"
    if abs(current - previous) >= 2:
        return STATUS_FAIL, [
            f"開設級別跳階：上一報第 {previous} 級 → 本報第 {current} 級"
            "（級別調整通常逐級進行，跳階需人工確認）"
        ], None
    return STATUS_PASS, [], None


def _check_required_row_fields(state: dict, raw_evidence: list, params: dict) -> Outcome:
    """LC008 關鍵欄位缺漏：結構表有列，但識別用的關鍵欄位是空的。

    嚴重度預設 P3（標記不擋）——真實看板資料本來就常有稀疏欄位，
    擋下來會讓產報停擺（巴威實查即為「兩邊源頭皆無」的漏填案例）。
    """
    specs: List[Dict[str, Any]] = params.get("required") or [
        {"rows": "casualty_rows", "label": "人命傷亡", "fields": ["鄉鎮市別"]},
        {"rows": "evacuation_rows", "label": "撤離", "fields": ["鄉鎮市"]},
        {"rows": "shelter_rows", "label": "收容", "fields": ["鄉鎮市", "收容場所"]},
    ]
    checked = False
    findings: List[str] = []
    for spec in specs:
        rows = _rows(state, spec.get("rows", ""))
        if not rows:
            continue
        checked = True
        for idx, row in enumerate(rows, start=1):
            missing = [
                f for f in spec.get("fields", [])
                if not str(row.get(f) or "").strip()
            ]
            if missing:
                findings.append(
                    f"{spec.get('label')}第 {idx} 列缺關鍵欄位：{'、'.join(missing)}"
                )
    if not checked:
        return STATUS_SKIP, [], "本報無看板結構表可檢查關鍵欄位"
    return (STATUS_FAIL, findings, None) if findings else (STATUS_PASS, [], None)


def _check_template_terms(state: dict, raw_evidence: list, params: dict) -> Outcome:
    """LC009 已知範本／單位用語錯誤（E014，P3 標記不擋）。

    詞表與 Format Gate 共用 `format_rules` 的 `units` / `template_phrases`，
    不另建第二份詞表。Format Gate 看的是 evidence chunk，這裡看的是 raw_evidence 原文。
    """
    rules = load_format_rules()
    entries: List[Dict[str, Any]] = []
    entries += [dict(e, kind="單位") for e in (rules.get("units") or []) if isinstance(e, dict)]
    entries += [
        dict(e, kind="範本用語")
        for e in (rules.get("template_phrases") or []) if isinstance(e, dict)
    ]
    if not entries:
        return STATUS_SKIP, [], "format_rules 未設定 units／template_phrases 詞表"

    checked = False
    findings: List[str] = []
    for ev in (raw_evidence or []):
        if not isinstance(ev, dict):
            continue
        text = ev.get("content_summary")
        if not isinstance(text, str) or not text:
            continue
        checked = True
        for entry in entries:
            wrong = entry.get("wrong")
            correct = entry.get("correct", "")
            if not wrong or wrong not in text:
                continue
            if correct and wrong in correct:
                continue  # 錯字是正確寫法的子字串，字面比對無法區分 → 不誤報
            findings.append(
                f"證據 {ev.get('evidence_id') or '(無 id)'} 出現{entry.get('kind')}"
                f"「{wrong}」，應為「{correct}」"
            )
    if not checked:
        return STATUS_SKIP, [], "本報 evidence 無可檢查的文字內容"
    return (STATUS_FAIL, findings, None) if findings else (STATUS_PASS, [], None)


CHECK_REGISTRY: Dict[str, Callable[[dict, list, dict], Outcome]] = {
    "not_supported": _check_not_supported,
    "non_negative": _check_non_negative,
    "table_sum": _check_table_sum,
    "row_field_order": _check_row_field_order,
    "rainfall_window_monotonic": _check_rainfall_window_monotonic,
    "response_level_order": _check_response_level_order,
    "required_row_fields": _check_required_row_fields,
    "template_terms": _check_template_terms,
}


# ── 規則載入 ─────────────────────────────────────────────────────

def load_logic_specs() -> List[Dict[str, Any]]:
    """組出要跑的規則清單：YAML 的 logic_constraints 為主，內建定義補齊缺欄位。"""
    try:
        raw = (load_rules() or {}).get("logic_constraints") or []
    except Exception as exc:  # 防禦：設定讀取失敗不得讓 A3 崩掉
        logger.warning("[logic_checks] 讀取 logic_constraints 失敗，改用內建規則：%s", exc)
        raw = []

    specs: List[Dict[str, Any]] = []
    seen: set = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        rule_id = str(entry.get("id") or "").strip()
        if not rule_id:
            continue
        builtin = _BUILTIN_SPECS.get(rule_id, {})
        specs.append({
            "id": rule_id,
            "name": entry.get("name") or _BUILTIN_NAMES.get(rule_id, rule_id),
            "severity": entry.get("severity") or builtin.get("severity") or "P2",
            "check": entry.get("check") or builtin.get("check"),
            "params": entry.get("params") or {},
            "code": entry.get("code") or builtin.get("code") or DEFAULT_LOGIC_CODE,
            "reason": entry.get("reason") or builtin.get("reason"),
        })
        seen.add(rule_id)

    # 本階段新增、YAML 尚未列出的條目也要跑（避免設定沒更新就整批不檢查）
    for rule_id in _EXTRA_RULE_IDS:
        if rule_id in seen:
            continue
        builtin = _BUILTIN_SPECS[rule_id]
        specs.append({
            "id": rule_id,
            "name": _BUILTIN_NAMES.get(rule_id, rule_id),
            "severity": builtin.get("severity", "P2"),
            "check": builtin.get("check"),
            "params": {},
            "code": builtin.get("code") or DEFAULT_LOGIC_CODE,
            "reason": builtin.get("reason"),
        })
    return specs


# ── 對外主入口 ───────────────────────────────────────────────────

def run_logic_checks(
    state: dict,
    raw_evidence: list,
) -> Tuple[List[dict], List[dict]]:
    """跑完所有邏輯自洽規則。

    回傳 `(errors, results)`：
    - `errors`：`fail` 的規則各產一筆 ActiveError（E013／E014），交由 A3 併入 active_errors。
    - `results`：**每一條規則**的結果（含 pass 與 skip＋理由），寫進
      `state["logic_check_results"]` 供稽核——「因缺輸入而沒跑」必須是看得見的。
    """
    errors: List[dict] = []
    results: List[dict] = []

    for spec in load_logic_specs():
        rule_id = spec["id"]
        check_name = spec.get("check")
        params = spec.get("params") or {}
        if spec.get("reason") and "reason" not in params:
            params = {**params, "reason": spec["reason"]}

        fn = CHECK_REGISTRY.get(str(check_name)) if check_name else None
        if fn is None:
            results.append({
                "rule_id": rule_id, "name": spec["name"], "status": STATUS_SKIP,
                "severity": spec["severity"], "findings": [],
                "skip_reason": f"未實作的檢查型別：{check_name!r}",
            })
            continue

        try:
            status, findings, skip_reason = fn(state, raw_evidence, params)
        except Exception as exc:  # 防禦：單條規則爆掉不得中斷 A3，記為 skip
            logger.warning("[logic_checks] %s 執行失敗（skip）：%s", rule_id, exc)
            results.append({
                "rule_id": rule_id, "name": spec["name"], "status": STATUS_SKIP,
                "severity": spec["severity"], "findings": [],
                "skip_reason": public_reason(exc),
            })
            continue

        results.append({
            "rule_id": rule_id, "name": spec["name"], "status": status,
            "severity": spec["severity"], "findings": findings,
            "skip_reason": skip_reason,
        })

        if status == STATUS_FAIL and findings:
            errors.append(create_error(
                spec.get("code") or DEFAULT_LOGIC_CODE,
                spec["severity"],
                f"邏輯自洽違規（{rule_id} {spec['name']}）：" + "；".join(findings),
            ))

    return errors, results
