"""出動人車（柒章）的三層來源鏈：**Google Sheet 主 → 看板 DB → EMIC A3**。

業務單位 2026-09-20 裁示的來源順位，以及「兩種異常都維持 P3、不擋發布」。

為什麼要單獨一個檔
------------------
`tests/conftest.py` 把 `EOC_DISPATCH_SHEET` 預設關掉了——`fetch_dispatch()` 會去打
真的 docs.google.com，整套測試不該依賴一份線上試算表（那正是 9 個長期紅燈的來源）。
關掉之後 Sheet 這條路徑就沒有人守，所以在這裡把它**明確打開並 stub 掉網路**，
把三層鏈的每一層各釘一個情境。

`test_source_policy_pipeline.py` 守的是 Sheet 不在時的第二、三層（看板→EMIC），
兩個檔合起來才是完整的來源政策。
"""
from __future__ import annotations

import pytest

import backend.scripts.run_pipeline as rp
from backend.services import dispatch_sheet
from tests.integration.test_source_policy_pipeline import (
    _BOARD_STATE,
    _EMIC_TOTAL,
    _patch_board,
    _patch_llm_nodes,
)

# 一份形狀正確的最小 Sheet 解析結果（`parse_values` 的輸出契約）。
# 刻意只放一列＋一個總計列：這個測試要驗的是「用了哪一層來源」，不是表格內容。
_SHEET_SOURCE = {
    "source_system": "GOOGLE_SHEETS",
    "source_mode": "primary",
    "source_locator": "https://docs.google.com/spreadsheets/d/TEST/edit",
    "source_field": "'國軍'!B5",
    "source_record_id": "TEST/0/row-5/sha256-deadbeef",
    "observation_time": "2026-09-20T09:00:00+08:00",
    "fetched_at": "2026-09-20T09:05:00+08:00",
    "workflow_run_id": "",
}


def _fake_sheet(observation_time="2026-09-20T09:00:00+08:00"):
    cols = list(dispatch_sheet.MAIN.values())
    row = {
        "label": "臺東市", "row": 5,
        "numbers": {c: 0 for c in cols},
        "sources": {c: dict(_SHEET_SOURCE) for c in cols},
    }
    total = {
        "label": "來源總計", "row": 21,
        "numbers": {c: 0 for c in cols},
        "sources": {c: dict(_SHEET_SOURCE) for c in cols},
    }
    return {
        "rows": [row, total],
        "sha256": "deadbeef",
        "source_title": "人車裝備通報表（測試）",
        "observation_time": observation_time,
        "fetched_at": "2026-09-20T09:05:00+08:00",
        "conflicts": [],
        "values": [],
    }


@pytest.fixture
def sheet_on(monkeypatch):
    monkeypatch.setenv("EOC_DISPATCH_SHEET", "on")


def test_sheet_available_is_the_primary_source(monkeypatch, sheet_on):
    """第一層：Sheet 讀得到就用 Sheet，看板有沒有料都一樣。"""
    counter = _patch_board(monkeypatch)
    _patch_llm_nodes(monkeypatch)
    monkeypatch.setattr(dispatch_sheet, "fetch_dispatch",
                        lambda **_kw: _fake_sheet())

    result = rp.run_pipeline({"runId": "RUN-SHEET-PRIMARY", "data": {}})

    assert result["stoppedAt"] == "complete"
    assert result["boardEnrichment"]["equipmentDispatchSource"] == "google_sheet"
    assert counter.calls == 0        # Sheet 或看板有料時都不該主動打 EMIC
    assert "柒、出動救災人員及裝備情形" in result["draftReport"]["body"] \
        or result["draftReport"]["body"]  # A5 被 stub 掉時正文是固定字串


