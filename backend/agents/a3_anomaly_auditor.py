"""
A3 Anomaly Auditor — 異常審核 Agent
依據：docs/architecture/agent_specs.md
BDD：features/a3_anomaly_auditor.feature

職責：
1. 驗證 A1/A2 輸出的每筆 EvidenceMetadata 格式（E002）
2. 檢查時間排序異常（E003）
3. 檢查物理極限違反（E005）
4. raw_evidence 為空時觸發 E001
5. Sliding Window 斜率監控：Δ rainfall / Δ time > 50mm/hr → E005
6. 跨報比對（DEVLOG-056）：累計欄位倒退 → E009；觀測時間倒流 → E010
7. 若任何 P1/P2 異常存在，設定 hard_gate_triggered = True
"""

import logging
import re
from datetime import datetime
from typing import List, Optional

from backend.graph.state import EOCState
from backend.isa.primitives import (
    check_rainfall_physical_limit,
    create_error,
    should_trigger_hard_gate,
)
from backend.services.cross_report_checks import run_cross_report_checks
from backend.utils.time_utils import ensure_taipei
from backend.services.logic_checks import run_logic_checks
from backend.services.rules_library import (
    apply_stt_corrections,
    check_forbidden_terms,
)

logger = logging.getLogger(__name__)

# Evidence ID 格式：EVD-YYYYMMDD-SOURCE-NNN
_EVIDENCE_ID_PATTERN = re.compile(r"^EVD-\d{8}-[A-Z]+-\d{3}$")
# SHA-256：64 位十六進位（大小寫均可）
_SHA256_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")


# ── 輔助驗證函式（Layer 3 私有邏輯）───────────────────────────────

def _validate_evidence_id(evidence_id: str) -> bool:
    """
    驗證 evidence_id 格式是否符合 EVD-YYYYMMDD-SOURCE-NNN。
    回傳 True 表示格式正確。
    """
    return bool(_EVIDENCE_ID_PATTERN.match(evidence_id))


def _validate_sha256(sha256_hash: str) -> bool:
    """
    驗證 sha256_hash 是否為 64 位合法 hex 字串。
    回傳 True 表示格式正確。
    """
    return bool(_SHA256_PATTERN.match(sha256_hash))


def _check_time_order_anomaly(evidence: dict) -> Optional[str]:
    """E003 檢查：observation_time 是否晚於 collection_time。

    回傳 `None`＝正常；回傳字串＝異常說明（直接拿來當 E003 的描述）。

    ## 為什麼不是單純的 `obs > col`（2026-09-16 正式資料實跑後修正）

    看板來的 `observation_time` 常常**不帶時區**（`2026-09-16T10:34:30`），
    而 `collection_time` 是系統寫的、**帶 +08:00**。Python 不允許 naive 與
    aware 的 datetime 相比，會丟 `TypeError`——原本的
    `except (KeyError, ValueError, TypeError): return True` 把它接住，
    再依「保守策略」一律判為異常。

    後果有兩層，第二層更糟：

    1. 每一次正式資料產報都固定吃好幾個 P2，全部是假警報。
    2. 訊息印的是「observation_time > collection_time」，但那兩個時間
       **從來沒有被比較過**——訊息在描述一件沒發生的事。實測
       observation_time 10:34:30 明明早於 collection_time 10:50:02，
       畫面上仍然寫著「>」。

    既有的四個測試兩邊都帶時區，所以一路沒抓到。

    修法：不帶時區的一律視為台北時間（看板與 CWA 給的就是本地時間），
    補齊後再比。真正解析不出來的仍視為異常，但訊息改成講「解析失敗」，
    不再冒充成排序問題。
    """
    raw_obs = evidence.get("observation_time")
    raw_col = evidence.get("collection_time")
    try:
        obs = ensure_taipei(datetime.fromisoformat(raw_obs))
        col = ensure_taipei(datetime.fromisoformat(raw_col))
    except (TypeError, ValueError):
        return (
            f"時間欄位無法解析，保守視為異常："
            f"observation_time({raw_obs!r})／collection_time({raw_col!r})"
        )
    if obs > col:
        return (
            f"時間排序異常：observation_time({raw_obs}) "
            f"> collection_time({raw_col})"
        )
    return None


def _check_rainfall_limit(evidence: dict) -> bool:
    """
    E005 檢查：content 中的 rainfall_10min 是否超過物理極限（300mm/10min）。
    回傳 True 表示超標。
    無 rainfall_10min 欄位或 content 為 None 時回傳 False。
    """
    content = evidence.get("content") or {}
    rainfall = content.get("rainfall_10min")
    if rainfall is None:
        return False
    return check_rainfall_physical_limit(float(rainfall))


