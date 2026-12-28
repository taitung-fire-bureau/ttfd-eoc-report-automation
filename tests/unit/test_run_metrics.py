"""成效量測紀錄器單元測試（階段 8）。

重點不在「欄位寫得進去」，而在三件會讓對外數字失真的事：
1. 同一個 run_id 重跑必須是「重試」，不能變成第二次產報。
2. 判不出來的跑次必須是 `unknown`，不得被歸進正式實戰。
3. 量測失敗必須留下 error log 且**不阻擋產報**——不可以靜默。
"""
from __future__ import annotations

import logging

import pytest

from backend.services import run_metrics


@pytest.fixture()
def metrics_db(tmp_path, monkeypatch):
    monkeypatch.setenv("EOC_RUN_METRICS", "on")
    return tmp_path / "eoc.sqlite"


# ── run_kind 分類 ───────────────────────────────────────────────

@pytest.mark.parametrize(
    ("run_kind", "source", "expected"),
    [
        (None, "real", run_metrics.RUN_KIND_LIVE),
        (None, "mock", run_metrics.RUN_KIND_DRILL),
        ("replay", None, run_metrics.RUN_KIND_REPLAY),
        ("drill", "real", run_metrics.RUN_KIND_DRILL),   # 明確指定優先於來源標籤
        (None, None, run_metrics.RUN_KIND_UNKNOWN),
        (None, "", run_metrics.RUN_KIND_UNKNOWN),
        (None, "something-else", run_metrics.RUN_KIND_UNKNOWN),
        ("  LIVE  ", None, run_metrics.RUN_KIND_LIVE),   # 大小寫與空白容錯
    ],
)
def test_classify_run_kind(run_kind, source, expected):
    assert run_metrics.classify_run_kind(run_kind=run_kind, source=source) == expected


def test_unknown_source_never_becomes_live():
    """判不出來就是 unknown。把它算成實戰＝對外灌水的實戰次數。"""
    assert (
        run_metrics.classify_run_kind(run_kind=None, source="正式")
        != run_metrics.RUN_KIND_LIVE
    )


# ── fallback 三桶分類 ───────────────────────────────────────────

def test_classify_degradations_keeps_three_buckets_separate():
    buckets = run_metrics.classify_degradations(
        [
            {"item": "rainfall", "status": "fallback_used", "source_system": "CWA"},
            {"item": "wind", "status": "fallback_stale", "source_system": "CWA"},
            {"item": "dispatch", "status": "no_source_available", "source_system": "EMIC"},
            {"item": "rain2", "status": "fallback_used", "source_system": "CWA"},
        ]
    )
    assert buckets["triggered"] == 2
    assert buckets["stale"] == 1
    assert buckets["unavailable"] == 1
    assert buckets["unclassified"] == []
    assert len(buckets["sources"]) == 4


def test_unrecognised_degradation_status_is_surfaced_not_swallowed():
    buckets = run_metrics.classify_degradations([{"item": "x", "status": "brand_new"}])
    assert buckets["triggered"] == buckets["stale"] == buckets["unavailable"] == 0
    assert buckets["unclassified"] == ["brand_new"]


def test_fallback_buckets_match_report_store_alarm_split():
    """釘住與 `report_store._extract_alarms` 的 E012／E011 分界一致。

    那邊已經決定了「fallback_used → E012／P3、其餘 → E011／P2」。這裡若各自演化，
    帳本與成效報表對同一次降級會給出不同的分類，對稽核是災難。
    """
    from backend.services import report_store

    for status, expected_code in (
        ("fallback_used", "E012"),
        ("fallback_stale", "E011"),
        ("no_source_available", "E011"),
    ):
        alarms = report_store._extract_alarms(
            "x", {"source_degradations": [{"item": "i", "status": status}]}
        )
        assert [a["code"] for a in alarms] == [expected_code]

    assert "fallback_used" in run_metrics.FALLBACK_TRIGGERED_STATUSES
    assert "fallback_stale" in run_metrics.FALLBACK_STALE_STATUSES
    assert "no_source_available" in run_metrics.FALLBACK_UNAVAILABLE_STATUSES