def test_sheet_down_falls_back_to_board_not_to_zero(monkeypatch, sheet_on):
    """第二層：Sheet 讀不到 → 退回看板 DB，**看板的鄉鎮明細必須留著**。

    這是 2026-09-20 修掉的那個 bug：原本 except 分支會把 `equipment_dispatch`
    一起 pop 掉並把來源寫死 `none`，等於 Sheet 一斷線柒章就全 0。
    """
    counter = _patch_board(monkeypatch)
    _patch_llm_nodes(monkeypatch)

    def _boom(**_kw):
        raise OSError("connection reset")

    monkeypatch.setattr(dispatch_sheet, "fetch_dispatch", _boom)

    result = rp.run_pipeline({"runId": "RUN-SHEET-DOWN", "data": {}})

    assert result["stoppedAt"] == "complete"
    assert result["boardEnrichment"]["equipmentDispatchSource"] == "board"
    assert counter.calls == 0        # 看板有料，不必打 EMIC
    warning = result["boardEnrichment"]["warning"] or ""
    assert "Google Sheet 讀取失敗" in warning and "看板 DB" in warning

    degradation = next(
        d for d in result["sourceDegradations"] if d.get("from") == "GOOGLE_SHEETS"
    )
    assert degradation["status"] == "fallback_used"
    assert degradation["to"] == "board"

    alarm = next(
        e for e in result["activeErrors"] if e["code"] == "SHEET-DISPATCH-UNAVAILABLE"
    )
    assert alarm["severity"] == "P3"          # 業務單位裁示：不擋發布
    assert alarm["requires_human_review"] is True


def test_sheet_and_board_down_falls_back_to_emic(monkeypatch, sheet_on):
    """第三層：Sheet 與看板都沒有 → EMIC A3 縣級合計補位，來源標 emic。"""
    board = {k: v for k, v in _BOARD_STATE.items() if k != "equipment_dispatch"}
    counter = _patch_board(monkeypatch, board_state=board, emic=_EMIC_TOTAL)
    _patch_llm_nodes(monkeypatch)

    def _boom(**_kw):
        raise ValueError("Google Sheet 未回傳 CSV，請確認分享讀取權限")

    monkeypatch.setattr(dispatch_sheet, "fetch_dispatch", _boom)

    result = rp.run_pipeline({"runId": "RUN-SHEET-EMIC", "data": {}})

    assert counter.calls == 1
    assert result["boardEnrichment"]["equipmentDispatchSource"] == "emic"
    assert "EMIC A3 縣級合計" in (result["boardEnrichment"]["warning"] or "")
    degradation = next(
        d for d in result["sourceDegradations"] if d.get("from") == "GOOGLE_SHEETS"
    )
    assert degradation["status"] == "fallback_used" and degradation["to"] == "emic"


def test_all_three_down_reports_no_source_available(monkeypatch, sheet_on):
    """三層都沒有 → `no_source_available`，**不可與 fallback_used 合併**。

    階段 8 的 `evidence_stats` 把 fallback 分成三桶並釘住這條分界；
    合併會讓「用了備援」與「根本沒來源」在 KPI 上長得一樣。
    """
    board = {k: v for k, v in _BOARD_STATE.items() if k != "equipment_dispatch"}
    counter = _patch_board(monkeypatch, board_state=board, emic=None)
    _patch_llm_nodes(monkeypatch)
    monkeypatch.setattr(dispatch_sheet, "fetch_dispatch",
                        lambda **_kw: (_ for _ in ()).throw(OSError("down")))

    result = rp.run_pipeline({"runId": "RUN-SHEET-ALLDOWN", "data": {}})

    assert counter.calls == 1
    assert result["boardEnrichment"]["equipmentDispatchSource"] == "none"
    degradation = next(
        d for d in result["sourceDegradations"] if d.get("from") == "GOOGLE_SHEETS"
    )
    assert degradation["status"] == "no_source_available"


def test_stale_sheet_is_p3_and_does_not_block(monkeypatch, sheet_on):
    """填報時間逾一天 → 仍採用 Sheet，但掛 P3 提醒（業務單位裁示：不升 P2）。"""
    _patch_board(monkeypatch)
    _patch_llm_nodes(monkeypatch)
    monkeypatch.setattr(
        dispatch_sheet, "fetch_dispatch",
        lambda **_kw: _fake_sheet(observation_time="2026-09-01T09:00:00+08:00"),
    )

    result = rp.run_pipeline({"runId": "RUN-SHEET-STALE", "data": {}})

    assert result["boardEnrichment"]["equipmentDispatchSource"] == "google_sheet"
    alarm = next(
        e for e in result["activeErrors"] if e["code"] == "SHEET-DISPATCH-REVIEW"
    )
    assert alarm["severity"] == "P3"
    assert "逾一天" in alarm["description"]
