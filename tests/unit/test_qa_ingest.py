# -*- coding: utf-8 -*-
"""qa_ingest CLI 參數化測試（DEVLOG-034 後續）。

不碰真 PPTX / 嵌入模型：把 build_kb 換成 spy，只驗 main() 的參數接線。
"""
from pathlib import Path

from backend.scripts import qa_ingest


def _run_main(monkeypatch, argv):
    monkeypatch.setattr("sys.argv", ["qa_ingest", "--source", "pptx", *argv])
    captured = {}

    def _spy(**kwargs):
        captured.update(kwargs)
        return {"chunks": []}

    monkeypatch.setattr(qa_ingest, "build_kb", _spy)
    rc = qa_ingest.main()
    return rc, captured


def test_main_forwards_cli_args_to_build_kb(monkeypatch, tmp_path):
    pptx = tmp_path / "src.pptx"
    pptx.write_bytes(b"x")
    out = tmp_path / "kb.json"
    cache = tmp_path / "cache.json"

    rc, captured = _run_main(
        monkeypatch,
        ["--source-pptx", str(pptx), "--out", str(out), "--cache", str(cache),
         "--force", "--no-enrich"],
    )

    assert rc == 0
    assert captured["enrich"] is False
    assert captured["force"] is True
    assert Path(captured["source_pptx"]) == pptx
    assert Path(captured["out"]) == out
    assert Path(captured["cache"]) == cache


def test_main_defaults_preserve_existing_paths(monkeypatch, tmp_path):
    """不帶路徑參數時，build_kb 仍收到模組預設路徑（行為不破壞）。"""
    pptx = tmp_path / "src.pptx"
    pptx.write_bytes(b"x")
    rc, captured = _run_main(monkeypatch, ["--source-pptx", str(pptx)])
    assert rc == 0
    assert captured["enrich"] is True
    assert captured["force"] is False
    assert Path(captured["out"]) == qa_ingest.KB_PATH
    assert Path(captured["cache"]) == qa_ingest.CACHE_PATH


def test_main_returns_1_when_source_pptx_missing(monkeypatch, tmp_path):
    missing = tmp_path / "nope.pptx"
    called = {"n": 0}
    monkeypatch.setattr(qa_ingest, "build_kb", lambda **k: called.__setitem__("n", called["n"] + 1))
    monkeypatch.setattr("sys.argv", ["qa_ingest", "--source", "pptx", "--source-pptx", str(missing)])
    assert qa_ingest.main() == 1
    assert called["n"] == 0