# ── 重試 vs 新產報 ──────────────────────────────────────────────

def test_same_run_id_twice_is_a_retry_not_a_second_production(metrics_db):
    run_metrics.start_run("RUN-1", run_kind="live", db_path=metrics_db)
    run_metrics.start_run("RUN-1", run_kind="live", db_path=metrics_db)

    rows = run_metrics.list_run_metrics(db_path=metrics_db)
    assert len(rows) == 1
    assert rows[0]["attempt_no"] == 2


def test_declared_retry_records_its_origin(metrics_db):
    run_metrics.start_run("RUN-1", run_kind="live", db_path=metrics_db)
    run_metrics.start_run(
        "RUN-2", run_kind="live", retry_of_run_id="RUN-1", db_path=metrics_db
    )
    rows = {row["run_id"]: row for row in run_metrics.list_run_metrics(db_path=metrics_db)}
    assert rows["RUN-1"]["retry_of_run_id"] is None
    assert rows["RUN-2"]["retry_of_run_id"] == "RUN-1"


# ── 時間與耗時 ──────────────────────────────────────────────────

def test_duration_ms_returns_none_when_an_endpoint_is_missing():
    assert run_metrics.duration_ms(None, "2026-09-01T10:00:00+08:00") is None
    assert run_metrics.duration_ms("2026-09-01T10:00:00+08:00", None) is None
    assert run_metrics.duration_ms("not-a-time", "2026-09-01T10:00:00+08:00") is None


def test_duration_ms_computes_elapsed():
    assert (
        run_metrics.duration_ms(
            "2026-09-01T10:00:00+08:00", "2026-09-01T10:00:02.500000+08:00"
        )
        == 2500
    )


def test_finish_draft_records_timings_fallbacks_rules_and_hints(metrics_db):
    run_metrics.start_run(
        "RUN-A", run_kind="live", trigger_type="manual", event="巴威",
        report_seq=3, collection_started_at="2026-09-01T10:00:00+08:00",
        db_path=metrics_db,
    )
    run_metrics.finish_draft(
        "RUN-A",
        draft_completed_at="2026-09-01T10:01:00+08:00",
        collection_started_at="2026-09-01T10:00:00+08:00",
        stopped_at="complete",
        degradations=[{"item": "rainfall", "status": "fallback_used"}],
        rule_blocks=[
            {"stage": "A3 異常稽核", "blocked": True, "violation_count": 2},
            {"stage": "Format Gate", "blocked": False, "violation_count": 0},
        ],
        ai_hints=[{"ai_quality_status": "OK", "verdict": "PASS"}],
        agents=[
            {"agent": "A4", "duration_ms": 1200, "status": "done"},
            {"agent": "A5", "duration_ms": 40000, "status": "done"},
        ],
        db_path=metrics_db,
    )

    row = run_metrics.get_run_metric("RUN-A", db_path=metrics_db)
    assert row["draft_duration_ms"] == 60000
    assert row["stopped_at"] == "complete"
    assert row["fallback_triggered"] == 1
    assert row["ai_hint_count"] == 1
    # 「跑了但沒攔到」不算攔截項目——只有 blocked=True 的才算。
    assert row["rule_block_count"] == 1
    assert len(row["rule_blocks"]) == 2
    assert [a["agent"] for a in row["agent_durations"]] == ["A4", "A5"]