def _check_sliding_window_slope(
    raw_evidence: list,
    previous_d_state: Optional[dict],
    threshold_mm_per_hr: float = 50.0,
) -> List[dict]:
    """
    Sliding Window 歷史斜率監控
    比對當前 raw_evidence 的雨量與前一報次 D State Vector，
    若上升速率 > threshold_mm_per_hr 觸發 E005（P1）。

    跳過條件：
    - previous_d_state 為 None（第一次執行）
    - township 不在 previous_d_state.rainfall
    - 時間差 ≤ 0（避免除以零）
    - content 缺少 township 或 rainfall_10min
    """
    if not previous_d_state:
        return []

    prev_rainfall: dict = previous_d_state.get("rainfall") or {}
    prev_timestamp_str: str = previous_d_state.get("timestamp", "")

    if not prev_rainfall or not prev_timestamp_str:
        return []

    try:
        prev_time = datetime.fromisoformat(prev_timestamp_str)
    except (ValueError, TypeError):
        return []

    errors = []

    for ev in raw_evidence:
        content = ev.get("content") or {}
        township = content.get("township")
        rainfall_10min = content.get("rainfall_10min")

        if township is None or rainfall_10min is None:
            continue
        if township not in prev_rainfall:
            continue

        try:
            obs_time = datetime.fromisoformat(ev["observation_time"])
        except (KeyError, ValueError, TypeError):
            continue

        delta_time_hr = (obs_time - prev_time).total_seconds() / 3600
        if delta_time_hr <= 0:
            continue

        slope = (float(rainfall_10min) - float(prev_rainfall[township])) / delta_time_hr

        if slope > threshold_mm_per_hr:
            errors.append(create_error(
                "E005", "P1",
                f"Sliding Window 斜率異常：{township} 雨量上升速率 "
                f"{slope:.1f}mm/hr > {threshold_mm_per_hr}mm/hr 閾值"
            ))

    return errors


def _check_rules_violations(evidence: dict) -> List[dict]:
    """
    E006 規則庫違規檢查：對 content_summary 跑禁用詞與 STT 錯詞偵測。
    - 禁用詞命中 → P2（會觸發 Hard Gate）
    - STT 錯詞命中 → P3 informational（記錄但不擋）
    """
    errors = []
    summary = evidence.get("content_summary", "") or ""
    evidence_id = evidence.get("evidence_id", "?")
    context_type = evidence.get("context_type")  # F1: 會議紀錄等寬鬆語境

    for hit in check_forbidden_terms(summary, context_type=context_type):
        errors.append(create_error(
            "E006", "P2",
            f"規則庫禁用詞命中：{evidence_id} 出現「{hit['term']}」（{hit['reason']}）"
        ))

    _, applied = apply_stt_corrections(summary)
    for fix in applied:
        errors.append(create_error(
            "E006", "P3",
            f"STT 疑似錯字：{evidence_id} 「{fix['wrong']}」應為「{fix['correct']}」"
        ))

    return errors


def _audit_single_evidence(evidence: dict) -> List[dict]:
    """
    審核單筆 EvidenceMetadata，回傳此筆觸發的 ActiveError 清單。
    可能包含 E002、E003、E005、E006（可同時觸發）。
    """
    errors = []

    # E002a：evidence_id 格式驗證
    if not _validate_evidence_id(evidence.get("evidence_id", "")):
        errors.append(create_error(
            "E002", "P2",
            f"evidence_id 格式不符規範：{evidence.get('evidence_id', '(missing)')}"
        ))

    # E002b：sha256_hash 格式驗證
    if not _validate_sha256(evidence.get("sha256_hash", "")):
        errors.append(create_error(
            "E002", "P2",
            f"sha256_hash 格式不符規範（應為 64 位 hex）：{str(evidence.get('sha256_hash', ''))[:16]}..."
        ))

    # E003：時間排序異常。描述由檢查本身產生——它才知道是「順序不對」還是「解析失敗」。
    time_anomaly = _check_time_order_anomaly(evidence)
    if time_anomaly:
        errors.append(create_error("E003", "P2", time_anomaly))

    # E005：物理極限違反（雨量）
    if _check_rainfall_limit(evidence):
        content = evidence.get("content") or {}
        rainfall = content.get("rainfall_10min", "?")
        errors.append(create_error(
            "E005", "P1",
            f"10分鐘雨量超過物理極限（{rainfall} mm > 300 mm）：{evidence.get('evidence_id', '?')}"
        ))

    # E006：規則庫違規（禁用詞 / STT 錯字偵測）
    errors.extend(_check_rules_violations(evidence))

    return errors


