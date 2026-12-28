from __future__ import annotations

import hashlib
import json
import pathlib
from pathlib import Path

import pytest
from docx import Document

from backend.scripts import board_query
from backend.scripts import board_replay_generate as brg
from backend.services import draft_manifest, report_store

# 階段 6 code review H-01：
#
# `render_docx` 原本直接 render 呼叫端傳來的 `md`。發布閘查的是 `workflowRunId`，
# render 的卻是另一個由 request body 給的字串，兩者從未比對——一份已核可的 run_id
# 因此等於「任意內容可正式發布」的通行證。
#
# 現在內容**只**取自資料庫裡那份不可變的核可產物；`md` 只是一致性宣告。
# 這份測試守住新契約。

APPROVED_MD = """# Test Report

| Field | Value |
| --- | --- |
| Rain | 10 |
"""

SOURCE = {
    "source_system": "MANUAL",
    "source_mode": "manual",
    "source_locator": "人工輸入表單",
    "source_field": "rainfall_1hr",
    "source_record_id": "MANUAL-001",
    "observation_time": "2026-08-26T09:00:00+08:00",
    "fetched_at": "2026-08-26T09:01:00+08:00",
    "fallback_reason": None,
    "workflow_run_id": "RUN-BOARD-QUERY-001",
}


@pytest.fixture()
def approved_run(monkeypatch, tmp_path):
    """建一份「已通過檢核且已核可、內容為 APPROVED_MD」的報，導向 tmp DB。"""
    monkeypatch.setattr(brg, "EVENT_DIR", tmp_path / "events")
    db_path = tmp_path / "eoc.sqlite"
    monkeypatch.setenv("EOC_SQLITE_PATH", str(db_path))

    run_id = "RUN-BOARD-QUERY-001"
    report_store.upsert_report(
        run_id, event="測試事件", event_key="測試事件", report_seq=1,
        status="awaiting_review", validation_status="passed",
        publication_blocked=False, db_path=db_path,
    )
    # 階段 7 P0-A：核可前必須有「這一報的系統產出」可比對，正式流程裡這筆由
    # run_pipeline 寫入。這個 fixture 沒跑 pipeline，補上等效的一步。
    draft_manifest.record_draft(run_id, APPROVED_MD, db_path=db_path)
    report_store.approve_report(
        run_id, actor="reviewer1", content=APPROVED_MD, db_path=db_path,
    )
    return run_id


def test_render_docx_action_writes_template_docx_to_tmp_path(approved_run, tmp_path):
    result = board_query.handle({
        "action": "render_docx",
        "md": APPROVED_MD,          # 一致性宣告：與核可版本相同
        "workflowRunId": approved_run,
        "sources": [SOURCE],
    })

    assert result["ok"] is True
    docx_path = Path(result["docx_path"])
    assert docx_path.exists()
    assert docx_path.suffix == ".docx"
    assert docx_path.parent == tmp_path / "events" / "homepage" / "_db_output"
    # 檔名綁核可版本與 run_id 雜湊，同一天再輸出一次不會覆寫掉前一份正式公文。
    assert "_v1" in docx_path.stem
    # 而且看得出是哪個事件的第幾報（承辦人一次下載多報時要能分辨）。
    assert docx_path.stem.startswith("測試事件_第01報_")
    assert result["approved_version"] == 1
    assert result["content_sha256"]
    assert result["artifact_sha256"]

    props = json.loads(Document(str(docx_path)).core_properties.comments)
    assert props["workflow_run_id"] == "RUN-BOARD-QUERY-001"
    assert props["source_count"] == 1
    sidecar = Path(f"{docx_path}.sources.json")
    assert json.loads(sidecar.read_text(encoding="utf-8")) == [SOURCE]


def test_render_docx_refuses_content_that_was_not_approved(approved_run):
    """H-01 的核心：已核可的 run 不是「任意內容的通行證」。"""
    result = board_query.handle({
        "action": "render_docx",
        "md": "# 處置報告\n\n壹、災情簡要\n本轄無災情。",
        "workflowRunId": approved_run,
    })

    assert result["ok"] is False
    assert result["reason_code"] == "CONTENT_MISMATCH"
    assert result["approved_sha256"] != result["declared_sha256"]


def test_render_docx_renders_the_approved_bytes_not_the_declared_ones(approved_run, tmp_path):
    """宣告內容與核可內容一致時，輸出的仍是資料庫那一份（不是呼叫端那個字串）。

    這裡用「只差一個換行」的宣告：canonical 化後 SHA 相同，所以會放行；
    真正被寫進 .md 的必須是資料庫裡的 canonical 版本。
    """
    result = board_query.handle({
        "action": "render_docx",
        "md": APPROVED_MD.replace("\n", "\r\n"),
        "workflowRunId": approved_run,
    })

    assert result["ok"] is True
    md_path = Path(result["docx_path"]).with_suffix(".md")
    assert md_path.read_text(encoding="utf-8") == APPROVED_MD


