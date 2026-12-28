"""W3 接線：正式產報路徑真的會把跨報基準寫進帳本，下一報真的讀得到。

為什麼不用 `inspect.getsource` 比對字串（`test_value_source_gate_pipeline.py`
那種寫法）：階段 8 的教訓是那類測試會被重構整批打破，而且它只證明「原始碼裡
有這一行」，證明不了「跑起來真的寫進去了」。這裡跑**真正的** `run_pipeline()`，
只把外面的世界（看板、EMIC、LLM）換掉，然後直接查 SQLite。

涵蓋三件事：
1. 產報後 `reports.payload.cross_report_baseline` 真的有值，且沒蓋掉數值檢核摘要
2. 把那一行刪掉就會紅——所以驗的是效果不是形狀
3. 下一報的 X1 真的以帳本基準比對（而不是前端送來的 previousDState）
"""
from __future__ import annotations

import os
import sqlite3

import pytest

import backend.scripts.run_pipeline as rp
from backend.services import cross_report_checks
from tests.failure_injection._harness import (
    CLEAN_BODY_NO_NUMBERS,
    minimal_data,
    patch_ai_nodes,
    patch_board,
    stub_a5,
)


def _ledger_path() -> str:
    """conftest 的 autouse fixture 已把它指到本次測試專屬的 tmp。"""
    path = os.environ.get("EOC_SQLITE_PATH")
    assert path, "conftest 應已設定 EOC_SQLITE_PATH；沒有的話這個測試會寫到正式庫"
    return path


def _payload_of(run_id: str) -> dict:
    import json

    with sqlite3.connect(_ledger_path()) as conn:
        row = conn.execute(
            "SELECT payload FROM reports WHERE run_id = ?", (run_id,)).fetchone()
    assert row, f"帳本查無 {run_id}"
    return json.loads(row[0] or "{}")


def _stub_a4_with_cumulative(monkeypatch) -> None:
    """A4 要載入向量嵌入模型（離線跑不動），但**不能沿用 `_harness.stub_a4`**。

    那支回的 `d_state_vector` 只有 `{"rainfall": {}}`，沒有 `cumulative`，
    於是「基準沒存進去」看起來像程式沒接線，其實是 stub 沒給料——測到 stub 自己。
    這裡照正式 A4 的做法（`a4_context_manager.py:89`）呼叫**真的**
    `extract_cumulative_snapshot`，形狀才跟正式產報一致。
    """
    from backend.agents.a4_context_manager import a4_context_manager  # noqa: F401
    from backend.services.cross_report_checks import extract_cumulative_snapshot
    from tests.failure_injection._harness import valid_evidence_chunk

    def _fake_a4(state):
        raw_evidence = state.get("raw_evidence") or []
        return {
            "d_state_vector": {
                "rainfall": {},
                "cumulative": extract_cumulative_snapshot(state, raw_evidence),
                "report_observation_time": "2026-08-27T09:00:00+08:00",
            },
            "diff_log": [],
            "evidence_chunks": [valid_evidence_chunk()],
            "degradation_report": {"fallback_used": False},
        }

    monkeypatch.setattr(
        "backend.agents.a4_context_manager.a4_context_manager", _fake_a4)


@pytest.fixture
def _offline_pipeline(monkeypatch):
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    _stub_a4_with_cumulative(monkeypatch)
    stub_a5(monkeypatch, body=CLEAN_BODY_NO_NUMBERS)


def test_run_pipeline_persists_cross_report_baseline(_offline_pipeline):
    """產報跑完，帳本裡就要有下一報比得了的基準。

    把 `run_pipeline` 裡那一行 `record_cross_report_baseline(...)` 刪掉，
    這條就會紅——這正是它與原始碼字串比對的差別。
    """
    result = rp.run_pipeline(
        {"data": minimal_data(), "reportSeq": 1, "runId": "W3-WIRE-1"})
    assert result["stoppedAt"] == "complete"

    payload = _payload_of("W3-WIRE-1")
    baseline = payload.get("cross_report_baseline")
    assert baseline is not None, "正式產報路徑沒有保存跨報基準，下一報只能 skip"
    assert "cumulative" in baseline
    # W4（commit 06c2dc6）的同款坑：payload 不 merge 就會整份蓋掉
    assert "numeric_validation" in payload, "跨報基準不得蓋掉數值檢核摘要"


def test_baseline_only_readable_after_approval(_offline_pipeline):
    """存進去 ≠ 下一報就能用：沒核可的報不得當基準（需求 3 已成立的那把尺）。"""
    rp.run_pipeline({"data": minimal_data(), "reportSeq": 1, "runId": "W3-WIRE-2"})

    from backend.services import report_store

    event_key = _payload_of("W3-WIRE-2") and None  # 只為確保報已入帳
    del event_key
    with sqlite3.connect(_ledger_path()) as conn:
        key = conn.execute(
            "SELECT event_key FROM reports WHERE run_id = ?", ("W3-WIRE-2",)).fetchone()[0]

    assert report_store.get_approved_cross_report_baseline(key, 2) is None, \
        "未核可的報不得成為下一報的跨報基準"


def test_x1_skip_reason_names_the_missing_approval(_offline_pipeline):
    """沒有合格基準時，skip 理由要指向「沒核可」而不是「前端沒存快照」。

    查錯地方的成本很高：改基準來源之前，這裡回的是 `no_previous_snapshot`。
    """
    rp.run_pipeline({"data": minimal_data(), "reportSeq": 1, "runId": "W3-WIRE-3"})
    with sqlite3.connect(_ledger_path()) as conn:
        key = conn.execute(
            "SELECT event_key FROM reports WHERE run_id = ?", ("W3-WIRE-3",)).fetchone()[0]

    out = cross_report_checks.run_cross_report_checks(
        {"report_seq": 2, "event_name": key,
         "evacuation_rows": [{"鄉鎮市": "臺東市", "累計撤離": 5}]},
        [], None)

    assert out["errors"] == []
    assert {skip["reason"] for skip in out["skips"]} == {
        cross_report_checks.SKIP_NO_APPROVED_BASELINE}
