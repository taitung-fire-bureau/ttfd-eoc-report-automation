# -*- coding: utf-8 -*-
"""教育訓練 QA 機器人 feature module（DEVLOG-034；2026-06-13 自 scripts/qa_query.py 拆出）。

職責切分：
- kb.py        知識庫載入（qa_kb.json）
- retrieval.py 混合檢索（jieba 關鍵字 + 向量 cosine + 代號加權；權重門檻不變）
- llm.py       LLM provider 切換與 system prompt（只潤飾不創作）
- answering.py 完整問答流程（檢索 → 門檻拒答 → LLM 潤飾 → 失敗降級原文直出）

CLI 入口仍在 backend/scripts/qa_query.py（stdin/stdout JSON），並 re-export
本套件符號維持 back-compat（手法同 decision_service 抽出時的 a6 re-export）。
"""
from backend.services.qa.answering import answer_question
from backend.services.qa.kb import (
    DEFAULT_KB_PATH,
    load_kb,
    load_kb_metadata,
    load_kb_payload,
)
from backend.services.qa.llm import SYSTEM_PROMPT
from backend.services.qa.retrieval import (
    CODE_BONUS,
    KW_WEIGHT,
    MATCH_THRESHOLD,
    TOP_K,
    VEC_WEIGHT,
    hybrid_retrieve,
)

__all__ = [
    "answer_question",
    "load_kb",
    "load_kb_payload",
    "load_kb_metadata",
    "hybrid_retrieve",
    "DEFAULT_KB_PATH",
    "SYSTEM_PROMPT",
    "VEC_WEIGHT",
    "KW_WEIGHT",
    "CODE_BONUS",
    "MATCH_THRESHOLD",
    "TOP_K",
]
