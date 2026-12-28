"""
Privacy types — 共用 enum / dataclass（audit §3.7）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class PrivacyLevel(str, Enum):
    L1_PUBLIC = "L1_PUBLIC"
    L2_INTERNAL = "L2_INTERNAL"
    L3_SENSITIVE = "L3_SENSITIVE"


_LEVEL_ORDER = {
    PrivacyLevel.L1_PUBLIC: 1,
    PrivacyLevel.L2_INTERNAL: 2,
    PrivacyLevel.L3_SENSITIVE: 3,
}


def level_at_least(value: PrivacyLevel, threshold: PrivacyLevel) -> bool:
    """value 是否高於或等於 threshold（敏感度比較）。"""
    return _LEVEL_ORDER[value] >= _LEVEL_ORDER[threshold]


class PIIKind(str, Enum):
    NATIONAL_ID = "national_id"
    PHONE = "phone"
    LICENSE_PLATE = "license_plate"
    HEALTH_ID = "health_id"
    ADDRESS_DETAIL = "address_detail"
    USER_ID = "user_id"
    CASUALTY_DETAIL = "casualty_detail"
    NAME_FULL = "name_full"          # B5.1
    INTERNAL_OPS = "internal_ops"


@dataclass
class PIISpan:
    """偵測到的 PII 字串範圍。

    Args:
        start / end: 在原文中的 [start, end) 字元位置
        text: 命中的原始文字
        kind: 分類
        level: 該 span 之最低被屏蔽等級
        replacement: 屏蔽時建議的替代文字
    """
    start: int
    end: int
    text: str
    kind: PIIKind
    level: PrivacyLevel
    replacement: str

    def __post_init__(self) -> None:
        if self.start < 0 or self.end <= self.start:
            raise ValueError(f"PIISpan: start={self.start}, end={self.end} invalid")


@dataclass
class ClassificationReport:
    """偵測結果完整摘要（A6 / KPI / 稽核 use）。"""
    overall_level: PrivacyLevel
    spans: list[PIISpan]
    counts_by_kind: dict[str, int] = field(default_factory=dict)
    counts_by_level: dict[str, int] = field(default_factory=dict)
