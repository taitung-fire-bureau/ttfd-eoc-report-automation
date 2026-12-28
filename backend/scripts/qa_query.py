# -*- coding: utf-8 -*-
"""教育訓練 QA 機器人 — CLI 入口（DEVLOG-034；2026-06-13 邏輯拆至 backend/services/qa/）。

stdin JSON {"question": "..."} → stdout JSON
{"ok", "matched", "answer", "degraded", "sources": [{slide, title, snippet, score}]}

檢索 / LLM / KB 載入的實作都在 backend/services/qa/（kb / retrieval / llm / answering），
此檔只負責 stdin/stdout 介面，並 re-export 既有符號維持 back-compat
（tests/unit/test_qa_query.py 與任何舊引用不需改 import；手法同 decision_service 抽出）。

由 dashboard/pages/api/qa.js 經 spawnPythonScriptAsync 呼叫。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 這條是 **spawn-per-request 的備援路徑**（sidecar 打不到時 qa.js 才走這裡），
# 每次問答都是一個新行程。階段 5 的 cross-encoder 有 2.2GB 權重、冷載 23 秒，
# 放在這裡等於每一題都付一次 23 秒——備援路徑的重點是「還能動」，不是「最準」。
# 因此備援預設關閉重排（`setdefault`：外部明確設了 `QA_RERANK=on` 仍然優先）。
# 重排的效益由常駐 sidecar 提供（模型在 startup 就暖好）。
os.environ.setdefault("QA_RERANK", "off")

# re-export：維持 backend.scripts.qa_query.* 舊路徑可用（含測試注入點）。
# retrieval 模組頂端會先設 HF_HUB_OFFLINE / TRANSFORMERS_OFFLINE，行為同舊版。
from backend.utils.public_errors import UserFacingError, public_error
from backend.services.qa import (  # noqa: E402,F401
    CODE_BONUS,
    DEFAULT_KB_PATH,
    KW_WEIGHT,
    MATCH_THRESHOLD,
    TOP_K,
    VEC_WEIGHT,
    answer_question,
    hybrid_retrieve,
    load_kb,
    load_kb_metadata,
    load_kb_payload,
)
from backend.services.qa.retrieval import vectors_match_runtime  # noqa: E402,F401


def main() -> int:
    try:
        raw_stdin = sys.stdin.buffer.read().decode("utf-8")
        payload = json.loads(raw_stdin or "{}")
        question = (payload.get("question") or "").strip()
        if not question:
            print(json.dumps({"ok": False, **public_error(UserFacingError("請輸入問題。"))}, ensure_ascii=True))
            return 1
        payload = load_kb_payload()
        chunks = payload.get("chunks", [])
        # T6 一致性護欄：KB 向量的嵌入模型與 runtime 不一致 → 剝除向量，降級純關鍵字。
        if not vectors_match_runtime(payload):
            sys.stderr.write("[WARN] KB embedding_model != runtime EMBEDDING_MODEL; 降級純關鍵字\n")
            for c in chunks:
                c.pop("vector", None)
        result = answer_question(question, chunks)
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except FileNotFoundError as e:
        print(json.dumps({"ok": False, **public_error(e)}, ensure_ascii=True))
        return 2
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, **public_error(e)}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    sys.exit(main())
