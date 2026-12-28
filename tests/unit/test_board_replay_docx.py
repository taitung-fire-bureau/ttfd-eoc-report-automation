"""board_replay_generate --docx（md 產完套 Word 範本）單元測試。

不碰真實看板資料：build_state / compose_markdown 以假件替換，
輸出全部導到 tmp_path；_render_docx 走真 renderer + 真範本（範本A_自動編號）。
"""
from __future__ import annotations

import pytest
from docx import Document

from backend.scripts import board_replay_generate as brg


@pytest.fixture()
def sandboxed(monkeypatch, tmp_path):
    """把 generate() 的輸出根目錄與資料組裝換成 tmp/假件。"""
    monkeypatch.setattr(brg, "ROOT", tmp_path)
    monkeypatch.setattr(brg, "EVENT_DIR", tmp_path / "事件")
    monkeypatch.setattr(
        brg.board_export, "build_state",
        lambda tables, event, seq, dedup_latest=True: {"report_time": "2024-10-02 15:00"},
    )
    monkeypatch.setattr(
        brg, "compose_markdown",
        lambda state, narrative=None: "# 壹、災害狀況\n\n測試內文一段。\n",
    )
    monkeypatch.setattr(brg, "_build_narrative", lambda state, event: None)
    return tmp_path


def test_generate_default_no_docx(sandboxed):
    sp, mp, dp = brg.generate({}, "測試", 1)
    assert sp.exists() and mp.exists()
    assert dp is None
    assert not mp.with_suffix(".docx").exists()


def test_generate_docx_renders_next_to_md(sandboxed):
    sp, mp, dp = brg.generate({}, "測試", 1, docx=True)
    assert dp is not None and dp.exists()
    assert dp.parent == mp.parent and dp.stem == mp.stem and dp.suffix == ".docx"
    texts = [p.text for p in Document(str(dp)).paragraphs if p.text.strip()]
    assert any("災害狀況" in t for t in texts)
    assert any("測試內文一段" in t for t in texts)


def test_render_docx_helper_roundtrip(tmp_path):
    md = tmp_path / "seq_01.md"
    md.write_text("# 壹、開設狀況\n\n二級開設。\n", encoding="utf-8")
    out = brg._render_docx(md)
    assert out == md.with_suffix(".docx") and out.exists()
    assert any("二級開設" in p.text for p in Document(str(out)).paragraphs)
