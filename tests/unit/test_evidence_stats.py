"""統計正確性與重複計數測試（階段 8 指名要補的）。

這些測試守的不是「程式會不會壞」，而是「數字會不會錯而且沒人發現」。
統計錯誤沒有例外、沒有紅字，只有一個看起來很合理的錯數字——一旦被引用進對外簡報，
就是拿系統的信譽在賭。所以六條統計規則每一條都要有測試釘住。
"""
from __future__ import annotations

import json

import pytest

from backend.services import evidence_stats as stats


def make_row(run_id: str, **overrides) -> dict:
    row = {
        "run_id": run_id,
        "run_kind": "live",
        "attempt_no": 1,
        "retry_of_run_id": None,
        "draft_duration_ms": 60000,
        "review_duration_ms": None,
        "agent_durations": [],
        "fallback_triggered": 0,
        "fallback_stale": 0,
        "fallback_unavailable": 0,
        "fallback_sources": {"sources": [], "unclassified": []},
        "rule_blocks": [],
        "ai_hints": [],
        "human_rejection_count": 0,
        "modified_field_count": None,
        "modified_field_method": None,
        "final_decision": None,
        "stopped_at": "complete",
        "updated_at": "2026-09-01T10:00:00+08:00",
    }
    row.update(overrides)
    return row


# ── 規則 6：個別值／平均／中位數／樣本數 ─────────────────────────

def test_numeric_stats_odd_sample():
    result = stats.numeric_stats([10, 30, 20])
    assert result["n"] == 3
    assert result["median"] == 20
    assert result["mean"] == 20
    assert result["values"] == [10.0, 30.0, 20.0]


def test_numeric_stats_even_sample_median_is_midpoint():
    result = stats.numeric_stats([10, 20, 30, 40])
    assert result["n"] == 4
    assert result["median"] == 25
    assert result["mean"] == 25


def test_numeric_stats_empty_returns_none_not_zero():
    """沒有樣本與平均值為 0 是兩件事。混為一談會讓「沒量到」看起來像「很快」。"""
    result = stats.numeric_stats([])
    assert result["n"] == 0
    assert result["mean"] is None
    assert result["median"] is None


def test_numeric_stats_ignores_none_instead_of_treating_it_as_zero():
    result = stats.numeric_stats([100, None, 200, "x"])
    assert result["n"] == 2
    assert result["mean"] == 150
    assert result["ignored"] == 2


def test_numeric_stats_does_not_count_booleans_as_numbers():
    result = stats.numeric_stats([True, False])
    assert result["n"] == 0
    assert result["ignored"] == 2


# ── 規則 1：retry 不得算成新的產報 ───────────────────────────────

def test_declared_retry_is_not_counted_as_a_production():
    result = stats.aggregate_runs(
        [make_row("R1"), make_row("R2", retry_of_run_id="R1")]
    )
    live = result["by_run_kind"]["live"]
    assert live["production_count"] == 1
    assert live["retry_count"] == 1


def test_repeated_attempts_on_same_run_id_count_as_retries():
    result = stats.aggregate_runs([make_row("R1", attempt_no=3)])
    live = result["by_run_kind"]["live"]
    assert live["production_count"] == 1   # 一次產報
    assert live["retry_count"] == 2        # 兩次重試
    assert live["attempt_total"] == 3


def test_retry_durations_are_reported_separately_from_production():
    result = stats.aggregate_runs(
        [
            make_row("R1", draft_duration_ms=60000),
            make_row("R2", retry_of_run_id="R1", draft_duration_ms=999999),
        ]
    )
    live = result["by_run_kind"]["live"]
    assert live["draft_duration_ms"]["n"] == 1
    assert live["draft_duration_ms"]["mean"] == 60000
    assert live["retry_duration_ms"]["n"] == 1
    assert live["retry_duration_ms"]["mean"] == 999999


# ── 重複計數 ────────────────────────────────────────────────────

def test_duplicate_run_ids_are_counted_once():
    """匯入或合併時同一列出現兩次 → 每個計數都會翻倍，而且完全看不出來。"""
    rows = [
        make_row("R1", updated_at="2026-09-01T10:00:00+08:00"),
        make_row("R1", updated_at="2026-09-01T11:00:00+08:00", draft_duration_ms=90000),
    ]
    result = stats.aggregate_runs(rows)
    live = result["by_run_kind"]["live"]
    assert live["production_count"] == 1
    assert result["duplicate_rows_dropped"] == 1
    # 保留較新的那一列
    assert live["draft_duration_ms"]["values"] == [90000.0]


def test_dedupe_drops_rows_without_a_run_id():
    assert stats.dedupe_runs([{"run_kind": "live"}]) == []


def test_rule_block_events_deduped_by_run_and_stage():
    events = [
        {"event": {"event_class": "rule_block", "runId": "R1", "stage": "A3", "blocked": True}},
        {"event": {"event_class": "rule_block", "runId": "R1", "stage": "A3", "blocked": True}},
        {"event": {"event_class": "rule_block", "runId": "R1", "stage": "Format Gate", "blocked": False}},
        {"event": {"event_class": "ai_hint", "runId": "R1"}},
    ]
    counted = stats.count_rule_blocks(events)
    assert counted["checks_executed"] == 2   # 兩關，不是三筆
    assert counted["checks_blocked"] == 1    # 只有 A3 真的擋下來
    assert counted["blocked_by_stage"] == {"A3": 1}


