"""真實 pipeline 產出的草稿，必須能通過核可的草稿出處守門。

**為什麼要有這一支**（階段 7 第三輪 review 的啟示）：
P0-A 的守門測試都是「偽造的正文會被擋下」——那是反向。反向全綠並不能證明
**正向走得通**：pipeline 記進 manifest 的字串，與回傳給前端、最後送去核可的
那一份，中間只要有任何一段被改寫（補 banner、正規化換行、重組 dict），
承辦人就會在核可時吃 409，而所有既有測試都不會紅。

這正是階段 7 打破 13 個整合測試卻沒被發現的同一類問題：守門加上去了，
卻沒有人驗「正常流程還走得過去」。9/22 成果展走的就是這條正向路徑。

A5／Agent B 的 LLM 呼叫沿用失敗注入的 harness 換掉（只換 LLM 本身），
其餘一律走真的程式碼——否則就變成 stub 自己在演。
"""
from __future__ import annotations

import pytest

from backend.scripts import run_pipeline as rp
from backend.services.draft_manifest import DraftMismatch, verify_draft_provenance
from tests.failure_injection._harness import (
    minimal_data,
    patch_ai_nodes,
    patch_board,
    stub_a4,
    stub_a5,
)

CLEAN_DRAFT = "壹、災情概況\n本轄計 0 件。\n"


@pytest.fixture
def ledger_db(tmp_path, monkeypatch):
    """報告帳本／稽核帳本一律導 tmp——開發機 `data/` 底下是真實資料。"""
    path = tmp_path / "eoc.sqlite"
    monkeypatch.setenv("EOC_SQLITE_PATH", str(path))
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    monkeypatch.setenv("EOC_RUN_LEDGER", "on")
    return path


def _run(monkeypatch, run_id: str) -> dict:
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch)
    stub_a5(monkeypatch, body=CLEAN_DRAFT)
    return rp.run_pipeline(
        {"data": minimal_data(), "reportSeq": 1, "runId": run_id}
    )


def test_pipeline_records_a_manifest_for_the_draft_it_returns(monkeypatch, ledger_db):
    """產報當下就要在伺服器端留下這份草稿，否則之後一律無從核可。"""
    result = _run(monkeypatch, "APPROVABLE-001")

    assert result["draftManifest"] is not None, (
        "pipeline 沒有寫下草稿 manifest——之後的核可會被 fail-closed 擋死"
    )
    assert (result.get("draftReport") or {}).get("body"), "pipeline 沒有回傳草稿正文"


def test_the_returned_draft_passes_the_approval_provenance_gate(monkeypatch, ledger_db):
    """正向路徑：回傳給前端的那一份，原樣送去核可必須通過。

    首頁是把 `result.draftReport` 原樣塞進 `/api/hitl/sessions`（`index.js`），
    核可時 `extractApprovedContent()` 取的就是 `draftReport.body`，
    所以這裡驗的字串與正式流程送出的完全一致。
    """
    result = _run(monkeypatch, "APPROVABLE-002")
    body = result["draftReport"]["body"]

    # 不得丟 DraftMismatch——丟了就代表承辦人在真實流程會吃 409。
    verify_draft_provenance("APPROVABLE-002", body)


def test_a_body_that_was_not_produced_by_this_run_is_still_refused(monkeypatch, ledger_db):
    """反向仍要擋：正向測試不能是因為守門根本沒作用才通過的。"""
    result = _run(monkeypatch, "APPROVABLE-003")
    tampered = result["draftReport"]["body"] + "\n（承辦人自行加註的一行）"

    with pytest.raises(DraftMismatch):
        verify_draft_provenance("APPROVABLE-003", tampered)
