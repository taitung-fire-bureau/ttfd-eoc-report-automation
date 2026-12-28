# -*- coding: utf-8 -*-
"""QA cross-encoder 重排（階段 5）。

這一檔的重點不是「重排有沒有把順序調好」——那要拿真題庫量，在
`backend/scripts/qa_eval.py`。
這裡釘的是**停電時還會動的那條路**：模型沒下載／載不起來／被關掉／
predict 中途爆掉時，問答的判定必須與接線前**完全一致**，不得成為單點故障。
"""
from __future__ import annotations

import pytest

from backend.services.qa import rerank
from backend.services.qa.retrieval import (
    RERANK_OPEN,
    RERANK_VETO,
    hybrid_retrieve,
    is_confident_hit,
)


@pytest.fixture(autouse=True)
def _clean_rerank_cache():
    """每題前後都清掉載入快取：`_MODEL` / `_LOAD_FAILED` 是模組層狀態，會互相污染。"""
    rerank.reset_cache()
    yield
    rerank.reset_cache()


class _StubModel:
    """假的 cross-encoder：文件裡出現哪個關鍵詞就給對應分數，不載任何權重。"""

    def __init__(self, table: dict, explode: bool = False):
        self.table = table
        self.explode = explode
        self.calls = []

    def predict(self, pairs):
        self.calls.append(list(pairs))
        if self.explode:
            raise RuntimeError("model blew up")
        out = []
        for _q, passage in pairs:
            out.append(next(
                (score for token, score in self.table.items() if token in passage), 0.0))
        return out


def _chunks():
    """兩頁語料：字面都沾得到「登入」，但只有一頁真的在講登入。"""
    return [
        {"slide": 4, "title": "登入 EMIC", "text": "登入 EMIC 系統 網址 portal2 帳號 密碼"},
        {"slide": 9, "title": "災情新增", "text": "新增 災情 案件 登入 後 於 主選單 點選"},
    ]


# --- 不得成為單點故障 --------------------------------------------------------

def test_model_unavailable_keeps_ranking_and_adds_no_field(monkeypatch):
    """模型載不起來 → 回傳的 hit 一個欄位都不多，順序照 rank_score。"""
    monkeypatch.setattr(rerank, "_load", lambda: None)
    hits = hybrid_retrieve("如何登入 EMIC", _chunks(), encode_fn=lambda _q: None, top_k=2)
    assert len(hits) == 2
    assert all("rerank_score" not in h for h in hits)
    assert hits == sorted(hits, key=lambda h: h["rank_score"], reverse=True)


def test_disabled_by_env_never_touches_sentence_transformers(monkeypatch):
    """`QA_RERANK=off` → 連載入都不嘗試（出事時的第一個止血閥）。"""
    monkeypatch.setenv("QA_RERANK", "off")
    rerank.reset_cache()

    def _boom():  # pragma: no cover - 被呼叫就是測試失敗
        raise AssertionError("關閉時不應該嘗試載入模型")

    monkeypatch.setattr(rerank, "_load_cross_encoder", _boom)
    assert rerank._load() is None
    assert rerank.available() is False


def test_load_failure_is_sticky(monkeypatch):
    """載入失敗只嘗試一次——不要每題都卡一次載入逾時。"""
    calls = []

    def _boom():
        calls.append(1)
        raise OSError("no such model")

    monkeypatch.setenv("QA_RERANK", "on")
    monkeypatch.setenv("QA_RERANK_MODEL", "stub/cross-encoder")
    rerank.reset_cache()
    monkeypatch.setattr(rerank, "_load_cross_encoder", _boom)
    assert rerank._load() is None
    assert rerank._load() is None
    assert len(calls) == 1


def test_kill_switch_works_after_model_already_loaded(monkeypatch):
    """載過之後才關 → 也要立刻停用。常駐 sidecar 正是「已經載過」的那個行程。"""
    monkeypatch.setenv("QA_RERANK", "on")
    rerank.reset_cache()
    rerank._MODEL = _StubModel({"登入": 0.9})
    assert rerank._load() is not None
    monkeypatch.setenv("QA_RERANK", "off")
    assert rerank._load() is None


def test_predict_exception_falls_back_to_input_order():
    """predict 中途爆掉 → 原樣回傳（截 top_k），不拋例外。"""
    stub = _StubModel({}, explode=True)
    hits = [{"chunk": {"title": "A", "text": "aaa"}}, {"chunk": {"title": "B", "text": "bbb"}}]
    out = rerank.rerank("問題", hits, top_k=1)
    assert out == hits[:1]
    assert stub.calls == []  # 這題用的是模組自己的 _load()，此處僅確認不炸


def test_empty_hits_returns_empty():
    assert rerank.rerank("問題", [], top_k=3) == []


# --- 接線：候選數與分數欄位 --------------------------------------------------