def test_render_docx_requires_a_run_id():
    result = board_query.handle({"action": "render_docx", "md": APPROVED_MD})

    assert result["ok"] is False
    assert result["reason_code"] == "MISSING_RUN_ID"


def test_render_docx_refuses_a_run_that_was_never_approved(monkeypatch, tmp_path):
    monkeypatch.setattr(brg, "EVENT_DIR", tmp_path / "events")
    db_path = tmp_path / "eoc.sqlite"
    monkeypatch.setenv("EOC_SQLITE_PATH", str(db_path))
    report_store.upsert_report(
        "RUN-NOT-APPROVED", status="awaiting_review", validation_status="passed",
        publication_blocked=False, db_path=db_path,
    )

    result = board_query.handle({
        "action": "render_docx",
        "md": APPROVED_MD,
        "workflowRunId": "RUN-NOT-APPROVED",
    })

    assert result["ok"] is False
    assert result["reason_code"] == "NOT_APPROVED"
    assert result["errorType"] == "business"
    assert result["errorCode"] == "VALIDATION_ERROR"
    assert "人工核可" in result["error"]


def test_render_docx_is_idempotent_and_never_overwrites(approved_run):
    """同一 (run, version) 內容不可變 → 第二次呼叫沿用既有檔案，不重產也不覆寫。"""
    first = board_query.handle({
        "action": "render_docx", "md": APPROVED_MD, "workflowRunId": approved_run,
    })
    second = board_query.handle({
        "action": "render_docx", "md": APPROVED_MD, "workflowRunId": approved_run,
    })

    assert first["reused"] is False
    assert second["reused"] is True
    assert second["docx_path"] == first["docx_path"]
    assert second["artifact_sha256"] == first["artifact_sha256"]


# ═══════════════════════════════════════════════════════════════
# P0-B：並行 render 不得互相覆寫
# ═══════════════════════════════════════════════════════════════

class TestAtomicClaim:
    """`_claim_atomically` 的兩個語意：先到先贏、輸的一方絕不覆寫。"""

    def test_first_writer_wins(self, tmp_path):
        src = tmp_path / "src.bin"
        src.write_bytes(b"A")
        dst = tmp_path / "final.bin"

        assert board_query._claim_atomically(src, dst) is True
        assert dst.read_bytes() == b"A"
        assert not src.exists()

    def test_loser_does_not_overwrite(self, tmp_path):
        dst = tmp_path / "final.bin"
        dst.write_bytes(b"A")          # 先到者的成品
        src = tmp_path / "src.bin"
        src.write_bytes(b"B")          # 後到者的成品

        assert board_query._claim_atomically(src, dst) is False
        assert dst.read_bytes() == b"A", "後到者不得覆寫先到者"


def test_concurrent_render_never_overwrites_the_winner(approved_run, monkeypatch):
    """模擬競態：我們正在 render 的同時，另一個行程先把成品放上去了。

    這是舊實作真正會壞的地方——舊版是「看檔案不在 → render → os.replace」，
    兩邊都會通過那個 exists() 檢查，於是後者靜默覆寫前者。DOCX 的 zip 內含時間戳，
    兩次 render 的 bytes 不同，結果就是帳本記 A 的 SHA、磁碟上是 B。
    """
    from backend.scripts import board_replay_generate

    real_render = board_replay_generate._render_docx
    rival_bytes = b"PK\x03\x04rival-docx-produced-by-another-process"

    def render_then_rival_finishes_first(md_path, docx_name, **kwargs):
        result = real_render(md_path, docx_name, **kwargs)
        # 我們 render 完、還沒搬過去的空檔，對手先把它放上去了。
        target = board_replay_generate.EVENT_DIR / "homepage" / "_db_output" / docx_name
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_bytes(rival_bytes)
        return result

    monkeypatch.setattr(
        board_replay_generate, "_render_docx", render_then_rival_finishes_first
    )

    out = board_query.handle({
        "action": "render_docx", "md": APPROVED_MD, "workflowRunId": approved_run,
    })

    assert out["ok"] is True
    assert out["reused"] is True, "搶輸就該沿用對手的成品，不是覆寫它"
    assert pathlib.Path(out["docx_path"]).read_bytes() == rival_bytes
    # 回報的 SHA 必須是**磁碟上實際那份**的 SHA，否則憑證會指向不存在的內容。
    assert out["artifact_sha256"] == hashlib.sha256(rival_bytes).hexdigest()
