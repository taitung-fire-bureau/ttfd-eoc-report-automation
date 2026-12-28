# -*- coding: utf-8 -*-
"""QA KB 版本治理測試（DEVLOG-034 後續）。

不依賴真 PPTX / 嵌入模型：用臨時 KB json 驗 metadata helper，
用臨時檔驗 source_file_hash 可被產生。
"""
import json

from backend.services.qa import kb as kb_mod
from backend.scripts import qa_ingest


def _write_kb(tmp_path):
    payload = {
        "version": 1,
        "ingest_version": 2,
        "source": "EMIC2.0.pptx",
        "source_file_hash": "a" * 64,
        "model": "fake-embed",
        "embedding_model": "fake-embed",
        "built_at": "2026-06-13T10:00:00",
        "chunks": [
            {"slide": 3, "title": "登入", "text": "...", "content_hash": "h1", "vector": [1.0]},
            {"slide": 7, "title": "通報", "text": "...", "content_hash": "h2", "vector": [0.0]},
        ],
    }
    p = tmp_path / "qa_kb.json"
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return p


def test_load_kb_still_returns_chunks(tmp_path):
    p = _write_kb(tmp_path)
    chunks = kb_mod.load_kb(p)
    assert [c["slide"] for c in chunks] == [3, 7]


def test_load_kb_metadata_has_governance_keys_without_chunks(tmp_path):
    p = _write_kb(tmp_path)
    meta = kb_mod.load_kb_metadata(p)
    assert "chunks" not in meta
    for key in ("ingest_version", "source_file_hash", "embedding_model", "built_at"):
        assert key in meta, f"metadata 缺鍵 {key}"
    assert meta["ingest_version"] == 2
    assert len(meta["source_file_hash"]) == 64


def test_load_kb_payload_contains_both(tmp_path):
    p = _write_kb(tmp_path)
    payload = kb_mod.load_kb_payload(p)
    assert payload["chunks"] and payload["ingest_version"] == 2


def test_sha256_file_generates_64_hex(tmp_path):
    f = tmp_path / "fake.pptx"
    f.write_bytes(b"fake pptx bytes")
    digest = qa_ingest._sha256_file(f)
    assert len(digest) == 64 and all(c in "0123456789abcdef" for c in digest)


def test_qa_query_reexports_kb_helpers():
    """back-compat：舊路徑 backend.scripts.qa_query 仍可取到新 helper（同一物件）。"""
    from backend.scripts import qa_query
    from backend.services import qa as qa_pkg

    assert qa_query.load_kb_payload is qa_pkg.load_kb_payload
    assert qa_query.load_kb_metadata is qa_pkg.load_kb_metadata