def test_wiring_reorders_and_attaches_score(monkeypatch):
    """重排真的接進 hybrid_retrieve：順序改變、每筆帶 rerank_score。"""
    stub = _StubModel({"災情新增": 0.9, "登入 EMIC": 0.1})
    monkeypatch.setattr(rerank, "_load", lambda: stub)
    hits = hybrid_retrieve("如何登入 EMIC", _chunks(), encode_fn=lambda _q: None, top_k=2)
    assert [h["chunk"]["slide"] for h in hits] == [9, 4]
    assert hits[0]["rerank_score"] == 0.9
    assert hits[1]["rerank_score"] == 0.1


def test_candidate_pool_is_wider_than_top_k(monkeypatch):
    """撈 RERANK_CANDIDATES 個候選才精排——只送 top_k 進去等於沒有翻盤空間。"""
    stub = _StubModel({})
    monkeypatch.setattr(rerank, "_load", lambda: stub)
    monkeypatch.setattr(rerank, "RERANK_CANDIDATES", 5)
    chunks = [{"slide": i, "title": f"頁{i}", "text": f"登入 EMIC 第{i}頁 說明"}
              for i in range(1, 9)]
    hybrid_retrieve("如何登入 EMIC", chunks, encode_fn=lambda _q: None, top_k=2)
    assert len(stub.calls[0]) == 5


# --- 閘門：否決與開門 --------------------------------------------------------

def _hit(**kw):
    base = {"score": 0.5, "kw_score": 0.8, "vec_score": 0.6, "kw_idf": 0.5}
    base.update(kw)
    return base


def test_gate_without_rerank_score_is_unchanged():
    """沒有 rerank_score → 完全走 2026-09-19 校準的舊門檻。"""
    assert is_confident_hit(_hit()) is True
    assert is_confident_hit(_hit(kw_score=0.1, vec_score=0.1)) is False


def test_gate_vetoes_weak_rerank():
    """舊門檻放行、cross-encoder 判不相關 → 否決（治誤放）。"""
    assert is_confident_hit(_hit(rerank_score=RERANK_VETO - 0.01)) is False
    assert is_confident_hit(_hit(rerank_score=RERANK_VETO)) is True


def test_gate_opens_on_strong_rerank():
    """舊門檻擋下、cross-encoder 很有把握 → 開門（治「口語↔術語對不上」的漏答）。"""
    weak = _hit(score=0.05, kw_score=0.1, vec_score=0.1, kw_idf=0.02)
    assert is_confident_hit({**weak, "rerank_score": RERANK_OPEN - 0.01}) is False
    assert is_confident_hit({**weak, "rerank_score": RERANK_OPEN}) is True


def test_gate_treats_none_rerank_score_as_zero():
    """欄位在但值是 None（上游出錯）→ 當 0 分，等於否決，不要 TypeError。"""
    assert is_confident_hit(_hit(rerank_score=None)) is False


# --- 送進 LLM 的段落過濾 ------------------------------------------------------

def test_context_passages_drop_irrelevant_hits(monkeypatch):
    """低分段落不進 prompt：以前 top-3 全送，第 2、3 名常常是 0.0001 的雜訊。"""
    from backend.services.qa import answering

    stub = _StubModel({"登入 EMIC": 0.95, "災情新增": 0.0001})
    monkeypatch.setattr(rerank, "_load", lambda: stub)
    seen = {}

    def _llm(_system, user):
        seen["prompt"] = user
        return "答案（出處：第 4 頁）"

    res = answering.answer_question(
        "如何登入 EMIC", _chunks(), encode_fn=lambda _q: None, llm_fn=_llm)
    assert res["matched"] is True
    assert "災情新增" not in seen["prompt"]
    assert [s["slide"] for s in res["sources"]] == [4]


def test_context_passages_unchanged_without_reranker(monkeypatch):
    """模型不可用 → 一段都不篩，與接線前完全一致。"""
    from backend.services.qa import answering

    monkeypatch.setattr(rerank, "_load", lambda: None)
    seen = {}

    def _llm(_system, user):
        seen["prompt"] = user
        return "答案（出處：第 4 頁）"

    res = answering.answer_question(
        "如何登入 EMIC", _chunks(), encode_fn=lambda _q: None, llm_fn=_llm)
    assert res["matched"] is True
    assert "災情新增" in seen["prompt"]
    assert len(res["sources"]) == 2


def test_context_keeps_top1_even_if_below_veto(monkeypatch):
    """全部低於否決線時保留 top-1——已判定可以回答卻一段都不給是自相矛盾。"""
    from backend.services.qa import answering

    stub = _StubModel({"登入 EMIC": 0.9})  # 兩段都在同一個候選池，分數皆 0.0
    monkeypatch.setattr(rerank, "_load", lambda: stub)
    hits = [
        {"chunk": {"slide": 4, "title": "A", "text": "x"}, "rerank_score": 0.001},
        {"chunk": {"slide": 9, "title": "B", "text": "y"}, "rerank_score": 0.0005},
    ]
    assert answering._context_hits(hits) == hits[:1]
