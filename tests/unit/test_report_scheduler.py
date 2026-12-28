"""Unit tests for backend.services.report_scheduler.

TODO-E3（自動生成頻率與終止邏輯）。
詳見 docs/technical/auto_generation_policy.md。
"""
from datetime import datetime, timedelta, timezone

import pytest

from backend.services.report_scheduler import (
    DEFAULT_INTERVAL_HOURS,
    DEFAULT_INTERVAL_WHEN_UNKNOWN_HOURS,
    EVACUATION_DECLINE_RATIO,
    NO_CHANGE_HOURS_FOR_TERMINATION,
    RAINFALL_DECLINE_HOURS,
    ResponseLevel,
    ScheduleDecision,
    StatusBrief,
    TerminationSignal,
    build_status_brief,
    decide_next_schedule,
    evaluate_termination,
    interval_hours_for,
)

TZ = timezone(timedelta(hours=8))


def _t(hh: int, mm: int = 0) -> datetime:
    """Helper for crafting times on a fixed reference day."""
    return datetime(2026, 6, 1, hh, mm, tzinfo=TZ)


# ── interval_hours_for ────────────────────────────────────────────


def test_interval_hours_level_1_is_3():
    assert interval_hours_for(ResponseLevel.LEVEL_1) == 3
    assert interval_hours_for("level_1") == 3


def test_interval_hours_level_2_is_6():
    assert interval_hours_for(ResponseLevel.LEVEL_2) == 6
    assert interval_hours_for("level_2") == 6


def test_interval_hours_standdown_is_none():
    assert interval_hours_for(ResponseLevel.STANDDOWN) is None
    assert interval_hours_for("standdown") is None


def test_interval_hours_unknown_defaults_to_6():
    assert interval_hours_for(None) == DEFAULT_INTERVAL_WHEN_UNKNOWN_HOURS
    assert interval_hours_for("unknown_value") == DEFAULT_INTERVAL_WHEN_UNKNOWN_HOURS


def test_default_interval_table_has_three_keys():
    """確保 DEFAULT_INTERVAL_HOURS 涵蓋全部 ResponseLevel — 防止漏掉新增的等級。"""
    assert set(DEFAULT_INTERVAL_HOURS.keys()) == set(ResponseLevel)


# ── decide_next_schedule ──────────────────────────────────────────


def test_schedule_first_report_when_no_last_report():
    """無 last_report_at → 立即產出。"""
    decision = decide_next_schedule(
        ResponseLevel.LEVEL_1, last_report_at=None, now=_t(8, 0)
    )
    assert decision.should_generate is True
    assert decision.next_report_at == _t(8, 0)
    assert decision.interval_hours == 3
    assert "尚無首報" in decision.reason


def test_schedule_level_1_3hr_interval_not_yet():
    """一級開設、距上一報 2 hr → 還沒到。"""
    decision = decide_next_schedule(
        ResponseLevel.LEVEL_1, last_report_at=_t(8, 0), now=_t(10, 0)
    )
    assert decision.should_generate is False
    assert decision.next_report_at == _t(11, 0)
    assert decision.interval_hours == 3
    assert "未滿" in decision.reason


def test_schedule_level_1_3hr_interval_exactly():
    """一級開設、剛好 3hr → 觸發。"""
    decision = decide_next_schedule(
        ResponseLevel.LEVEL_1, last_report_at=_t(8, 0), now=_t(11, 0)
    )
    assert decision.should_generate is True
    assert decision.next_report_at == _t(11, 0)


def test_schedule_level_2_6hr_interval():
    """二級開設、6 hr 一報。"""
    decision = decide_next_schedule(
        ResponseLevel.LEVEL_2, last_report_at=_t(8, 0), now=_t(14, 0)
    )
    assert decision.should_generate is True
    assert decision.interval_hours == 6


def test_schedule_standdown_stops_generation():
    """STANDDOWN → 不再產報。"""
    decision = decide_next_schedule(
        ResponseLevel.STANDDOWN, last_report_at=_t(8, 0), now=_t(20, 0)
    )
    assert decision.should_generate is False
    assert decision.next_report_at is None
    assert decision.interval_hours is None
    assert "撤除" in decision.reason


def test_schedule_unknown_level_uses_conservative_6hr():
    """未指定等級 → 採保守 6 hr 預設。"""
    decision = decide_next_schedule(None, last_report_at=_t(8, 0), now=_t(13, 0))
    assert decision.interval_hours == DEFAULT_INTERVAL_WHEN_UNKNOWN_HOURS
    assert decision.should_generate is False  # 5hr < 6hr 預設


def test_schedule_decision_to_dict_serializable():
    decision = decide_next_schedule(ResponseLevel.LEVEL_1, _t(8, 0), _t(10, 0))
    payload = decision.to_dict()
    assert payload["should_generate"] is False
    assert payload["interval_hours"] == 3
    assert payload["next_report_at"].startswith("2026-06-01T11:00")


# ── evaluate_termination ──────────────────────────────────────────


def test_termination_standdown_is_strongest_signal():
    """STANDDOWN 直接 confidence=1.0 → should_terminate=True。"""
    signal = evaluate_termination(level=ResponseLevel.STANDDOWN)
    assert signal.should_terminate is True
    assert signal.confidence == 1.0
    assert "應變等級已撤除" in signal.triggers[0]
    assert signal.requires_human_confirm is True


def test_termination_no_signal_returns_false():
    """無任何信號 → 不建議結報。"""
    signal = evaluate_termination(level=ResponseLevel.LEVEL_1)
    assert signal.should_terminate is False
    assert signal.confidence == 0.0
    assert signal.triggers == []


