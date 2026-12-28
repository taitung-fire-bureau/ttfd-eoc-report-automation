"""
detect_pii_spans — 主偵測 dispatch（audit §3.7）。

組裝 regex 規則 + NER 結果並回傳所有 PII spans（依位置排序、去重）。
"""
from __future__ import annotations

from backend.services.privacy.ner import detect_chinese_names
from backend.services.privacy.regexes import (
    RE_ADDRESS_DETAIL,
    RE_CASUALTY_WITH_AGE,
    RE_EMAIL,
    RE_HEALTH_ID_RAW,
    RE_INTERNAL_USER,
    RE_LICENSE_PLATE,
    RE_NATIONAL_ID,
    RE_PHONE_LANDLINE,
    RE_PHONE_MOBILE,
    RE_RIN,
    has_health_id_context,
)
from backend.services.privacy.types import PIIKind, PIISpan, PrivacyLevel


def _add_regex_hits(text: str, pattern, kind: PIIKind,
                    level: PrivacyLevel, placeholder: str,
                    spans: list[PIISpan]) -> None:
    for m in pattern.finditer(text):
        s, e = m.span()
        spans.append(PIISpan(s, e, m.group(), kind, level, placeholder))


def _dedupe_overlapping(spans: list[PIISpan]) -> list[PIISpan]:
    """重疊範圍時保留較高級或較長的那個。"""
    from backend.services.privacy.types import _LEVEL_ORDER
    if not spans:
        return []
    result: list[PIISpan] = []
    for sp in spans:
        if not result:
            result.append(sp)
            continue
        last = result[-1]
        if sp.start < last.end:
            keep_existing = (
                _LEVEL_ORDER[last.level] > _LEVEL_ORDER[sp.level]
                or (last.level == sp.level and (last.end - last.start) >= (sp.end - sp.start))
            )
            if not keep_existing:
                result[-1] = sp
            continue
        result.append(sp)
    return result


def detect_pii_spans(text: str) -> list[PIISpan]:
    """掃描整段文字，回傳所有偵測到的 PII spans（依位置排序）。"""
    if not text:
        return []

    spans: list[PIISpan] = []

    _add_regex_hits(text, RE_NATIONAL_ID, PIIKind.NATIONAL_ID,
                    PrivacyLevel.L3_SENSITIVE, "○○○○○○○○○○", spans)
    _add_regex_hits(text, RE_PHONE_MOBILE, PIIKind.PHONE,
                    PrivacyLevel.L3_SENSITIVE, "○○○○-○○○-○○○", spans)
    _add_regex_hits(text, RE_PHONE_LANDLINE, PIIKind.PHONE,
                    PrivacyLevel.L3_SENSITIVE, "○○-○○○○○○○", spans)
    _add_regex_hits(text, RE_LICENSE_PLATE, PIIKind.LICENSE_PLATE,
                    PrivacyLevel.L3_SENSITIVE, "○○○-○○○○", spans)

    for m in RE_HEALTH_ID_RAW.finditer(text):
        s, e = m.span()
        if not has_health_id_context(text, s, e):
            continue
        spans.append(PIISpan(s, e, m.group(), PIIKind.HEALTH_ID,
                             PrivacyLevel.L3_SENSITIVE, "○○○○○○○○○○○○"))

    spans.extend(detect_chinese_names(text))

    _add_regex_hits(text, RE_CASUALTY_WITH_AGE, PIIKind.CASUALTY_DETAIL,
                    PrivacyLevel.L3_SENSITIVE, "○○○（○歲）", spans)
    _add_regex_hits(text, RE_ADDRESS_DETAIL, PIIKind.ADDRESS_DETAIL,
                    PrivacyLevel.L3_SENSITIVE, "○○路○號", spans)
    _add_regex_hits(text, RE_RIN, PIIKind.ADDRESS_DETAIL,
                    PrivacyLevel.L2_INTERNAL, "第○鄰", spans)
    _add_regex_hits(text, RE_EMAIL, PIIKind.USER_ID,
                    PrivacyLevel.L2_INTERNAL, "○○○@○○○.○○", spans)

    # 過濾 internal user mention，避免與 email 重複
    seen_ranges: set[tuple[int, int]] = {(s.start, s.end) for s in spans}
    for m in RE_INTERNAL_USER.finditer(text):
        s, e = m.span()
        if (s, e) in seen_ranges:
            continue
        spans.append(PIISpan(s, e, m.group(), PIIKind.USER_ID,
                             PrivacyLevel.L2_INTERNAL, "@○○○"))

    spans.sort(key=lambda x: (x.start, x.end))
    return _dedupe_overlapping(spans)