def test_no_draft_means_no_draft_completed_at(metrics_db):
    """沒產出草稿的那一次不得寫「草稿完成時間」（階段 8 code review H-01）。

    寫了它就會混進「產報要多久」的母體，把一個從未產出的東西算成一次成功的產報。
    """
    run_metrics.start_run(
        "RUN-NODRAFT", run_kind="live",
        collection_started_at="2026-09-01T10:00:00+08:00", db_path=metrics_db,
    )
    run_metrics.finish_draft(
        "RUN-NODRAFT",
        draft_available=False,
        draft_completed_at="2026-09-01T10:00:30+08:00",
        collection_started_at="2026-09-01T10:00:00+08:00",
        stopped_at="format_gate",
        attempt_status=run_metrics.ATTEMPT_STOPPED,
        db_path=metrics_db,
    )
    row = run_metrics.get_run_metric("RUN-NODRAFT", db_path=metrics_db)
    assert row["draft_completed_at"] is None
    assert row["draft_duration_ms"] is None
    # 但這一次確實發生過，時間與結局都要留下——否則失敗率永遠是 0。
    assert row["run_ended_at"] == "2026-09-01T10:00:30+08:00"
    assert row["attempt_status"] == run_metrics.ATTEMPT_STOPPED
    assert row["stopped_at"] == "format_gate"


def test_retry_clears_the_previous_attempt_results(metrics_db):
    """重試開始時必須清掉上一輪的成果（階段 8 code review H-02）。

    否則 attempt_no=2、新的開始時間，卻仍掛著上一輪的 `stopped_at=complete`
    與 60 秒耗時——看起來像一次成功的產報，實際上那是別次的結果。
    """
    run_metrics.start_run(
        "RUN-RETRY", run_kind="live",
        collection_started_at="2026-09-01T10:00:00+08:00", db_path=metrics_db,
    )
    run_metrics.finish_draft(
        "RUN-RETRY",
        draft_completed_at="2026-09-01T10:01:00+08:00",
        collection_started_at="2026-09-01T10:00:00+08:00",
        stopped_at="complete",
        degradations=[{"item": "rainfall", "status": "fallback_used"}],
        rule_blocks=[{"stage": "A3", "blocked": True, "violation_count": 1}],
        ai_hints=[{"ai_quality_status": "SCORED"}],
        agents=[{"agent": "A5", "duration_ms": 4000, "status": "done"}],
        db_path=metrics_db,
    )

    run_metrics.start_run(
        "RUN-RETRY", run_kind="live",
        collection_started_at="2026-09-01T11:00:00+08:00", db_path=metrics_db,
    )
    row = run_metrics.get_run_metric("RUN-RETRY", db_path=metrics_db)
    assert row["attempt_no"] == 2
    assert row["collection_started_at"] == "2026-09-01T11:00:00+08:00"
    for field in ("draft_completed_at", "draft_duration_ms", "run_ended_at",
                  "attempt_status", "stopped_at"):
        assert row[field] is None, f"{field} 仍留著上一輪的值"
    assert row["fallback_triggered"] == 0
    assert row["rule_block_count"] == 0
    assert row["ai_hint_count"] == 0
    assert row["agent_durations"] == []


def test_retry_keeps_report_scoped_review_fields(metrics_db):
    """審核欄位屬於**這一報**、不屬於這一次嘗試，重試不得清掉。"""
    run_metrics.start_run("RUN-KEEP", run_kind="live", db_path=metrics_db)
    run_metrics.record_review_started("RUN-KEEP", at="2026-09-01T11:00:00+08:00",
                                      db_path=metrics_db)
    run_metrics.record_review_ended("RUN-KEEP", decision="rejected", rejected=True,
                                    at="2026-09-01T11:05:00+08:00", db_path=metrics_db)

    run_metrics.start_run("RUN-KEEP", run_kind="live", db_path=metrics_db)
    row = run_metrics.get_run_metric("RUN-KEEP", db_path=metrics_db)
    assert row["review_started_at"] == "2026-09-01T11:00:00+08:00"
    assert row["human_rejection_count"] == 1
    assert row["final_decision"] == "rejected"


# ── 人工審核 ────────────────────────────────────────────────────