def test_termination_single_signal_below_threshold():
    """單一信號（confidence=0.25）→ 仍 < 0.5，不建議結報。"""
    signal = evaluate_termination(
        level=ResponseLevel.LEVEL_2,
        hours_since_last_diff=14.0,
    )
    assert signal.confidence == 0.25
    assert signal.should_terminate is False
    assert any("無 diff_log 新項" in t for t in signal.triggers)


def test_termination_two_signals_reach_threshold():
    """兩個 0.25 信號 + diff_log 空（+0.10）= 0.60 → 觸發。"""
    signal = evaluate_termination(
        level=ResponseLevel.LEVEL_2,
        diff_log_recent_count=0,
        hours_since_last_diff=14.0,
        rainfall_decline_hours=8.0,
    )
    assert signal.confidence >= 0.5
    assert signal.should_terminate is True
    assert len(signal.triggers) == 3  # 兩個主信號 + diff_log 空


def test_termination_evacuation_decline_signal():
    """撤離 occupancy 下降 ≥ 50% → 觸發信號之一。"""
    signal = evaluate_termination(
        level=ResponseLevel.LEVEL_1,
        evacuation_peak=1000,
        evacuation_current=400,  # -60% > 50%
    )
    assert signal.confidence == 0.25
    assert any("撤離 occupancy 從 1000 降至 400" in t for t in signal.triggers)


def test_termination_evacuation_decline_below_threshold():
    """撤離下降 < 50% → 不觸發。"""
    signal = evaluate_termination(
        level=ResponseLevel.LEVEL_1,
        evacuation_peak=1000,
        evacuation_current=600,  # -40% < 50%
    )
    assert signal.confidence == 0.0


def test_termination_evacuation_peak_zero_safe():
    """peak=0 不應 ZeroDivisionError。"""
    signal = evaluate_termination(
        level=ResponseLevel.LEVEL_2,
        evacuation_peak=0,
        evacuation_current=0,
    )
    assert signal.confidence == 0.0
    assert signal.should_terminate is False


def test_termination_all_signals_aggregate():
    """三主信號 + diff_log 弱信號 = 0.25*3 + 0.10 = 0.85；cap 為 1.0。"""
    signal = evaluate_termination(
        level=ResponseLevel.LEVEL_2,
        diff_log_recent_count=0,
        hours_since_last_diff=24.0,
        rainfall_decline_hours=12.0,
        evacuation_peak=1000,
        evacuation_current=100,
    )
    assert signal.confidence == 0.85
    assert signal.should_terminate is True
    assert len(signal.triggers) == 4


def test_termination_requires_human_confirm_always_true():
    """從架構上不能自動結報。"""
    for triggers_count in range(0, 3):
        signal = evaluate_termination(level=ResponseLevel.STANDDOWN)
        assert signal.requires_human_confirm is True


def test_termination_signal_to_dict_serializable():
    signal = evaluate_termination(level=ResponseLevel.STANDDOWN)
    payload = signal.to_dict()
    assert payload["should_terminate"] is True
    assert payload["confidence"] == 1.0
    assert payload["requires_human_confirm"] is True
    assert isinstance(payload["triggers"], list)


# ── build_status_brief ────────────────────────────────────────────


def test_status_brief_waiting_for_first_report():
    """無 last_report → 等待首報。"""
    brief = build_status_brief(
        ResponseLevel.LEVEL_1, last_report_at=None, now=_t(8, 0)
    )
    assert brief.suggested_action == "等待首報"
    assert brief.last_report_at is None
    assert brief.elapsed_minutes_since_last is None


def test_status_brief_continue_generation():
    """到時間了 → 建議繼續產報。"""
    brief = build_status_brief(
        ResponseLevel.LEVEL_1, last_report_at=_t(8, 0), now=_t(11, 0)
    )
    assert brief.suggested_action == "繼續自動產報"
    assert brief.elapsed_minutes_since_last == 180


def test_status_brief_waiting_for_interval():
    """還沒到下次產報時間。"""
    brief = build_status_brief(
        ResponseLevel.LEVEL_1, last_report_at=_t(8, 0), now=_t(10, 0)
    )
    assert brief.suggested_action == "尚未到下次產報時間"
    assert brief.elapsed_minutes_since_last == 120
    assert brief.next_report_at == _t(11, 0)


def test_status_brief_standdown_stops():
    """STANDDOWN → 停止產報，與 termination_signal 無關。"""
    brief = build_status_brief(
        ResponseLevel.STANDDOWN, last_report_at=_t(8, 0), now=_t(20, 0)
    )
    assert brief.suggested_action == "已撤除，停止產報"
    assert brief.next_report_at is None


def test_status_brief_suggests_termination_when_signal_says_so():
    """termination_signal=True → 建議考慮結報。"""
    signal = TerminationSignal(
        should_terminate=True,
        confidence=0.75,
        triggers=["雨量峰值已過 8h 下行"],
        requires_human_confirm=True,
    )
    brief = build_status_brief(
        ResponseLevel.LEVEL_2,
        last_report_at=_t(8, 0),
        termination_signal=signal,
        now=_t(14, 0),
    )
    assert brief.suggested_action == "建議考慮結報"
    assert any("需人工確認" in r for r in brief.rationale)
    assert any("confidence=0.75" in r for r in brief.rationale)


def test_status_brief_to_dict_serializable():
    brief = build_status_brief(ResponseLevel.LEVEL_1, _t(8, 0), now=_t(10, 0))
    payload = brief.to_dict()
    assert payload["response_level"] == "level_1"
    assert payload["elapsed_minutes_since_last"] == 120
    assert payload["last_report_at"].startswith("2026-06-01T08:00")
    assert isinstance(payload["rationale"], list)
