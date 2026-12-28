# -*- coding: utf-8 -*-
"""QA FastAPI sidecar 單元測試（T7，DEVLOG-035）。

不載真 KB / 真模型 / 真 LLM：monkeypatch load_kb_payload、_load_model、call_llm，
直接呼叫端點函式（不經 HTTP，故不需 httpx/TestClient）。驗 /health /meta /qa 三端點，
與「向量不可信 → 剝向量降級純關鍵字」。
"""
import secrets
import json

import pytest

pytest.importorskip("fastapi")

from backend.config import settings
from backend.services.qa import server


class _FakeModel:
    """登入相關問句 → 對齊向量 [1,0]；其餘 → 正交 [0,1]（控制 cosine）。"""

    def encode(self, q):
        return [1.0, 0.0] if "登入" in q else [0.0, 1.0]


def _fake_payload(embedding_model=None):
    return {
        "ingest_version": 3,
        "embedding_model": embedding_model or settings.EMBEDDING_MODEL,
        "source": "EMIC2.0.pptx",
        "built_at": "2026-06-13T08:37:00",
        "chunks": [
            {
                "slide": 5, "title": "登入", "text": "輸入帳號密碼登入 EMIC 系統",
                "enriched_text": "", "vector": [1.0, 0.0],
                "tokens": ["登入", "帳號", "密碼", "emic", "系統"],
            },
        ],
    }


@pytest.fixture(autouse=True)
def _reset_state():
    server._STATE.update({"chunks": [], "meta": {}, "model": None, "vectors_trusted": True})
    yield


def _boot(monkeypatch, embedding_model=None):
    monkeypatch.setattr(server, "load_kb_payload", lambda: _fake_payload(embedding_model))
    monkeypatch.setattr(server, "_load_model", lambda: _FakeModel())
    import backend.services.qa.answering as answering
    monkeypatch.setattr(answering, "call_llm", lambda _s, _u: "請輸入帳密登入。（出處：第 5 頁）")
    server._startup()


def test_health_and_meta(monkeypatch):
    _boot(monkeypatch)
    h = server.health()
    assert h["ok"] is True and h["kb_loaded"] is True and h["model_loaded"] is True
    # /health fingerprint：含 KB 版本指紋欄位，方便比對 sidecar 與 fallback spawn 讀到的 KB。
    assert h["vectors_trusted"] is True
    assert h["chunkCount"] == 1
    assert h["ingest_version"] == 3
    assert h["embedding_model"] == settings.EMBEDDING_MODEL
    assert "source_file_hash" in h  # 欄位必在（此 fixture 無此 key → None，仍以 None 容錯回傳）
    m = server.meta()
    assert m["success"] is True
    assert m["meta"]["chunkCount"] == 1 and m["meta"]["ingest_version"] == 3
    assert "chunks" not in m["meta"]


def test_qa_matches_and_answers(monkeypatch):
    _boot(monkeypatch)
    r = server.qa(server.QaRequest(question="如何登入 EMIC"))
    assert r["ok"] is True and r["matched"] is True and r["degraded"] is False
    assert "登入" in r["answer"]
    assert r["sources"][0]["slide"] == 5


def test_qa_off_topic_refuses(monkeypatch):
    _boot(monkeypatch)
    r = server.qa(server.QaRequest(question="今天晚餐吃什麼"))
    assert r["matched"] is False


def test_qa_empty_question(monkeypatch):
    _boot(monkeypatch)
    assert server.qa(server.QaRequest(question="   "))["ok"] is False


def test_embedding_model_mismatch_strips_vectors(monkeypatch):
    """KB 嵌入模型與 runtime 不一致 → vectors_trusted=False，chunk 向量被剝除。"""
    _boot(monkeypatch, embedding_model="some-other-model")
    assert server.health()["vectors_trusted"] is False
    assert "vector" not in server._STATE["chunks"][0]


# --- 內部 token 鑑權（QA_SIDECAR_TOKEN）---------------------------------------
# require_sidecar_token 是 FastAPI 依賴，只在 HTTP 層執行；故既有「直接呼叫端點函式」的
# 測試（上方）一律不帶 token 也通過 = token 未設定時開發體驗不變的回歸保證。
from fastapi import HTTPException  # noqa: E402


def test_token_unset_allows(monkeypatch):
    """未設 QA_SIDECAR_TOKEN → 放行（缺 header 也不擋）。"""
    monkeypatch.delenv("QA_SIDECAR_TOKEN", raising=False)
    assert server._token_error(None) is None
    assert server.require_sidecar_token(x_qa_sidecar_token=None) is None


def test_token_set_missing_header_rejected(monkeypatch):
    """設了 token 但缺 header → 403。"""
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("QA_SIDECAR_TOKEN", token)
    assert server._token_error(None)["status"] == 403
    with pytest.raises(HTTPException) as ei:
        server.require_sidecar_token(x_qa_sidecar_token=None)
    assert ei.value.status_code in (401, 403)


def test_token_set_wrong_header_rejected(monkeypatch):
    """設了 token 但 header 不符 → 403。"""
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("QA_SIDECAR_TOKEN", token)
    with pytest.raises(HTTPException) as ei:
        server.require_sidecar_token(x_qa_sidecar_token=secrets.token_urlsafe(32))
    assert ei.value.status_code in (401, 403)


def test_token_set_correct_header_allows(monkeypatch):
    """設了 token 且 header 相符 → 放行（/qa /meta 正常服務）。"""
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("QA_SIDECAR_TOKEN", token)
    assert server._token_error(token) is None
    assert server.require_sidecar_token(x_qa_sidecar_token=token) is None


def test_token_correct_then_qa_answers(monkeypatch):
    """token 相符後 /qa 仍正常回答（依賴放行 → 端點邏輯不變）。"""
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("QA_SIDECAR_TOKEN", token)
    _boot(monkeypatch)
    server.require_sidecar_token(x_qa_sidecar_token=token)  # 不拋 = 放行
    r = server.qa(server.QaRequest(question="如何登入 EMIC"))
    assert r["ok"] is True and r["matched"] is True


def test_internal_exception_handler_redacts_diagnostics(caplog):
    secret_detail = 'PermissionError: /srv/private/qa.sqlite'
    # This handler has no I/O; avoid Windows event-loop socket setup in offline unit tests.
    coroutine = server.internal_error_response(None, PermissionError(secret_detail))
    with pytest.raises(StopIteration) as completed:
        coroutine.send(None)
    response = completed.value.value
    assert response.status_code == 500
    payload = json.loads(response.body)
    assert payload['errorCode'] == 'INTERNAL_ERROR'
    assert secret_detail not in response.body.decode('utf-8')
    assert secret_detail in caplog.text
