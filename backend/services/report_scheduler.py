"""
Report scheduling and termination policy service.

Design: 自動生成頻率與終止邏輯。
詳見 docs/technical/auto_generation_policy.md。

This module is a pure-function service. It does NOT run as a LangGraph node;
產報觸發來自外部 scheduler (cron / dashboard) — 此模組只回答三個問題：

1. `decide_next_schedule(level, last_report_at)` — 下次該何時產報？
2. `evaluate_termination(snapshot)` — 是否建議結報？
3. `build_status_brief(snapshot)` — 給承辦人的狀態簡報。

關鍵原則：
- 應變等級「一級開設」3 hr 一報；「二級開設」6 hr 一報；「已撤除」不再產
- 結報決策始終需要人工確認（系統「建議」而非「自動執行」）
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Optional

# audit §3.9：TZ_TAIPEI 改用集中模組
from backend.utils.time_utils import TZ_TAIPEI


class ResponseLevel(str, Enum):
    """應變中心開設等級。

    值對齊消防署慣例字串，方便存進 state.emergency_response_level（TypedDict 採 str）。
    """
    LEVEL_1 = "level_1"      # 一級開設 — 重大災害
    LEVEL_2 = "level_2"      # 二級開設 — 一般災害
    STANDDOWN = "standdown"  # 已撤除應變中心


# 應變等級 → 預設產報間隔（小時）。STANDDOWN = None 表示不再產報。
DEFAULT_INTERVAL_HOURS: dict[ResponseLevel, Optional[int]] = {
    ResponseLevel.LEVEL_1: 3,
    ResponseLevel.LEVEL_2: 6,
    ResponseLevel.STANDDOWN: None,
}

# 未指定 level 時採保守預設（與二級相同 — 寧可少報也不浪費）
DEFAULT_INTERVAL_WHEN_UNKNOWN_HOURS = 6

# 結報建議的判斷門檻
NO_CHANGE_HOURS_FOR_TERMINATION = 12      # 連續 N 小時 diff_log 無新項目
RAINFALL_DECLINE_HOURS = 6                # 雨量峰值已過 N 小時下行
EVACUATION_DECLINE_RATIO = 0.5            # 撤離 occupancy 從 peak 下降 ≥ 50%


# ── 資料結構 ────────────────────────────────────────────────


@dataclass
class ScheduleDecision:
    """下次產報決策。"""
    should_generate: bool
    next_report_at: Optional[datetime]
    interval_hours: Optional[int]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "should_generate": self.should_generate,
            "next_report_at": (
                self.next_report_at.isoformat() if self.next_report_at else None
            ),
            "interval_hours": self.interval_hours,
            "reason": self.reason,
        }


@dataclass
class TerminationSignal:
    """結報建議信號。"""
    should_terminate: bool
    confidence: float                       # 0.0 – 1.0
    triggers: list[str] = field(default_factory=list)
    requires_human_confirm: bool = True     # 從架構上 always True

    def to_dict(self) -> dict[str, Any]:
        return {
            "should_terminate": self.should_terminate,
            "confidence": self.confidence,
            "triggers": list(self.triggers),
            "requires_human_confirm": self.requires_human_confirm,
        }


@dataclass
class StatusBrief:
    """狀態簡報 — 輔助承辦人決策。"""
    response_level: Optional[str]
    last_report_at: Optional[datetime]
    next_report_at: Optional[datetime]
    elapsed_minutes_since_last: Optional[int]
    suggested_action: str  # "繼續自動產報" | "建議考慮結報" | "已撤除，停止產報" | "等待首報"
    rationale: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "response_level": self.response_level,
            "last_report_at": (
                self.last_report_at.isoformat() if self.last_report_at else None
            ),
            "next_report_at": (
                self.next_report_at.isoformat() if self.next_report_at else None
            ),
            "elapsed_minutes_since_last": self.elapsed_minutes_since_last,
            "suggested_action": self.suggested_action,
            "rationale": list(self.rationale),
        }


# ── 工具函式 ────────────────────────────────────────────────


def _coerce_level(level: Optional[str | ResponseLevel]) -> Optional[ResponseLevel]:
    """允許傳 str 或 enum，未知值回 None（呼叫者採保守預設）。"""
    if level is None:
        return None
    if isinstance(level, ResponseLevel):
        return level
    try:
        return ResponseLevel(level)
    except ValueError:
        return None


def interval_hours_for(level: Optional[str | ResponseLevel]) -> Optional[int]:
    """單純查表。STANDDOWN → None；未知 → 保守預設 6 hr。"""
    coerced = _coerce_level(level)
    if coerced is None:
        return DEFAULT_INTERVAL_WHEN_UNKNOWN_HOURS
    return DEFAULT_INTERVAL_HOURS[coerced]


def _now(now: Optional[datetime] = None) -> datetime:
    return now if now is not None else datetime.now(TZ_TAIPEI)


# ── 核心 API ────────────────────────────────────────────────


def decide_next_schedule(
    level: Optional[str | ResponseLevel],
    last_report_at: Optional[datetime] = None,
    now: Optional[datetime] = None,
) -> ScheduleDecision:
    """
    依應變等級 + 上一份報告時間，決定下次產報排程。

    Rules:
    - STANDDOWN → should_generate=False, next_report_at=None
    - 未開設過第一報 (last_report_at is None) → should_generate=True, next_report_at=now
    - 一般情況 → next_report_at = last_report_at + interval_hours
                 should_generate = (now >= next_report_at)
    """
    coerced = _coerce_level(level)

    if coerced is ResponseLevel.STANDDOWN:
        return ScheduleDecision(
            should_generate=False,
            next_report_at=None,
            interval_hours=None,
            reason="應變中心已撤除，停止自動產報",
        )

    interval = interval_hours_for(coerced)
    assert interval is not None  # 已先排除 STANDDOWN

    current_time = _now(now)

    if last_report_at is None:
        return ScheduleDecision(
            should_generate=True,
            next_report_at=current_time,
            interval_hours=interval,
            reason=f"尚無首報，立即產出（等級 {coerced.value if coerced else 'unknown'}，間隔 {interval}h）",
        )

    next_at = last_report_at + timedelta(hours=interval)
    should = current_time >= next_at
    reason = (
        f"已達 {interval}h 間隔，建議產報"
        if should
        else f"距上一報未滿 {interval}h（last={last_report_at.isoformat()}），暫不產報"
    )
    return ScheduleDecision(
        should_generate=should,
        next_report_at=next_at,
        interval_hours=interval,
        reason=reason,
    )


def evaluate_termination(
    level: Optional[str | ResponseLevel] = None,
    diff_log_recent_count: Optional[int] = None,
    hours_since_last_diff: Optional[float] = None,
    rainfall_decline_hours: Optional[float] = None,
    evacuation_peak: Optional[int] = None,
    evacuation_current: Optional[int] = None,
) -> TerminationSignal:
    """
    結報建議 — 從多個信號加總出 confidence。

    信號（每觸發一條 confidence + 0.25，上限 1.0）：
    - 等級 = STANDDOWN（最強信號，confidence 直接 1.0）
    - 連續 NO_CHANGE_HOURS_FOR_TERMINATION 小時無 diff_log 新項
    - 雨量峰值已過 RAINFALL_DECLINE_HOURS 小時下行
    - 撤離 occupancy 從 peak 下降 ≥ EVACUATION_DECLINE_RATIO

    confidence ≥ 0.5 → should_terminate=True
    從架構上 requires_human_confirm 始終 True（人工才能簽結報）。
    """
    triggers: list[str] = []
    confidence = 0.0

    coerced = _coerce_level(level)
    if coerced is ResponseLevel.STANDDOWN:
        return TerminationSignal(
            should_terminate=True,
            confidence=1.0,
            triggers=["應變等級已撤除"],
            requires_human_confirm=True,
        )

    if hours_since_last_diff is not None and hours_since_last_diff >= NO_CHANGE_HOURS_FOR_TERMINATION:
        triggers.append(
            f"連續 {hours_since_last_diff:.0f}h 無 diff_log 新項 ≥ {NO_CHANGE_HOURS_FOR_TERMINATION}h"
        )
        confidence += 0.25

    if rainfall_decline_hours is not None and rainfall_decline_hours >= RAINFALL_DECLINE_HOURS:
        triggers.append(
            f"雨量峰值已過 {rainfall_decline_hours:.0f}h 下行 ≥ {RAINFALL_DECLINE_HOURS}h"
        )
        confidence += 0.25

    if (
        evacuation_peak is not None
        and evacuation_current is not None
        and evacuation_peak > 0
    ):
        decline_ratio = 1.0 - (evacuation_current / evacuation_peak)
        if decline_ratio >= EVACUATION_DECLINE_RATIO:
            triggers.append(
                f"撤離 occupancy 從 {evacuation_peak} 降至 {evacuation_current}（-{decline_ratio*100:.0f}%）"
            )
            confidence += 0.25

    # diff_log_recent_count == 0 為弱信號，補一筆但 confidence 不疊太多
    if diff_log_recent_count == 0 and triggers:
        triggers.append("最近一報 diff_log 為空")
        confidence += 0.10

    confidence = min(confidence, 1.0)
    should = confidence >= 0.5

    return TerminationSignal(
        should_terminate=should,
        confidence=round(confidence, 2),
        triggers=triggers,
        requires_human_confirm=True,
    )


def build_status_brief(
    level: Optional[str | ResponseLevel],
    last_report_at: Optional[datetime] = None,
    termination_signal: Optional[TerminationSignal] = None,
    now: Optional[datetime] = None,
) -> StatusBrief:
    """
    狀態簡報 — 給承辦人在 dashboard 上看的「現在該不該繼續產報」摘要。

    結合 decide_next_schedule + evaluate_termination 的結論，給出建議動作。
    """
    coerced = _coerce_level(level)
    current_time = _now(now)
    schedule = decide_next_schedule(level, last_report_at, current_time)
    rationale: list[str] = []

    if coerced is ResponseLevel.STANDDOWN:
        return StatusBrief(
            response_level=ResponseLevel.STANDDOWN.value,
            last_report_at=last_report_at,
            next_report_at=None,
            elapsed_minutes_since_last=(
                int((current_time - last_report_at).total_seconds() / 60)
                if last_report_at
                else None
            ),
            suggested_action="已撤除，停止產報",
            rationale=["應變中心已撤除應變等級為 STANDDOWN"],
        )

    if last_report_at is None:
        return StatusBrief(
            response_level=coerced.value if coerced else None,
            last_report_at=None,
            next_report_at=schedule.next_report_at,
            elapsed_minutes_since_last=None,
            suggested_action="等待首報",
            rationale=[schedule.reason],
        )

    elapsed = current_time - last_report_at
    elapsed_minutes = int(elapsed.total_seconds() / 60)
    rationale.append(schedule.reason)

    if termination_signal and termination_signal.should_terminate:
        action = "建議考慮結報"
        rationale.append(
            f"結報信號 confidence={termination_signal.confidence}："
            + "、".join(termination_signal.triggers)
        )
        rationale.append("⚠️ 結報需人工確認 — 請承辦人複核後決定")
    elif schedule.should_generate:
        action = "繼續自動產報"
    else:
        action = "尚未到下次產報時間"

    return StatusBrief(
        response_level=coerced.value if coerced else None,
        last_report_at=last_report_at,
        next_report_at=schedule.next_report_at,
        elapsed_minutes_since_last=elapsed_minutes,
        suggested_action=action,
        rationale=rationale,
    )
