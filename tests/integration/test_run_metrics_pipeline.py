"""成效量測接進正式產報流程的整合測試（階段 8）。

跑的是**真正的** `run_pipeline()`（路徑乙，承辦人實際在用的那條），只把外面的世界
換掉（看板載入、EMIC 取數、LLM 呼叫）——沿用階段 7 失敗注入的同一套注入手法，
不另造一套 stub。

這份測試回答的是驗收條件第 1 條：**跑一次產報後，階段 8 指名的欄位是不是真的都有值。**
只驗 `run_metrics.py` 的單元測試不夠——那只證明「寫得進去」，不證明「產報流程真的
會去寫」。階段 7 的教訓正是這個：守門與儲存層改了卻沒跑整合測試。
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

import backend.scripts.run_pipeline as rp
from backend.services import evidence_stats, run_metrics
from tests.failure_injection._harness import (
    BOARD_STATE_HEALTHY,
    CLEAN_BODY_NO_NUMBERS,
    minimal_data,
    patch_ai_nodes,
    patch_board,
    stub_a4,
    stub_a5,
)


def _a1_status(status: str, *, age: int) -> dict:
    """首頁 `/api/data` 回的 `dataStatus.a1` 形狀（與失敗注入測試同一份）。"""
    info = {
        "status": status,
        "obsTime": "2026-08-27T08:15:00+08:00",
        "ageMinutes": age,
        "maxAgeMinutes": 180,
    }
    return {"rainfall": dict(info), "wind": dict(info)}


@pytest.fixture()
def metrics_env(tmp_path, monkeypatch):
    """所有 store 導 tmp；量測明確開啟（預設本來就是開，但測試不該依賴外部 env）。"""
    path = tmp_path / "eoc.sqlite"
    monkeypatch.setenv("EOC_SQLITE_PATH", str(path))
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    monkeypatch.setenv("EOC_RUN_METRICS", "on")
    monkeypatch.delenv("EOC_CWA_FALLBACK", raising=False)
    return path


def _run(monkeypatch, payload_extra: dict, *, a1_status=None):
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch)
    stub_a5(monkeypatch, body=CLEAN_BODY_NO_NUMBERS)
    payload = {"data": minimal_data(a1_status=a1_status), "reportSeq": 1}
    payload.update(payload_extra)
    return rp.run_pipeline(payload)


def test_live_run_records_every_required_field(monkeypatch, metrics_env):
    """階段 8 指名的每一個欄位，跑完一次產報後都要查得到。"""
    result = _run(monkeypatch, {"runId": "M-LIVE-1", "source": "real", "eventName": "測試颱風"})
    assert result["stoppedAt"] == "complete"

    row = run_metrics.get_run_metric("M-LIVE-1", db_path=metrics_env)
    assert row is not None, "產報跑完了，成效量測卻沒有這一列"

    # ① run_id ② 資料蒐集開始 ③ 草稿完成 ⑤ 總草稿產出時間
    assert row["run_id"] == "M-LIVE-1"
    assert row["collection_started_at"]
    assert row["draft_completed_at"]
    assert isinstance(row["draft_duration_ms"], int) and row["draft_duration_ms"] >= 0

    # ④ 各 Agent 耗時——七個階段都要在，而且是真的量到的數字
    agents = {item["agent"]: item for item in row["agent_durations"]}
    for stage in ("Board", "A3", "A4", "Format Gate", "A5", "數值來源檢核",
                  "跨報數值檢核", "Agent B"):
        assert stage in agents, f"缺少 {stage} 的耗時紀錄"
        assert agents[stage]["durationMs"] is not None
        assert agents[stage]["status"] in {"done", "error"}

    # ⑨⑩ fallback 觸發次數與來源（本情境無降級 → 三桶皆 0，且不是 None）
    assert row["fallback_triggered"] == 0
    assert row["fallback_stale"] == 0
    assert row["fallback_unavailable"] == 0

    # ⑪ 固定規則攔截項目：四關都要留下執行紀錄
    stages = {block["stage"] for block in row["rule_blocks"]}
    assert stages == {"A3 異常稽核", "Format Gate", "數值來源檢核", "跨報數值檢核"}

    # ⑫ AI 品質提示項目
    assert row["ai_hint_count"] == 1
    assert row["ai_hints"][0]["verdict"] is not None or row["ai_hints"][0]["aiQualityStatus"]

    # 分類正確
    assert row["run_kind"] == run_metrics.RUN_KIND_LIVE
    assert row["stopped_at"] == "complete"
    assert row["attempt_status"] == run_metrics.ATTEMPT_COMPLETE
    assert row["attempt_no"] == 1


def test_mock_source_is_classified_as_drill_not_live(monkeypatch, metrics_env):
    """首頁切「模擬資料」時送的 `source: 'mock'` 必須讓這次跑進演練桶。"""
    _run(monkeypatch, {"runId": "M-DRILL-1", "source": "mock"})
    row = run_metrics.get_run_metric("M-DRILL-1", db_path=metrics_env)
    assert row["run_kind"] == run_metrics.RUN_KIND_DRILL


def test_missing_source_is_unknown_not_live(monkeypatch, metrics_env):
    """沒送來源標籤時不得預設成正式實戰——那會灌水實戰次數。"""
    _run(monkeypatch, {"runId": "M-UNKNOWN-1"})
    row = run_metrics.get_run_metric("M-UNKNOWN-1", db_path=metrics_env)
    assert row["run_kind"] == run_metrics.RUN_KIND_UNKNOWN


def test_rerunning_the_same_run_id_is_a_retry_not_a_new_production(monkeypatch, metrics_env):
    """驗收條件第 3 條：同一 run_id 重跑不得增加產報次數。"""
    _run(monkeypatch, {"runId": "M-RETRY-1", "source": "real"})
    _run(monkeypatch, {"runId": "M-RETRY-1", "source": "real"})

    rows = run_metrics.list_run_metrics(db_path=metrics_env)
    assert len(rows) == 1
    assert rows[0]["attempt_no"] == 2

    live = evidence_stats.aggregate_runs(rows)["by_run_kind"]["live"]
    assert live["production_count"] == 1
    assert live["retry_count"] == 1


def test_declared_retry_run_is_excluded_from_production_count(monkeypatch, metrics_env):
    _run(monkeypatch, {"runId": "M-ORIG", "source": "real"})
    _run(monkeypatch, {"runId": "M-RETRY", "source": "real", "retryOfRunId": "M-ORIG"})

    rows = run_metrics.list_run_metrics(db_path=metrics_env)
    live = evidence_stats.aggregate_runs(rows)["by_run_kind"]["live"]
    assert live["production_count"] == 1
    assert live["retry_count"] == 1


def test_fallback_is_counted_with_its_own_bucket(monkeypatch, metrics_env):
    """過期備援要進 `stale` 桶，**不得**被算成一次成功的自動備援。"""
    result = _run(
        monkeypatch,
        {"runId": "M-FALLBACK-1", "source": "real"},
        a1_status=_a1_status("stale", age=400),
    )
    assert result["requiresHumanConfirmation"] is True

    row = run_metrics.get_run_metric("M-FALLBACK-1", db_path=metrics_env)
    assert row["fallback_stale"] == 2      # rainfall + wind 兩項
    assert row["fallback_triggered"] == 0
    sources = row["fallback_sources"]["sources"]
    assert any(item["bucket"] == "stale" and item["item"] == "rainfall" for item in sources)


def test_run_stopped_at_format_gate_is_still_measured(monkeypatch, metrics_env):
    """跑到一半停下來的產報也要留下量測。整列消失會讓失敗率永遠是 0。"""
    # 空的證據清單 → Format Gate 沒有可驗的證據，流程會停在 gate。
    patch_board(monkeypatch, board_state=dict(BOARD_STATE_HEALTHY), emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch, chunks=[])
    stub_a5(monkeypatch, body=CLEAN_BODY_NO_NUMBERS)

    result = rp.run_pipeline(
        {"data": minimal_data(), "reportSeq": 1, "runId": "M-GATE-STOP", "source": "real"}
    )
    assert result["stoppedAt"] == "format_gate"

    row = run_metrics.get_run_metric("M-GATE-STOP", db_path=metrics_env)
    assert row is not None
    assert row["stopped_at"] == "format_gate"
    # 這一次確實發生過，時間與結局都要留下──
    assert row["run_ended_at"]
    assert row["attempt_status"] == run_metrics.ATTEMPT_STOPPED
    # ──但根本沒有草稿，就不得寫「草稿完成時間」（階段 8 code review H-01）。
    # 寫了它會讓一個從未產出的東西混進「產報要多久」的母體。
    assert row["draft_completed_at"] is None
    assert row["draft_duration_ms"] is None
    agents = {item["agent"] for item in row["agent_durations"]}
    assert "Format Gate" in agents
    assert "A5" not in agents                  # 沒跑到就不該有紀錄（不是 0 毫秒）


def test_metrics_failure_does_not_block_report_generation(monkeypatch, metrics_env, caplog):
    """驗收條件第 6 條：量測寫不進去時，產報照樣完成，而且不靜默。"""
    import logging

    def boom(*_args, **_kwargs):
        raise RuntimeError("metrics store unavailable")

    # 釘在 `run_metrics._connect`，**不要**打 `run_metrics.db.connect`：
    # 那是共用的 `backend.services.db` 模組物件，patch 它等於把整條產報路徑上
    # 每一個 sqlite 使用者一起弄壞。`bounded_rewrite.save_history()` 是刻意
    # fail-closed 的（存不下證據就不登錄草稿），於是這個測試會因為「另一個元件
    # 照設計拋例外」而紅，看起來像量測沒被隔離。這裡要驗的是**量測 store 壞掉**。
    monkeypatch.setattr(run_metrics, "_connect", boom)
    with caplog.at_level(logging.ERROR):
        result = _run(monkeypatch, {"runId": "M-BROKEN", "source": "real"})

    assert result["stoppedAt"] == "complete"          # 產報不受影響
    assert "metrics store unavailable" in caplog.text  # 但有大聲說


def test_metrics_can_be_switched_off(monkeypatch, metrics_env):
    monkeypatch.setenv("EOC_RUN_METRICS", "off")
    _run(monkeypatch, {"runId": "M-OFF", "source": "real"})
    assert run_metrics.get_run_metric("M-OFF", db_path=metrics_env) is None


# ── 階段 8 code review 後補 ──────────────────────────────────────

def test_a_crashing_agent_still_leaves_a_measurement(monkeypatch, metrics_env):
    """節點拋例外時仍要收束量測（階段 8 code review H-05）。

    少了這一段，當機的那一報會停在「有蒐集開始時間、沒有結束時間」——在報表上與
    「還在跑」長得一模一樣，於是**當機永遠不會出現在失敗統計裡**，失敗率恆為 0。
    """
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch)

    def exploding_a5(_state):
        raise RuntimeError("A5 炸了")

    monkeypatch.setattr(
        "backend.agents.a5_drafting_specialist.a5_drafting_specialist", exploding_a5
    )

    with pytest.raises(RuntimeError, match="A5 炸了"):
        rp.run_pipeline(
            {"data": minimal_data(), "reportSeq": 1, "runId": "M-CRASH", "source": "real"}
        )

    row = run_metrics.get_run_metric("M-CRASH", db_path=metrics_env)
    assert row is not None, "當機的那一報必須留下量測，否則失敗率永遠是 0"
    assert row["attempt_status"] == run_metrics.ATTEMPT_ERROR
    assert row["stopped_at"] == "error"
    assert row["run_ended_at"]
    assert row["draft_completed_at"] is None      # 沒有草稿就不得寫草稿完成時間

    # 炸在哪一關要查得到：還開著的階段以 incomplete 留存。
    agents = {item["agent"]: item for item in row["agent_durations"]}
    assert agents["A5"]["status"] == "incomplete"
    assert agents["A5"]["durationMs"] is None
    assert agents["A4"]["status"] == "done"       # 之前跑完的階段照常保留


def test_retry_of_the_same_run_does_not_keep_the_previous_result(monkeypatch, metrics_env):
    """重試開始時要清掉上一輪的成果（階段 8 code review H-02）。"""
    _run(monkeypatch, {"runId": "M-RERUN", "source": "real"})
    first = run_metrics.get_run_metric("M-RERUN", db_path=metrics_env)
    assert first["stopped_at"] == "complete"

    # 第二輪只跑到 start 就中斷（模擬「重按之後還沒跑完」）。
    run_metrics.start_run(
        "M-RERUN", run_kind="live",
        collection_started_at="2026-09-01T12:00:00+08:00", db_path=metrics_env,
    )
    second = run_metrics.get_run_metric("M-RERUN", db_path=metrics_env)
    assert second["attempt_no"] == 2
    assert second["stopped_at"] is None, "上一輪的 complete 不得留在這一輪"
    assert second["draft_duration_ms"] is None
    assert second["agent_durations"] == []


def test_caller_supplied_collection_start_is_used(monkeypatch, metrics_env):
    """蒐集開始時間以呼叫端提供的為準（階段 8 code review H-01）。

    A1／A2 的取數在 Node 端就開始了，只用 Python 進入點會系統性低估歷時。
    """
    started = (datetime.now().astimezone() - timedelta(seconds=30)).isoformat()
    _run(monkeypatch, {
        "runId": "M-COLLECT", "source": "real", "collectionStartedAt": started,
    })
    row = run_metrics.get_run_metric("M-COLLECT", db_path=metrics_env)
    assert row["collection_started_at"] == started
    collection = next(
        item for item in row["agent_durations"] if item["agent"] == "data_collection"
    )
    assert collection["status"] == "done"
    assert collection["durationMs"] > 0


def test_unmeasured_collection_window_is_labelled_not_faked(monkeypatch, metrics_env):
    """呼叫端沒給蒐集開始時間時，那段要標成 `unmeasured`，不得假裝是 0 秒。"""
    _run(monkeypatch, {"runId": "M-NOCOLLECT", "source": "real"})
    row = run_metrics.get_run_metric("M-NOCOLLECT", db_path=metrics_env)
    collection = next(
        item for item in row["agent_durations"] if item["agent"] == "data_collection"
    )
    assert collection["status"] == "unmeasured"


def test_a_future_collection_start_is_rejected_not_turned_into_negative_time(
    monkeypatch, metrics_env,
):
    """呼叫端給的時間晚於進入點（時鐘不同步）→ 退回進入點並標未量測。

    直接採用會得到**負的**耗時，然後靜靜地把平均值往下拉——一個看起來很快的假數字。
    """
    future = (datetime.now().astimezone() + timedelta(hours=1)).isoformat()
    _run(monkeypatch, {
        "runId": "M-FUTURE", "source": "real", "collectionStartedAt": future,
    })
    row = run_metrics.get_run_metric("M-FUTURE", db_path=metrics_env)
    assert row["collection_started_at"] != future
    assert row["draft_duration_ms"] >= 0
    collection = next(
        item for item in row["agent_durations"] if item["agent"] == "data_collection"
    )
    assert collection["status"] == "unmeasured"


def test_an_unparseable_collection_start_is_rejected(monkeypatch, metrics_env):
    _run(monkeypatch, {
        "runId": "M-BADTIME", "source": "real", "collectionStartedAt": "not-a-time",
    })
    row = run_metrics.get_run_metric("M-BADTIME", db_path=metrics_env)
    assert row["collection_started_at"] != "not-a-time"
    assert row["draft_duration_ms"] >= 0
