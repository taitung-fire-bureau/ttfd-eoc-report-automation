"""
Privacy Orchestrator — 自動產出 final_report_external（TODO-B5）。

目的：雙版本 + 自動化去識別化。
audit §3.8（2026-05-16）：從 backend/agents/privacy_agent.py 改名搬到此處，
原命名為「agent」但實際無 LangGraph node、屬純函式服務。

職責：
- 從 `human_modified_report` 或 `draft_report.body` 取出當前 internal 版報告
- 用 privacy_classifier 偵測 PII，產出去識別化的 external 版
- 同時設定 state 之 `final_report_internal` 與 `final_report_external`

設計選擇：
- **服務模組形式**（不嵌入 LangGraph node）— 由 A6 在 approved/modified 後 inline 呼叫，
  避免增加額外 graph edge / interrupt 點
- **A6 reject 不產生 final reports** — 沒過審的草稿不應寫成「最終版」
- **冪等**：對相同輸入應產生相同輸出
"""
from __future__ import annotations

import logging
from typing import Optional

from backend.services.privacy_classifier import (
    PrivacyLevel,
    build_classification_report,
    redact_text,
)

logger = logging.getLogger(__name__)


def _extract_internal_report(state: dict) -> Optional[str]:
    """從 state 取出 internal 版本報告原文。

    優先序：
    1. `human_modified_report` — A6 reviewer 手動改過的版本
    2. `draft_report.body` — A5 / Agent B 通過的草稿正文
    3. None — 都沒有時不該產生 final
    """
    modified = state.get("human_modified_report")
    if modified:
        return modified
    draft = state.get("draft_report")
    if isinstance(draft, dict) and draft.get("body"):
        return draft["body"]
    return None


def generate_final_reports(state: dict) -> dict:
    """從 state 產出 final_report_internal + final_report_external 兩版。

    Returns:
        state patch dict（含 final_report_internal / final_report_external /
        privacy_classification）— 直接 merge 回 state 即可。

    回傳空 dict 表示無 source content 可處理（不該寫入 final）。
    """
    internal = _extract_internal_report(state)
    if not internal:
        logger.debug("[privacy_agent] 無 internal report source — 跳過 final 產生")
        return {}

    report = build_classification_report(internal)
    external = redact_text(internal, PrivacyLevel.L1_PUBLIC, spans=report.spans)

    classification_dict = {
        "overall_level": report.overall_level.value,
        "counts_by_kind": dict(report.counts_by_kind),
        "counts_by_level": dict(report.counts_by_level),
        "spans_total": len(report.spans),
    }

    logger.info(
        "[privacy_agent] 產出 final reports：overall=%s, spans=%d, redacted_len_diff=%d",
        report.overall_level.value,
        len(report.spans),
        len(internal) - len(external),
    )

    return {
        "final_report_internal": internal,
        "final_report_external": external,
        "privacy_classification": classification_dict,
    }


def apply_privacy_to_decision(decision_patch: dict, state: dict) -> dict:
    """A6 hook：把 privacy patch 合併到 A6 decision patch（僅 approved/modified）。

    Args:
        decision_patch: A6 `apply_human_decision` 回傳的 patch
        state: 當前 state（apply_human_decision 已合併 patch 之 view，
            或合併前皆可 — 本函式自行從 patch 補出最新 body）

    Returns:
        增補了 final_report_internal / final_report_external / privacy_classification 的 patch
    """
    decision = decision_patch.get("human_decision")
    if decision not in ("approved", "modified"):
        return decision_patch

    # 合併出 effective state（patch 優先），讓 _extract_internal_report 看到最新 modified body
    effective_state = dict(state)
    effective_state.update(decision_patch)

    privacy_patch = generate_final_reports(effective_state)
    if not privacy_patch:
        return decision_patch

    return {**decision_patch, **privacy_patch}
