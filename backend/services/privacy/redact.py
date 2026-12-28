"""
Redact / classify operations（audit §3.7）。
"""
from __future__ import annotations

from typing import Iterable, Optional

from backend.services.privacy.detector import detect_pii_spans
from backend.services.privacy.types import (
    _LEVEL_ORDER,
    ClassificationReport,
    PIISpan,
    PrivacyLevel,
)


def redact_text(
    text: str,
    target_level: PrivacyLevel,
    spans: Optional[Iterable[PIISpan]] = None,
) -> str:
    """把 text 中所有「敏感度高於 target_level」的 spans 替換為 placeholder。

    Args:
        text: 原文
        target_level: 目標等級 — span.level > target_level 都會被屏蔽
        spans: 預先偵測之 spans（可選）；缺則自動 detect_pii_spans
    """
    if not text:
        return text
    if spans is None:
        spans = detect_pii_spans(text)
    spans_list = list(spans)
    if not spans_list:
        return text

    out_chunks: list[str] = []
    cursor = 0
    for sp in spans_list:
        if _LEVEL_ORDER[sp.level] <= _LEVEL_ORDER[target_level]:
            continue
        if sp.start < cursor:
            continue
        out_chunks.append(text[cursor:sp.start])
        out_chunks.append(sp.replacement)
        cursor = sp.end
    out_chunks.append(text[cursor:])
    return "".join(out_chunks)


def classify_overall_level(text: str) -> PrivacyLevel:
    """整段文字之**整體**最敏感等級（max span level）。"""
    spans = detect_pii_spans(text)
    if not spans:
        return PrivacyLevel.L1_PUBLIC
    return max(spans, key=lambda s: _LEVEL_ORDER[s.level]).level


def build_classification_report(text: str) -> ClassificationReport:
    """完整偵測 + 統計，回傳 ClassificationReport。"""
    spans = detect_pii_spans(text)
    counts_by_kind: dict[str, int] = {}
    counts_by_level: dict[str, int] = {}
    for sp in spans:
        counts_by_kind[sp.kind.value] = counts_by_kind.get(sp.kind.value, 0) + 1
        counts_by_level[sp.level.value] = counts_by_level.get(sp.level.value, 0) + 1
    overall = (
        max(spans, key=lambda s: _LEVEL_ORDER[s.level]).level
        if spans else PrivacyLevel.L1_PUBLIC
    )
    return ClassificationReport(
        overall_level=overall,
        spans=spans,
        counts_by_kind=counts_by_kind,
        counts_by_level=counts_by_level,
    )
