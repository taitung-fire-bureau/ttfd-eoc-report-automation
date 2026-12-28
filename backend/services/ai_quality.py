"""AI 品質提示狀態（第四道關卡，**唯一依賴 AI 的一道**）— 階段 4 / DEVLOG-060。

## 為什麼需要這個模組

簡報 P8 主張「三道固定檢查＋一道 AI 品質提示」「AI 只提供品質提示，**不負責安全放行**」。
但階段 4 之前的程式做不到這件事：Agent B 的 judge LLM 全掛時回 `scorecard=None`
（`agent_b_scorer.py`），而 `gate_verdict.classify_agent_b(None)` 回 **FAIL**。
結果是——

> **「AI 連不上」與「報告品質真的不合格」在帳本與 A6 畫面上長得一模一樣。**

承辦人在 Ollama 停機時核准一份完全正常的報告，還得為一個**從未被計算過**的機器判決
打一段 override 理由。這正是「AI 評分冒充固定規則結果」。

本模組把 AI 的可用性獨立成一個三態欄位，與品質判決徹底分開。

## 三態

| 常數 | 意義 | 對 Agent B 判決的影響 |
|---|---|---|
| `AI_QUALITY_SCORED` | 四個維度都由 AI 正常評出分數 | 照常 PASS / PASS_WITH_CONDITIONS / FAIL |
| `AI_QUALITY_PARTIAL` | 有評出分數，但過程退用過備援 provider（Gemini→Ollama） | 同上，另標記供稽核 |
| `AI_QUALITY_UNAVAILABLE` | AI 全掛，**沒有任何分數** | 判決 `NOT_ASSESSED`，不是 FAIL |

## 命名為什麼不用 `degraded`

`degraded` 在本專案已被三種語意佔用：A2 抓取降級（`PipelineHomeTemplate.js`）、
嵌入降級（`run_pipeline.embeddingDegraded`）、QA 機器人降級。再借去講 AI 評分會混淆。
三態常數的形狀比照既有慣例：`scoring_rubric.py`、`handoff_integrity.py`、`score_trajectory.py`。

## 鐵則

**AI 停擺不得阻止前三道固定規則執行，也不得阻止進入人工審核。**
E015 固定為 P3（標記繼續），永遠不觸發 Hard Gate。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from backend.isa.primitives import create_error

AI_QUALITY_SCORED = "AI_QUALITY_SCORED"
AI_QUALITY_PARTIAL = "AI_QUALITY_PARTIAL"
AI_QUALITY_UNAVAILABLE = "AI_QUALITY_UNAVAILABLE"

ALL_AI_QUALITY_STATUSES = (
    AI_QUALITY_SCORED,
    AI_QUALITY_PARTIAL,
    AI_QUALITY_UNAVAILABLE,
)

# AI 品質提示不可用的事件碼。固定 P3——不阻擋，只標記。
AI_QUALITY_ERROR_CODE = "E015"
AI_QUALITY_ERROR_SEVERITY = "P3"


def classify_ai_quality(
    scored: bool,
    fallback_used: bool = False,
) -> str:
    """依「有沒有評出分數」與「有沒有退用備援 provider」決定三態。"""
    if not scored:
        return AI_QUALITY_UNAVAILABLE
    return AI_QUALITY_PARTIAL if fallback_used else AI_QUALITY_SCORED


def is_unavailable(scorecard: Optional[Dict[str, Any]]) -> bool:
    """這張 scorecard 是否代表「AI 沒評成」。

    兩種形狀都算不可用：
    - `None`（階段 4 之前的舊行為，仍可能來自舊 session JSON）
    - `ai_quality_status == AI_QUALITY_UNAVAILABLE`（階段 4 起的未評分卡）
    """
    if scorecard is None:
        return True
    if not isinstance(scorecard, dict):
        return True
    return scorecard.get("ai_quality_status") == AI_QUALITY_UNAVAILABLE


def build_unavailable_error(detail: str) -> dict:
    """建立 E015（P3）ActiveError：AI 品質提示不可用。

    P3 的意義見 `docs/technical/anomaly_taxonomy.md`：標記繼續，不阻擋流程。
    前三道固定規則的結果不受影響，報告仍可進人工審核。
    """
    return create_error(
        AI_QUALITY_ERROR_CODE,
        AI_QUALITY_ERROR_SEVERITY,
        f"AI 品質提示不可用（{detail}）："
        "本報未取得 AI 評分，前三道固定檢查（格式／資料異常／跨報累計）不受影響，"
        "報告改由人工審核判定。",
    )


def describe(status: str) -> str:
    """給前端與帳本用的白話說明。"""
    return {
        AI_QUALITY_SCORED: "AI 品質提示正常產出",
        AI_QUALITY_PARTIAL: "AI 品質提示已產出，但過程退用備援模型",
        AI_QUALITY_UNAVAILABLE: "AI 品質提示未執行（AI 服務不可用），改由人工審核",
    }.get(status, f"未知的 AI 品質狀態：{status}")
