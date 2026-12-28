"""
D State Vector 抽取 + degradation 預處理（audit §3.3 — 從 a4_context_manager 抽出）。

對應原 backend/agents/a4_context_manager.py 內：
- _aggregate_evidence_fields
- _aggregate_previous_fields
- _compute_previous_delta_hours
- _extract_d_state
- _run_degradation_check

抽出原因：a4 主節點過大（507 行）；這層屬「資料聚合 / D state 計算」服務，
無 LangGraph 依賴，可單獨測試 / 重用。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from backend.graph.state import DStateVector
from backend.services.degradation import (
    FIELD_TIERS,
    build_degraded_payload,
)
from backend.utils.time_utils import now_taipei, to_iso8601

logger = logging.getLogger(__name__)

DEFAULT_PREVIOUS_DELTA_HOURS = 3.0  # F7 fallback


def aggregate_evidence_fields(raw_evidence: list) -> dict:
    """從 raw_evidence 聚合出 degradation FIELD_TIERS 內的欄位值。

    多筆同欄位：取第一個非空值（簡化；未來可改為 obs_time 最新）。
    """
    aggregate: dict = {name: None for name in FIELD_TIERS}
    for ev in raw_evidence or []:
        content = ev.get("content") or {}
        for name in FIELD_TIERS:
            if (aggregate[name] in (None, "", [], {})
                    and content.get(name) not in (None, "", [], {})):
                aggregate[name] = content[name]
    return aggregate


def aggregate_previous_fields(previous_d_state: Optional[dict]) -> dict:
    """從 previous_d_state 抽出可作 degradation reuse 來源的欄位。"""
    if not previous_d_state:
        return {}
    out: dict = {}
    if previous_d_state.get("evacuation") is not None:
        out["evacuation_count"] = previous_d_state["evacuation"]
    return out


def compute_previous_delta_hours(
    raw_evidence: list,
    previous_d_state: Optional[dict],
    default: float = DEFAULT_PREVIOUS_DELTA_HOURS,
) -> float:
    """F7：從 raw_evidence 最新 observation_time 與 previous timestamp 算時差。

    無法可靠計算時回 default（3h）。
    """
    if not previous_d_state:
        return default
    prev_ts = previous_d_state.get("timestamp")
    if not prev_ts:
        return default

    obs_times = [
        ev.get("observation_time")
        for ev in (raw_evidence or [])
        if ev.get("observation_time")
    ]
    if not obs_times:
        return default

    try:
        prev_dt = datetime.fromisoformat(prev_ts)
        curr_dt = max(datetime.fromisoformat(t) for t in obs_times)
    except (ValueError, TypeError):
        return default

    delta = (curr_dt - prev_dt).total_seconds() / 3600.0
    if delta <= 0:
        return default
    return round(delta, 1)


def extract_d_state(raw_evidence: list) -> DStateVector:
    """從 raw_evidence 提取各鄉鎮最新雨量/風速，組成 D State Vector。

    同一鄉鎮/測站以 observation_time 最新的那筆為準。
    """
    rainfall: dict = {}
    wind_speed: dict = {}
    latest_obs: dict = {}

    for ev in raw_evidence:
        if ev.get("source_type") != "CWA_API":
            continue

        content = ev.get("content") or {}
        obs_time_str = ev.get("observation_time", "")
        township = content.get("township")
        station_id = content.get("station_id")

        if township and content.get("rainfall_10min") is not None:
            if township not in latest_obs or obs_time_str > latest_obs[township]:
                rainfall[township] = float(content["rainfall_10min"])
                latest_obs[township] = obs_time_str

        if station_id and content.get("wind_speed") is not None:
            ws_key = f"ws_{station_id}"
            if ws_key not in latest_obs or obs_time_str > latest_obs[ws_key]:
                wind_speed[station_id] = float(content["wind_speed"])
                latest_obs[ws_key] = obs_time_str

    return {
        "rainfall": rainfall,
        "wind_speed": wind_speed,
        "power_outage": 0,
        "evacuation": 0,
        "traffic_blocks": [],
        "timestamp": to_iso8601(now_taipei()),
    }


def run_degradation_check(
    raw_evidence: list,
    previous_d_state: Optional[dict],
    report_seq: Optional[int] = None,
) -> dict:
    """執行第二路徑降級檢查並回傳 DegradationReport.as_dict()。

    F6: report_seq 提供時，早期報（seq ≤ 3）CRITICAL 缺漏視為合理。
    F7: previous_delta_hours 由 evidence obs_time 動態算出。
    """
    current = aggregate_evidence_fields(raw_evidence)
    previous = aggregate_previous_fields(previous_d_state)
    delta_hours = compute_previous_delta_hours(raw_evidence, previous_d_state)
    _, report = build_degraded_payload(
        current,
        previous,
        previous_delta_hours=delta_hours,
        report_seq=report_seq,
    )
    return report.as_dict()
