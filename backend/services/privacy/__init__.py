"""
Privacy sub-package（audit §3.7 拆分自 privacy_classifier.py 427 行）。

子模組：
- types.py     — PrivacyLevel / PIIKind / PIISpan / ClassificationReport
- regexes.py   — 8 類 PII regex + health_id context check
- ner.py       — 中文姓名 NER（jieba + 百家姓 fallback）
- detector.py  — detect_pii_spans 主 dispatch + dedupe
- redact.py    — redact_text / classify_overall_level / build_classification_report

公開 API（與原 privacy_classifier.py 對外簽名一致，保持向後相容）：
"""
from backend.services.privacy.detector import detect_pii_spans
from backend.services.privacy.redact import (
    build_classification_report,
    classify_overall_level,
    redact_text,
)
from backend.services.privacy.types import (
    ClassificationReport,
    PIIKind,
    PIISpan,
    PrivacyLevel,
    level_at_least,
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