# ── LangGraph Node ─────────────────────────────────────────────

def a3_anomaly_auditor(state: EOCState) -> dict:
    """
    A3 Anomaly Auditor LangGraph Node

    輸入：
        - state["raw_evidence"]（A1/A2 輸出）
        - state["previous_d_state"]（上一報次 D State Vector，可為 None）
    輸出：
        - active_errors: 本次審核發現的所有異常
        - hard_gate_triggered: True 若有 P1/P2 未排除的異常
    """
    raw_evidence: list = state.get("raw_evidence", [])
    existing_errors: list = state.get("active_errors", [])
    previous_d_state: Optional[dict] = state.get("previous_d_state")

    new_errors = []
    cross_skips: list = []

    # E001：raw_evidence 為空 → 採集層整體失敗
    if not raw_evidence:
        logger.error("[A3] raw_evidence 為空，觸發 E001")
        new_errors.append(create_error(
            "E001", "P1",
            "raw_evidence 為空：A1/A2 資料採集層未能取得任何資料，可能因連線失敗"
        ))
    else:
        # 逐筆格式審核（E002 / E003 / E005 物理極限）
        for ev in raw_evidence:
            ev_errors = _audit_single_evidence(ev)
            if ev_errors:
                logger.warning(
                    f"[A3] {ev.get('evidence_id', '?')} 發現 {len(ev_errors)} 個異常：{[e['code'] for e in ev_errors]}"
                )
            new_errors.extend(ev_errors)

        # Sliding Window 斜率監控（E005 速率超標）
        slope_errors = _check_sliding_window_slope(raw_evidence, previous_d_state)
        if slope_errors:
            logger.warning(f"[A3] Sliding Window 偵測到 {len(slope_errors)} 個斜率異常")
        new_errors.extend(slope_errors)

        # 跨報比對（第三道固定規則，DEVLOG-056 → 階段 4 DEVLOG-060 強化）
        # X1 累計倒退 → E009；X2 時間倒流 → E010。
        # 第一報／事件切換／合法歸零／資料訂正四種合法情境由 run_cross_report_checks
        # 明確處理，且每次「因故沒比」都回一筆可稽核的 skip 記錄。
        cross_result = run_cross_report_checks(state, raw_evidence, previous_d_state)
        cross_errors = cross_result["errors"]
        cross_skips = cross_result["skips"]
        if cross_errors:
            logger.warning(f"[A3] 跨報比對偵測到 {len(cross_errors)} 個異常")
        if cross_skips:
            logger.info(
                f"[A3] 跨報比對有 {len(cross_skips)} 項未比對："
                + "、".join(sorted({sk['reason'] for sk in cross_skips}))
            )
        new_errors.extend(cross_errors)

    # 邏輯自洽檢查（第二道固定規則，DEVLOG-060）：非法負值／超出合理範圍／
    # 合計≠分項／關鍵欄位缺漏／已知單位與範本用語錯誤 → E013／E014。
    # 刻意放在 raw_evidence 判斷之外：看板結構表與 evidence 是兩個獨立來源，
    # evidence 為空不代表結構表沒東西可驗。每條規則的 pass/fail/skip 全數留存。
    logic_errors, logic_results = run_logic_checks(state, raw_evidence)
    if logic_errors:
        logger.warning(
            f"[A3] 邏輯自洽檢查命中 {len(logic_errors)} 條："
            + "、".join(sorted({e["code"] for e in logic_errors}))
        )
    new_errors.extend(logic_errors)

    # Hard Gate 判斷：合併現有（upstream）+ 本次新增，一起評估
    all_errors = existing_errors + new_errors
    hard_gate = should_trigger_hard_gate(all_errors)

    logger.info(
        f"[A3] 審核完成：{len(raw_evidence)} 筆 Evidence，"
        f"新增 {len(new_errors)} 個異常，"
        f"hard_gate={'True' if hard_gate else 'False'}"
    )

    # 只回傳本次新增的錯誤；upstream 錯誤由 Annotated[list, operator.add] reducer 自動保留
    return {
        "active_errors": new_errors,
        "hard_gate_triggered": hard_gate,
        # DEVLOG-060：固定規則的完整結果（含 skip 理由），供帳本與 A6 稽核
        "logic_check_results": logic_results,
        "cross_report_skips": cross_skips,
    }