def test_review_timing_rejection_count_and_decision(metrics_db):
    run_metrics.start_run("RUN-B", run_kind="live", db_path=metrics_db)
    run_metrics.record_review_started(
        "RUN-B", at="2026-09-01T11:00:00+08:00", db_path=metrics_db
    )
    run_metrics.record_review_ended(
        "RUN-B", decision="rejected", rejected=True,
        at="2026-09-01T11:05:00+08:00", db_path=metrics_db,
    )
    run_metrics.record_review_ended(
        "RUN-B", decision="approved", rejected=False,
        at="2026-09-01T11:20:00+08:00", db_path=metrics_db,
    )

    row = run_metrics.get_run_metric("RUN-B", db_path=metrics_db)
    assert row["review_started_at"] == "2026-09-01T11:00:00+08:00"
    assert row["review_ended_at"] == "2026-09-01T11:20:00+08:00"
    assert row["review_duration_ms"] == 20 * 60 * 1000
    assert row["human_rejection_count"] == 1     # 退回 1 次，核可不算退回
    assert row["final_decision"] == "approved"


def test_review_started_keeps_the_first_timestamp(metrics_db):
    run_metrics.start_run("RUN-C", run_kind="live", db_path=metrics_db)
    run_metrics.record_review_started("RUN-C", at="2026-09-01T11:00:00+08:00", db_path=metrics_db)
    run_metrics.record_review_started("RUN-C", at="2026-09-01T12:00:00+08:00", db_path=metrics_db)
    row = run_metrics.get_run_metric("RUN-C", db_path=metrics_db)
    assert row["review_started_at"] == "2026-09-01T11:00:00+08:00"


# ── 人工修改欄位數 ──────────────────────────────────────────────

def test_changing_one_value_counts_as_one_field_not_two():
    """`12 處` → `15 處` 是**一個欄位**換了值。

    以值的對稱差集計數會得到 2（12 消失、15 出現）——那量的是編輯操作數，
    不是欄位數（階段 8 code review H-03）。
    """
    before = "## 壹、災情概況\n累計淹水 12 處，傷亡 0 人。\n"
    after = "## 壹、災情概況\n累計淹水 15 處，傷亡 0 人。\n"
    count, method = run_metrics.count_modified_fields(before, after)
    assert method == "numeric_field_positional"
    assert count == 1


def test_two_changed_values_count_as_two_fields():
    before = "## 壹、災情概況\n累計淹水 12 處，傷亡 0 人。\n"
    after = "## 壹、災情概況\n累計淹水 15 處，傷亡 3 人。\n"
    assert run_metrics.count_modified_fields(before, after) == (
        2, "numeric_field_positional",
    )


def test_count_modified_fields_identical_is_zero_with_explicit_method():
    count, method = run_metrics.count_modified_fields("同一份", "同一份")
    assert (count, method) == (0, "identical")


def test_falls_back_to_line_operations_when_there_are_no_numbers():
    """退路的名字寫明是「操作數」——不得拿它冒充欄位數對外報告。"""
    count, method = run_metrics.count_modified_fields("甲乙丙", "甲乙丁")
    assert method == "changed_line_operations"
    assert count == 2  # 一刪一增


# ── 失敗路徑：不得阻擋產報，但也不得靜默 ─────────────────────────

def test_write_failure_logs_error_and_does_not_raise(metrics_db, monkeypatch, caplog):
    def boom(*_args, **_kwargs):
        raise RuntimeError("disk is on fire")

    monkeypatch.setattr(run_metrics.db, "connect", boom)
    with caplog.at_level(logging.ERROR):
        ok = run_metrics.start_run("RUN-D", run_kind="live", db_path=metrics_db)

    assert ok is False                       # 明確回報沒寫成
    assert "disk is on fire" in caplog.text  # 而且大聲說出來
    assert any(rec.levelno >= logging.ERROR for rec in caplog.records)


