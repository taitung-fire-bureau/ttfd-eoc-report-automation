"""
Second-path degradation module.

When a non-critical source fails, downgrade the output instead of halting the
whole pipeline. Field tiers decide how aggressively we fall back:

- critical : cannot degrade; raise hard-gate rejection.
- important: reuse previous snapshot (T-3h), annotate reuse.
- secondary: leave blank, annotate "資料暫缺".
- derived  : drop the derived section.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional


class FieldTier(str, Enum):
    CRITICAL = "critical"
    IMPORTANT = "important"
    SECONDARY = "secondary"
    DERIVED = "derived"


FIELD_TIERS: Dict[str, FieldTier] = {
    # Critical — casualty/evacuation counts
    "casualty_count": FieldTier.CRITICAL,
    "evacuation_count": FieldTier.CRITICAL,
    "isolated_area_count": FieldTier.CRITICAL,
    # Important — primary weather observations
    # F2（2026-05-14 lifecycle test）：rainfall_10min / rainfall_1hr 為 snapshot
    # 不可延用（延用會誤導為「目前還在下這麼大」）→ 降為 SECONDARY。
    # 真正可延用的累積值改用 rainfall_cumulative_max_mm（事件至今的最大累計）。
    "rainfall_cumulative_max_mm": FieldTier.IMPORTANT,
    "wind_speed": FieldTier.IMPORTANT,
    "wind_level": FieldTier.IMPORTANT,
    # Secondary — snapshot 類 + contact/remark
    "rainfall_10min": FieldTier.SECONDARY,
    "rainfall_1hr": FieldTier.SECONDARY,
    "contact_window": FieldTier.SECONDARY,
    "remark": FieldTier.SECONDARY,
    # Derived — trends & projections
    "trend_summary": FieldTier.DERIVED,
    "forecast_next_3hr": FieldTier.DERIVED,
}

BLANK_NOTICE = "資料暫缺"
REUSE_NOTICE_FMT = "延用 T-{delta}h"


def _format_delta_hours(delta: float | int) -> str:
    """整數秀整數、小數秀一位小數，避免「T-3.0h」這種冗餘。"""
    if isinstance(delta, int) or float(delta).is_integer():
        return str(int(delta))
    return f"{float(delta):.1f}"


@dataclass
class DegradationResult:
    tier: FieldTier
    value: Any
    note: Optional[str] = None
    reused_from: Optional[str] = None
    rejected: bool = False


@dataclass
class DegradationReport:
    fallback_used: bool = False
    reject_reasons: list = field(default_factory=list)
    field_notes: Dict[str, str] = field(default_factory=dict)
    reused_fields: Dict[str, str] = field(default_factory=dict)
    dropped_fields: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "fallback_used": self.fallback_used,
            "reject_reasons": list(self.reject_reasons),
            "field_notes": dict(self.field_notes),
            "reused_fields": dict(self.reused_fields),
            "dropped_fields": list(self.dropped_fields),
        }


def tier_for(field_name: str) -> FieldTier:
    return FIELD_TIERS.get(field_name, FieldTier.SECONDARY)


def degrade_field(
    field_name: str,
    current_value: Any,
    previous_value: Any = None,
    previous_delta_hours: float | int = 3,
) -> DegradationResult:
    """Apply tier-based fallback to a single field.

    F7（2026-05-15）：`previous_delta_hours` 改為 float — 由呼叫端從
    evidence observation_time diff 動態算出（A4 透過 `_compute_previous_delta_hours`），
    讓「延用 T-{delta}h」反映真實時差而非硬編碼。
    """
    tier = tier_for(field_name)

    if current_value not in (None, "", [], {}):
        return DegradationResult(tier=tier, value=current_value)

    if tier is FieldTier.CRITICAL:
        return DegradationResult(
            tier=tier,
            value=None,
            rejected=True,
            note=f"關鍵欄位 {field_name} 缺漏，需 Hard Gate 人工補件",
        )

    if tier is FieldTier.IMPORTANT:
        if previous_value not in (None, "", [], {}):
            delta_label = _format_delta_hours(previous_delta_hours)
            return DegradationResult(
                tier=tier,
                value=previous_value,
                note=REUSE_NOTICE_FMT.format(delta=delta_label),
                reused_from=f"T-{delta_label}h",
            )
        return DegradationResult(tier=tier, value=None, note=BLANK_NOTICE)

    if tier is FieldTier.SECONDARY:
        return DegradationResult(tier=tier, value=None, note=BLANK_NOTICE)

    # DERIVED
    return DegradationResult(tier=tier, value=None, note="衍生欄位不足，暫不產出")


EARLY_REPORT_SEQ_THRESHOLD = 3


# D3 (2026-05-15)：dict-valued IMPORTANT fields 的 per-key reuse 對象。
# 注意：rainfall（by-township）為 snapshot 資料，F2 已將其 SECONDARY，
# 不在此清單中（不可延用，否則會誤導為「目前還在下這麼大」）。
BY_KEY_REUSE_FIELDS: tuple[str, ...] = ("wind_speed",)


def degrade_by_key(
    current_map: Optional[Dict[str, Any]],
    previous_map: Optional[Dict[str, Any]],
    previous_delta_hours: float | int = 3,
) -> tuple[Dict[str, Any], Dict[str, str]]:
    """對 dict-valued IMPORTANT 欄位做 per-key 延用。

    用例：8 個測站該回報 wind_speed，但其中 1 個測站本次傳輸失敗。
    若 previous_d_state 仍有該測站的歷史值 → 該 key 用 previous 補上，
    註記 T-Nh；其他測站維持本次 current。

    Args:
        current_map: 本次 d_state 中該欄位的 per-key dict（e.g. {station_id: wind_speed}）
        previous_map: 上一次 d_state 中相同欄位
        previous_delta_hours: 由 A4._compute_previous_delta_hours 算出的實際時差

    Returns:
        (merged_dict, reused_keys)
        - merged_dict：current 加 previous 填補後的完整 dict
        - reused_keys：{key: "T-Nh"} 記載哪些 key 由 previous 補上
    """
    merged = dict(current_map or {})
    reused: Dict[str, str] = {}
    if not previous_map:
        return merged, reused

    delta_label = _format_delta_hours(previous_delta_hours)
    for key, prev_value in previous_map.items():
        is_blank = key not in merged or merged[key] in (None, "", [], {})
        if is_blank and prev_value not in (None, "", [], {}):
            merged[key] = prev_value
            reused[key] = f"T-{delta_label}h"
    return merged, reused


def build_degraded_payload(
    current: Dict[str, Any],
    previous: Optional[Dict[str, Any]] = None,
    previous_delta_hours: float | int = 3,
    report_seq: Optional[int] = None,
    early_seq_threshold: int = EARLY_REPORT_SEQ_THRESHOLD,
) -> tuple[Dict[str, Any], DegradationReport]:
    """Apply degradation to all known fields. Returns (payload, report).

    F6（2026-05-14 lifecycle test）：當 `report_seq` 提供且 ≤ `early_seq_threshold`
    時，CRITICAL 欄位缺漏視為「早期報合理缺漏」（撤離尚未啟動、初次開設應變中心等），
    不寫入 reject_reasons，改寫 field_notes 與 fallback_used 標註。
    """
    previous = previous or {}
    report = DegradationReport()
    payload: Dict[str, Any] = dict(current) if current else {}
    is_early_report = (
        report_seq is not None and report_seq <= early_seq_threshold
    )

    for name, tier in FIELD_TIERS.items():
        result = degrade_field(
            name,
            current.get(name) if current else None,
            previous.get(name),
            previous_delta_hours=previous_delta_hours,
        )
        if result.rejected:
            if is_early_report:
                # F6: 早期報的 CRITICAL 缺漏轉為合理缺漏，不阻斷
                report.field_notes[name] = (
                    f"早期報合理缺漏（seq={report_seq} ≤ {early_seq_threshold}）"
                )
                report.fallback_used = True
                payload[name] = None
                continue
            report.reject_reasons.append(result.note or name)
            continue

        if tier is FieldTier.DERIVED and result.value in (None, "", [], {}):
            report.dropped_fields.append(name)
            payload.pop(name, None)
            report.fallback_used = True
            continue

        payload[name] = result.value
        if result.reused_from:
            report.reused_fields[name] = result.reused_from
            report.fallback_used = True
        if result.note and result.value in (None, "", [], {}):
            report.field_notes[name] = result.note
            report.fallback_used = True

    return payload, report
