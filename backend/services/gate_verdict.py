"""
Gate Verdict — 把各「機器 gate」的結果統一成明確判決枚舉（DEVLOG-003）

問題：機器關卡的結果原本散落在各種 bool（Agent B 的 passing / redo_flag、
Format Gate 的 format_gate_passed）。KPI 觀測與稽核頁要「一眼看出某關卡是過、
有條件過、還是不過」時，沒有統一語彙。

做法（靈感來自 ARS 整合性 gate 的 PASS / PASS_WITH_CONDITIONS / FAIL 判決）：
- 機器 gate → 三態判決：
  - PASS                完全通過
  - PASS_WITH_CONDITIONS 整體達標但帶可接受的小瑕疵（如有被扣分的規則命中）
  - FAIL                未達標 / 無法認證
- 人工關卡（A6）維持「人選分支」語義，但「核准一份機器判 FAIL 的報告」=
  推翻機器判決，需附理由（override reasoning）。本模組提供判斷用純函式；
  實際攔截在 dashboard/pages/api/hitl/review.js（mirror: dashboard/lib/gateVerdict.js）。

本模組為純函式，不改 routing、不呼叫外部服務。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from backend.services.ai_quality import is_unavailable

PASS = "PASS"
PASS_WITH_CONDITIONS = "PASS_WITH_CONDITIONS"
FAIL = "FAIL"
# DEVLOG-060：AI judge 不可用 → 判決「未評分」，**與 FAIL 明確分開**。
# 沒算過的分數不可以冒充「算過而且不合格」——那是 AI 停擺冒充固定規則結果。
NOT_ASSESSED = "NOT_ASSESSED"

_DEFAULT_THRESHOLD = 0.85


def classify_agent_b(scorecard: Optional[Dict[str, Any]]) -> str:
    """把 Agent B scorecard 轉成判決。

    - AI judge 不可用（scorecard 為 None，或 ai_quality_status 為 AI_QUALITY_UNAVAILABLE）
      → **NOT_ASSESSED**（DEVLOG-060；此前一律回 FAIL，等於讓「AI 掛了」冒充「品質不合格」）
    - overall < 門檻 或 有任何單項門檻未過 → FAIL
    - 整體達標但有規則庫命中（被扣分仍過關）→ PASS_WITH_CONDITIONS
    - 其餘 → PASS
    """
    if is_unavailable(scorecard):
        return NOT_ASSESSED
    if not isinstance(scorecard, dict):
        return FAIL

    overall = scorecard.get("overall_weighted_score")
    if overall is None:
        return NOT_ASSESSED
    threshold = scorecard.get("passing_threshold", _DEFAULT_THRESHOLD)
    dim_failures = scorecard.get("per_dim_failures") or {}
    rule_violations = scorecard.get("rule_violations") or []

    try:
        overall_val = float(overall)
        threshold_val = float(threshold)
    except (TypeError, ValueError):
        return FAIL

    if overall_val < threshold_val or len(dim_failures) > 0:
        return FAIL
    if len(rule_violations) > 0:
        return PASS_WITH_CONDITIONS
    return PASS


def classify_format_gate(passed: Optional[bool], failures: Optional[List[Any]] = None) -> str:
    """Format Gate 判決：通過 → PASS，否則 → FAIL。

    Format Gate 是 0/1 的硬性格式關卡，沒有「有條件通過」的灰階。
    """
    return PASS if bool(passed) else FAIL


def has_unsourced_values(state_or_summary: Optional[Dict[str, Any]]) -> bool:
    """本報是否存在「對不到來源」或「根本沒檢核」的數值（DEVLOG-061）。

    接受 `value_provenance_summary` 本身，或含該鍵的 state / review payload。
    """
    if not isinstance(state_or_summary, dict):
        return False
    summary = state_or_summary.get("value_provenance_summary", state_or_summary)
    if not isinstance(summary, dict):
        return False
    if summary.get("status") == "not_checked":
        return True
    try:
        return int(summary.get("unsourced_count") or 0) > 0
    except (TypeError, ValueError):
        return False


def requires_override_reason(
    scorecard: Optional[Dict[str, Any]],
    decision: str,
    review_type: str = "human_review",
    value_provenance_summary: Optional[Dict[str, Any]] = None,
) -> bool:
    """是否屬「推翻機器 FAIL 判決」而需附理由。

    僅針對 human_review（Agent B 評分）路徑：核准一份 Agent B 判 FAIL 的報告。
    hard_gate 路徑不在此規則內（其覆核語義不同，避免越界改動）。

    DEVLOG-060：`NOT_ASSESSED`（AI 停擺、根本沒評分）**同樣要求理由**——
    安全性不因本次改動下降；差別在 A6 畫面的說法從「AI 判定不合格」改為
    「AI 評分未執行，請人工確認」，不再把沒算過的分數說成不合格。

    DEVLOG-061：**核准一份「有數字說不出從哪裡來」的報告，同樣要附理由。**
    這一條與 Agent B 的分數完全獨立——AI 判 PASS 不代表每個數字都有出處，
    那是兩種不同的檢查（一個是 AI 的品質印象，一個是寫死的來源比對）。
    """
    if review_type == "hard_gate":
        return False
    if decision != "approved":
        return False
    if classify_agent_b(scorecard) in (FAIL, NOT_ASSESSED):
        return True
    return has_unsourced_values(value_provenance_summary)
