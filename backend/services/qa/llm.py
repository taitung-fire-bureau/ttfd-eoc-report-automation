# -*- coding: utf-8 -*-
"""QA LLM 呼叫（自 qa_query.py 拆出）。

LLM 只潤飾不創作：system prompt 限定只能依檢索段落回答。
QA 預設使用本地 Ollama，避免被根目錄給 A5 產報使用的 LLM_PROVIDER=gemini 連動。
若 QA 要改用 Gemini，必須明確設定 QA_LLM_PROVIDER=gemini。
"""
from __future__ import annotations

import os
from typing import Optional

# 2026-09-20：防幻覺**不走 prompt**，走 `answering.py` 的 grounding post-check。
#
# 起因是兩個真幻覺：
#   ①「支援哪些瀏覽器」→ 手冊只在 p4 寫「瀏覽器搜尋 EMIC」，模型答出相容性清單
#     （Chrome／Firefox／Edge／Windows 10…）
#   ②「忘記密碼怎麼重設」→ p5 只有一個「忘記密碼」連結，模型自己編出
#     「進入帳號服務區（右側）、填入 Email、完成驗證」的步驟
#
# 收緊 prompt 試過四個版本（畫面元素一律加「」／沒寫的顏色位置不要寫／
# 只提到連結存在就不要補步驟／「段落有寫就照實講，不要因謹慎說沒寫」的配重）。
# 實測結論（llama3.2、temperature 0、9 題受影響子集）：
#   * 兩個幻覺**四個版本都擋住了**，但擋住它們的是程式端的 post-check，不是 prompt
#   * 每加一條限制，模型就多拒答一題手冊明明寫了的題目：
#     原版 5/7 → 加引號與顏色條款 4/7 → 再加配重與步驟條款 3/7
#
# 所以 prompt 維持原樣，與本專案一貫原則一致：
# 「不能把去識別寄託在模型會聽話」「驗收優先寫成程式」。
# ⚠ 這個結論綁在 3B 模型上。換更大的模型（或改用 Gemini）時值得重測一次——
#   大模型可能守得住規則而不會過度保守，屆時 prompt 條款會變成 post-check 的助力
#   （它讓「畫面元素」以「」呈現，post-check 才看得見宣稱）。
SYSTEM_PROMPT = (
    "你是臺東縣消防局的教育訓練手冊問答助理。"
    "你只能依據下面提供的手冊段落回答，禁止補充手冊以外的知識或自行猜測。"
    "用繁體中文、口語白話回答，控制在 150 字以內。"
    "回答結尾必須註明出處頁碼，格式如「（出處：第 3 頁）」。"
    "若段落內容不足以回答，就直說「手冊中沒有足夠資訊」。"
)

# 生成參數：QA 是公務查詢，不要創意。溫度 0 + 固定 seed 讓同一題每次拿到同一個答案
# ——這不只是品質考量，**沒有這個就沒辦法做前後比較**：調 prompt 之前先跑一次、
# 之後再跑一次，差異裡會混進取樣雜訊（實測同一份程式連跑兩次，45 題裡有 2 題結局不同，
# 看起來像「改壞了」其實只是抽樣）。要放寬得有明確理由，不要順手調高。
# 寫成函式而不是模組常數：import 時定案的常數在 `monkeypatch.setenv` 之後不會變，
# 測試會安靜地測到錯的分支（階段 5 的 `QA_RERANK` 就踩過這一條）。
def temperature() -> float:
    return float(os.getenv("QA_LLM_TEMPERATURE", "0"))


def seed() -> int:
    return int(os.getenv("QA_LLM_SEED", "0"))


def call_llm(system_prompt: str, user_prompt: str) -> Optional[str]:
    """QA_LLM_PROVIDER 切換：gemini → 雲端、其餘 → 本地 Ollama。"""
    from backend.config import settings
    from backend.isa.primitives import call_gemini_chat, call_ollama_chat

    provider = os.getenv("QA_LLM_PROVIDER", "ollama").lower()
    if provider == "gemini":
        return call_gemini_chat(system_prompt, user_prompt)
    return call_ollama_chat(
        system_prompt,
        user_prompt,
        model=settings.OLLAMA_MODEL,
        base_url=settings.OLLAMA_BASE_URL,
        timeout=settings.OLLAMA_TIMEOUT,
        keep_alive=settings.OLLAMA_KEEP_ALIVE,
        temperature=temperature(),
        seed=seed(),
    )