def test_rule_blocks_that_did_not_block_are_not_counted_as_interceptions():
    """帳本連「跑了但沒攔到」也記。統計時混同會把攔截次數灌成執行次數。"""
    row = make_row(
        "R1",
        rule_blocks=[
            {"stage": "A3 異常稽核", "blocked": True, "violationCount": 2},
            {"stage": "Format Gate", "blocked": False, "violationCount": 0},
            {"stage": "數值來源檢核", "blocked": False, "violationCount": 0},
        ],
    )
    live = stats.aggregate_runs([row])["by_run_kind"]["live"]
    assert live["rule_blocks"]["total"] == 1
    assert live["rule_blocks"]["by_stage"] == {"A3 異常稽核": 1}


# ── 規則 3：三種產報分開 ─────────────────────────────────────────

def test_run_kinds_do_not_leak_into_each_other():
    result = stats.aggregate_runs(
        [
            make_row("R1", run_kind="live"),
            make_row("R2", run_kind="drill"),
            make_row("R3", run_kind="replay"),
            make_row("R4", run_kind="unknown"),
        ]
    )
    for kind in ("live", "drill", "replay", "unknown"):
        assert result["by_run_kind"][kind]["production_count"] == 1


def test_unrecognised_run_kind_lands_in_unknown_not_live():
    result = stats.aggregate_runs([make_row("R1", run_kind="正式")])
    assert result["by_run_kind"]["live"]["production_count"] == 0
    assert result["by_run_kind"]["unknown"]["production_count"] == 1


def test_no_cross_kind_total_is_exposed():
    """刻意不給合計：一給就會被引用成「系統跑了 N 次實戰」。"""
    result = stats.aggregate_runs([make_row("R1")])
    assert "total" not in result
    assert "totals" not in result
    assert set(result["by_run_kind"]) == {"live", "drill", "replay", "unknown"}


# ── 規則 4：fallback 依明確定義 ──────────────────────────────────

def test_fallback_buckets_never_merge():
    row = make_row(
        "R1",
        fallback_triggered=2, fallback_stale=1, fallback_unavailable=1,
        fallback_sources={
            "sources": [
                {"item": "rainfall", "bucket": "triggered", "sourceSystem": "CWA"},
                {"item": "rainfall", "bucket": "triggered", "sourceSystem": "CWA"},
                {"item": "wind", "bucket": "stale", "sourceSystem": "CWA"},
                {"item": "dispatch", "bucket": "unavailable", "sourceSystem": "EMIC"},
            ],
            "unclassified": ["brand_new"],
        },
    )
    live = stats.aggregate_runs([row])["by_run_kind"]["live"]
    fallback = live["fallback"]
    assert fallback["triggered"] == 2
    assert fallback["stale"] == 1
    assert fallback["unavailable"] == 1
    assert fallback["unclassified"] == 1
    assert fallback["by_source"]["rainfall@CWA"]["triggered"] == 2
    assert fallback["by_source"]["wind@CWA"]["stale"] == 1


def test_fallback_json_strings_are_parsed():
    """從 sqlite 讀出來時 JSON 欄位是字串；統計不能因此靜靜歸零。"""
    row = make_row(
        "R1",
        fallback_triggered=1,
        fallback_sources=json.dumps(
            {"sources": [{"item": "rainfall", "bucket": "triggered", "sourceSystem": "CWA"}],
             "unclassified": []},
            ensure_ascii=False,
        ),
        agent_durations=json.dumps([{"agent": "A5", "durationMs": 1000}]),
    )
    live = stats.aggregate_runs([row])["by_run_kind"]["live"]
    assert live["fallback"]["by_source"]["rainfall@CWA"]["triggered"] == 1
    assert live["agent_duration_ms"]["A5"]["n"] == 1


# ── 各 Agent 耗時 ───────────────────────────────────────────────

def test_agent_durations_aggregate_per_agent():
    rows = [
        make_row("R1", agent_durations=[
            {"agent": "A4", "durationMs": 1000}, {"agent": "A5", "durationMs": 40000}]),
        make_row("R2", agent_durations=[
            {"agent": "A4", "durationMs": 3000}, {"agent": "A5", "durationMs": 60000}]),
    ]
    live = stats.aggregate_runs(rows)["by_run_kind"]["live"]
    assert live["agent_duration_ms"]["A4"]["median"] == 2000
    assert live["agent_duration_ms"]["A5"]["n"] == 2


def test_incomplete_agent_stage_does_not_become_zero_duration():
    row = make_row("R1", agent_durations=[{"agent": "A5", "durationMs": None, "status": "incomplete"}])
    live = stats.aggregate_runs([row])["by_run_kind"]["live"]
    assert live["agent_duration_ms"]["A5"]["n"] == 0
    assert live["agent_duration_ms"]["A5"]["mean"] is None


