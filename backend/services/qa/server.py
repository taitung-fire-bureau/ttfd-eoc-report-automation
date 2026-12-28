# -*- coding: utf-8 -*-
"""教育訓練 QA 機器人 — FastAPI 常駐 sidecar（T7，DEVLOG-035）。

啟動時一次載入 KB payload + SentenceTransformer 常駐記憶體；之後每個請求只做檢索 + LLM，
不再每問 spawn 新 Python 進程重載模型（解 spawn-per-request 的冷啟動 5–15s 與併發成本）。
`/api/qa` 會優先打這個 sidecar；不可達 → 自動 fallback 現行 spawn（零停機，spawn 路徑保留）。

啟動（專案根目錄）：
    .venv\\Scripts\\python.exe -m uvicorn backend.services.qa.server:app --host 127.0.0.1 --port 8100

端點：
    GET  /health → fingerprint（kb_loaded/model_loaded/vectors_trusted/chunkCount/
                   source_file_hash/ingest_version/embedding_model/
                   rerank_enabled/rerank_loaded/rerank_model）；**不需 token**，供 probe
    GET  /meta   → {"success", "meta": {... + chunkCount}}（同 load_kb_metadata）；受 token 保護
    POST /qa     → {"question": "..."} → 同 answer_question 回傳 schema
                   （ok/matched/degraded/answer/sources）；受 token 保護

內部鑑權（可選）：設 QA_SIDECAR_TOKEN → /qa 與 /meta 必須帶 header `x-qa-sidecar-token`，
不符回 403；未設則維持開發體驗（不擋）。/health 永遠免 token，方便 readiness/liveness。

降級：模型載不起來 / KB 向量與 runtime 嵌入模型不一致 → 自動走純關鍵字（不開天窗）。
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any, Optional, TypedDict

ROOT = Path(__file__).resolve().parents[3]

# 嵌入模型強制離線（同 retrieval）；放在載模型前生效。
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

from fastapi import Depends, FastAPI, Header, HTTPException  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from backend.utils.public_errors import UserFacingError, public_error  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from backend.services.qa.answering import answer_question  # noqa: E402
from backend.services.qa.kb import load_kb_payload  # noqa: E402
from backend.services.qa.retrieval import vectors_match_runtime  # noqa: E402

app = FastAPI(title="QA sidecar", version="1.0")


@app.exception_handler(Exception)
async def internal_error_response(_request, error):
    return JSONResponse(status_code=500, content={"ok": False, **public_error(error)})
logger = logging.getLogger(__name__)

# 常駐狀態（startup 載一次）
class _SidecarState(TypedDict):
    chunks: list[dict]
    meta: dict
    model: Any            # SentenceTransformer | None（載不起來為 None；避免 union-attr）
    vectors_trusted: bool


_STATE: _SidecarState = {"chunks": [], "meta": {}, "model": None, "vectors_trusted": True}

# header 名稱（lowercase；HTTP header 大小寫不敏感）
SIDECAR_TOKEN_HEADER = "x-qa-sidecar-token"


class QaRequest(BaseModel):
    question: str


def _token_error(provided: Optional[str]) -> Optional[dict]:
    """純函式：依 QA_SIDECAR_TOKEN 決定是否放行。

    回 None = 放行（未設 token 的開發模式，或 token 相符）；
    回 {"status", "detail"} = 拒絕（已設 token 但 header 缺漏 / 不符）。
    """
    expected = (os.getenv("QA_SIDECAR_TOKEN") or "").strip()
    if not expected:
        return None  # 未設定 → 維持開發體驗，不擋
    if (provided or "").strip() != expected:
        return {"status": 403, "detail": "invalid or missing sidecar token"}
    return None


def require_sidecar_token(
    x_qa_sidecar_token: Optional[str] = Header(default=None),
) -> None:
    """FastAPI 依賴：保護 /qa 與 /meta。僅在 HTTP 層執行，直接呼叫端點函式不受影響。"""
    err = _token_error(x_qa_sidecar_token)
    if err:
        raise HTTPException(status_code=err["status"], detail=err["detail"])


def _load_model():
    """載入與 A4 同款嵌入模型（settings.EMBEDDING_MODEL）。失敗交由呼叫端降級。"""
    from sentence_transformers import SentenceTransformer

    from backend.config import settings

    return SentenceTransformer(settings.EMBEDDING_MODEL)


def _encode(question: str):
    """以常駐模型編碼問句；模型不可用 → 拋例外讓 hybrid_retrieve 降級純關鍵字。"""
    model = _STATE["model"]
    if model is None:
        raise RuntimeError("embedding model unavailable")
    raw = model.encode(question)
    return raw.tolist() if hasattr(raw, "tolist") else list(raw)


def _startup() -> None:
    """載入 KB + 模型常駐；嵌入模型與 KB 不一致 → 剝向量降級純關鍵字。"""
    payload = load_kb_payload()
    chunks = payload.get("chunks", [])
    trusted = vectors_match_runtime(payload)
    if not trusted:
        for c in chunks:
            c.pop("vector", None)
    _STATE["chunks"] = chunks
    _STATE["meta"] = {k: v for k, v in payload.items() if k != "chunks"}
    _STATE["vectors_trusted"] = trusted
    try:
        _STATE["model"] = _load_model()
    except Exception:  # noqa: BLE001
        _STATE["model"] = None  # 模型載不起來 → 純關鍵字


def _warm_reranker() -> None:
    """把 cross-encoder 也暖起來（階段 5）。

    2.2GB 權重冷載約 23 秒。不暖機的話這 23 秒會**落在第一位同仁的第一題上**，
    而且是在他已經送出問題之後才開始等。失敗不擋服務——`rerank` 本來就設計成
    載不起來就原樣回傳，只是少了重排的精度。
    """
    from backend.services.qa import rerank

    try:
        rerank.available()
    except Exception:  # noqa: BLE001
        logger.warning("重排模型暖機失敗（不影響 QA 服務，將只用混合檢索）", exc_info=True)


def _fingerprint() -> dict:
    """sidecar 指紋：讓 /api/qa 端能比對 sidecar 與 fallback spawn 是否讀到同一份 KB。

    缺欄位以 None 容錯（KB 較舊或 metadata 不全時不崩）。
    """
    meta = _STATE["meta"]
    rerank_enabled, rerank_loaded, rerank_model = _rerank_state()
    return {
        "kb_loaded": bool(_STATE["chunks"]),
        "model_loaded": _STATE["model"] is not None,
        "vectors_trusted": _STATE["vectors_trusted"],
        "chunkCount": len(_STATE["chunks"]),
        "source_file_hash": meta.get("source_file_hash"),
        "ingest_version": meta.get("ingest_version"),
        "embedding_model": meta.get("embedding_model"),
        # 階段 5：重排是否真的在跑。沒有這一欄就分不出「重排沒攔到」與「重排根本沒載」。
        "rerank_enabled": rerank_enabled,
        "rerank_loaded": rerank_loaded,
        "rerank_model": rerank_model,
    }


def _rerank_state():
    """(開關, 載好了沒, 模型名)。已載過就只讀快取，不會在 /health 裡觸發載入。"""
    from backend.services.qa import rerank

    return rerank.enabled(), rerank._MODEL is not None, rerank.model_name()


def _warm_ollama() -> None:
    """預載 Ollama 模型（空 prompt 純載入），失敗只記 log 不擋 sidecar。"""
    import requests
    from backend.config import settings

    try:
        requests.post(
            f"{settings.OLLAMA_BASE_URL}/api/generate",
            json={"model": settings.OLLAMA_MODEL, "keep_alive": settings.OLLAMA_KEEP_ALIVE},
            timeout=settings.OLLAMA_TIMEOUT,
        )
    except Exception:
        logger.warning("Ollama 暖機失敗（不影響 QA 服務，首題將較慢）", exc_info=True)


@app.on_event("startup")
def _on_startup() -> None:
    try:
        _startup()
    except Exception:  # noqa: BLE001
        # KB 載入失敗也不讓服務崩潰：/health 會回 kb_loaded=False，/api/qa 端會 fallback spawn。
        pass
    threading.Thread(target=_warm_ollama, daemon=True).start()
    threading.Thread(target=_warm_reranker, daemon=True).start()


@app.get("/health")
def health() -> dict:
    # readiness/liveness probe 用，免 token；含完整 fingerprint 方便排查。
    return {"ok": True, **_fingerprint()}


@app.get("/meta", dependencies=[Depends(require_sidecar_token)])
def meta() -> dict:
    m = dict(_STATE["meta"])
    m["chunkCount"] = len(_STATE["chunks"])
    return {"success": True, "meta": m}


@app.post("/qa", dependencies=[Depends(require_sidecar_token)])
def qa(req: QaRequest) -> dict:
    question = (req.question or "").strip()
    if not question:
        return {"ok": False, **public_error(UserFacingError("請輸入問題。"))}
    if not _STATE["chunks"]:
        return {"ok": False, **public_error(UserFacingError("教材尚未就緒，請稍後再試。"))}
    return answer_question(question, _STATE["chunks"], encode_fn=_encode)


@app.post("/qa/eoc", dependencies=[Depends(require_sidecar_token)])
def qa_eoc(req: QaRequest) -> dict:
    """Same resident embedding model, separate corpus and source namespace."""
    from backend.services.qa.eoc_collection import answer_eoc
    question = req.question.strip()
    if not 1 <= len(question) <= 500:
        raise HTTPException(status_code=400, detail="invalid question length")
    try:
        return answer_eoc(question, encode_fn=_encode)
    except (FileNotFoundError, ValueError) as error:
        raise HTTPException(status_code=503, detail=public_error(error)) from error


@app.post('/qa/auto', dependencies=[Depends(require_sidecar_token)])
def qa_auto(req: QaRequest) -> dict:
    from backend.services.qa.auto_collection import answer_auto
    if not 1 <= len(req.question.strip()) <= 500:
        raise HTTPException(status_code=400, detail='invalid question length')
    if not _STATE['chunks']:
        raise HTTPException(status_code=503, detail='教材未就緒')
    try:
        return answer_auto(req.question.strip(), emic_payload={**_STATE['meta'], 'chunks': _STATE['chunks']}, encode_fn=_encode)
    except (FileNotFoundError, ValueError) as error:
        raise HTTPException(status_code=503, detail=public_error(error)) from error
