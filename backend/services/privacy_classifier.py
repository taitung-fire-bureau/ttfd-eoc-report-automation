"""
privacy_classifier — back-compat shim（audit §3.7）。

原 427 行檔已拆分至 backend/services/privacy/ sub-package：
- types.py / regexes.py / ner.py / detector.py / redact.py

本檔僅 re-export 公開 API 維持既有 import path 相容。
新程式碼建議直接 from backend.services.privacy import ...
"""
from __future__ import annotations

from backend.services.privacy import (  # noqa: F401
    ClassificationReport,
    PIIKind,
    PIISpan,
    PrivacyLevel,
    build_classification_report,
    classify_overall_level,
    detect_pii_spans,
    level_at_least,
    redact_text,
)

__all__ = [
    "ClassificationReport",
    "PIIKind",
    "PIISpan",
    "PrivacyLevel",
    "build_classification_report",
    "classify_overall_level",
    "detect_pii_spans",
    "level_at_least",
    "redact_text",
]