def test_update_without_start_fails_loudly_instead_of_inventing_a_row(metrics_db, caplog):
    """沒有 start_run 就 finish_draft → 記 error，**不憑空補一列**。

    硬塞一列會產生 run_kind 不明、時間點殘缺的假紀錄，之後在報表上分不出
    「這報沒量到」與「這報就是這樣」。
    """
    with caplog.at_level(logging.ERROR):
        ok = run_metrics.finish_draft("NEVER-STARTED", db_path=metrics_db)
    assert ok is False
    assert run_metrics.get_run_metric("NEVER-STARTED", db_path=metrics_db) is None
    assert "NEVER-STARTED" in caplog.text


def test_flag_off_disables_writes(metrics_db, monkeypatch):
    monkeypatch.setenv("EOC_RUN_METRICS", "off")
    assert run_metrics.metrics_enabled() is False
    assert run_metrics.start_run("RUN-E", run_kind="live", db_path=metrics_db) is False
    assert run_metrics.get_run_metric("RUN-E", db_path=metrics_db) is None


def test_flag_defaults_to_on(monkeypatch):
    """預設開。掛在預設關閉的旗標後面，「每次都記錄」就是一句假話。"""
    monkeypatch.delenv("EOC_RUN_METRICS", raising=False)
    assert run_metrics.metrics_enabled() is True


# ── StageTimer ─────────────────────────────────────────────────

def test_stage_timer_pairs_running_with_done():
    timer = run_metrics.StageTimer()
    timer.observe("A4", "running", at="2026-09-01T10:00:00+08:00")
    timer.observe("A4", "done", at="2026-09-01T10:00:01+08:00")
    records = timer.as_list()
    assert records == [
        {
            "agent": "A4",
            "started_at": "2026-09-01T10:00:00+08:00",
            "ended_at": "2026-09-01T10:00:01+08:00",
            "duration_ms": 1000,
            "status": "done",
        }
    ]


def test_stage_timer_reports_stages_that_never_finished():
    """跑到一半炸了的階段要留下 `incomplete`，不能整個消失。"""
    timer = run_metrics.StageTimer()
    timer.observe("A5", "running", at="2026-09-01T10:00:00+08:00")
    records = timer.as_list()
    assert len(records) == 1
    assert records[0]["status"] == "incomplete"
    assert records[0]["duration_ms"] is None


# ── 鎖競爭：量測不得拖慢它在量的東西 ─────────────────────────────

def test_metrics_gives_up_quickly_when_the_db_is_locked(metrics_db, caplog):
    """別人持有寫鎖時，量測必須**很快**放棄，不能白等主線的 5 秒預設。

    階段 8 code review M-04 實測：沿用 `db.connect` 的 5 秒 busy_timeout 時，
    `start_run` 白等 5.54 秒才回 False；一次產報數次寫入就是十幾秒——量測反而
    拖慢了它在量的東西。
    """
    import sqlite3
    import time

    run_metrics.start_run("RUN-LOCK", run_kind="live", db_path=metrics_db)

    blocker = sqlite3.connect(str(metrics_db), timeout=1.0, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with caplog.at_level(logging.ERROR):
            started = time.perf_counter()
            ok = run_metrics.start_run("RUN-LOCK", run_kind="live", db_path=metrics_db)
            elapsed = time.perf_counter() - started
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()

    assert ok is False
    assert "locked" in caplog.text.lower()   # 放棄了要說，不得靜默
    # 上限抓得比設定值寬鬆（含連線與 WAL 設定的雜項），但必須遠低於 5 秒。
    assert elapsed < 2.5, f"量測等了 {elapsed:.2f} 秒才放棄，太久"


def test_metrics_busy_timeout_stays_short():
    """釘住這個常數：有人把它調回主線的 5 秒等級時要當場紅燈。

    刻意不去 inspect `db.connect` 的預設值——測試期間它被 conftest 的護欄包過，
    看到的是 wrapper 的簽章。直接寫死一個上限反而更明確。
    """
    assert 0 < run_metrics.METRICS_BUSY_TIMEOUT_MS <= 1000