# ── 人工審核 ────────────────────────────────────────────────────

def test_human_rejection_and_decision_counts():
    rows = [
        make_row("R1", human_rejection_count=2, final_decision="approved"),
        make_row("R2", human_rejection_count=0, final_decision="rejected"),
    ]
    live = stats.aggregate_runs(rows)["by_run_kind"]["live"]
    assert live["human"]["rejections"] == 2
    assert live["final_decisions"] == {"approved": 1, "rejected": 1}


def test_modified_field_method_is_tracked_so_unmeasured_is_visible():
    rows = [
        make_row("R1", modified_field_count=3, modified_field_method="numeric_token_diff"),
        make_row("R2", modified_field_count=None, modified_field_method=None),
    ]
    live = stats.aggregate_runs(rows)["by_run_kind"]["live"]
    assert live["human"]["modified_fields"]["n"] == 1   # 沒量到的那一筆不算 0
    assert live["human"]["modified_methods"] == {"numeric_token_diff": 1}


# ── 規則 2：skipped 不得算成 passed ──────────────────────────────

JUNIT_XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" errors="1" failures="2" skipped="3" tests="20">
  </testsuite>
</testsuites>
"""


def test_junit_parsing_keeps_skipped_out_of_passed():
    suite = stats.parse_junit_xml("pytest-unit", JUNIT_XML)
    assert suite["passed"] == 14
    assert suite["skipped"] == 3
    assert suite["failed"] == 2
    assert suite["errors"] == 1
    assert suite["total"] == 20


def test_junit_parsing_accepts_bare_testsuite_root():
    xml = '<testsuite name="pytest" errors="0" failures="0" skipped="1" tests="5"/>'
    suite = stats.parse_junit_xml("pytest-unit", xml)
    assert (suite["passed"], suite["skipped"]) == (4, 1)


def test_jest_pending_and_todo_count_as_skipped():
    suite = stats.parse_jest_json(
        "jest",
        {"numTotalTests": 10, "numPassedTests": 7, "numFailedTests": 1,
         "numPendingTests": 1, "numTodoTests": 1},
    )
    assert suite["passed"] == 7
    assert suite["skipped"] == 2


def test_make_suite_rejects_numbers_that_do_not_add_up():
    with pytest.raises(ValueError, match="對不上"):
        stats.make_suite("bad", passed=1, failed=0, errors=0, skipped=0, total=99)


def test_absent_suite_is_not_zero_passed():
    summary = stats.summarize_tests(
        [
            stats.make_suite("pytest", passed=10, failed=0, errors=0, skipped=2),
            stats.absent_suite("jest", "尚未產生 jest.json"),
        ]
    )
    assert summary["totals"]["passed"] == 10
    assert summary["totals"]["skipped"] == 2
    assert summary["totals"]["total"] == 12
    assert summary["complete"] is False
    assert [item["name"] for item in summary["absent"]] == ["jest"]


def test_summarize_tests_totals_are_internally_consistent():
    summary = stats.summarize_tests(
        [
            stats.make_suite("a", passed=5, failed=1, errors=0, skipped=2),
            stats.make_suite("b", passed=3, failed=0, errors=1, skipped=0),
        ]
    )
    totals = summary["totals"]
    assert totals["passed"] + totals["failed"] + totals["errors"] + totals["skipped"] == totals["total"]
    assert totals["total"] == 12


# ── 情境矩陣：格數 ≠ 通過數 ──────────────────────────────────────

def test_scenario_matrix_keeps_cell_count_apart_from_asserted_count():
    matrix = stats.summarize_scenario_matrix(
        [
            {"scenario_id": "S01", "checkpoint": "c1", "status": "pass"},
            {"scenario_id": "S01", "checkpoint": "c2", "status": "delegated"},
            {"scenario_id": "S02", "checkpoint": "c1", "status": "gap"},
            {"scenario_id": "S02", "checkpoint": "c2", "status": "na"},
        ]
    )
    assert matrix["cells_total"] == 4
    assert matrix["asserted_here"] == 1      # 只有一格是本套實測
    assert matrix["delegated"] == 1
    assert matrix["known_gap"] == 1
    assert matrix["not_applicable"] == 1


def test_scenario_matrix_duplicate_cells_counted_once():
    matrix = stats.summarize_scenario_matrix(
        [
            {"scenario_id": "S01", "checkpoint": "c1", "status": "pass"},
            {"scenario_id": "S01", "checkpoint": "c1", "status": "pass"},
        ]
    )
    assert matrix["cells_total"] == 1
    assert matrix["asserted_here"] == 1


def test_scenario_matrix_is_not_folded_into_pass_fail_totals():
    summary = stats.summarize_tests(
        [stats.make_suite("pytest", passed=10, failed=0, errors=0, skipped=0)],
        scenario_matrix=stats.summarize_scenario_matrix(
            [{"scenario_id": "S01", "checkpoint": "c1", "status": "pass"}]
        ),
    )
    assert summary["totals"]["total"] == 10          # 矩陣沒有被加進來
    assert summary["scenario_matrix"]["cells_total"] == 1
