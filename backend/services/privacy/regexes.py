"""
Privacy regex constants + health_id context check（audit §3.7）。
"""
from __future__ import annotations

import re

# 邊界說明（A.5 修正）：原用 `\b`，但 CJK 在 Unicode 屬 word char，
# 「電話0912…」「身分證A12…」這類數字緊接中文時 `\b` 不成立 → 漏抓 → 外部版未遮蔽。
# 改用「非英數」lookaround：允許 CJK / 空白 / 標點在前後，仍擋住更長英數串中間誤切。
_NOT_ALNUM_BEFORE = r"(?<![A-Za-z0-9])"
_NOT_ALNUM_AFTER = r"(?![A-Za-z0-9])"
_NOT_DIGIT_BEFORE = r"(?<!\d)"
_NOT_DIGIT_AFTER = r"(?!\d)"

# 身分證號（首字英文 + 9 碼數字）
RE_NATIONAL_ID = re.compile(_NOT_ALNUM_BEFORE + r"([A-Z][12]\d{8})" + _NOT_ALNUM_AFTER)

# 行動電話 / 市話
RE_PHONE_MOBILE = re.compile(
    _NOT_DIGIT_BEFORE + r"09\d{2}[-\s]?\d{3}[-\s]?\d{3}" + _NOT_DIGIT_AFTER
)
RE_PHONE_LANDLINE = re.compile(
    _NOT_DIGIT_BEFORE + r"0[2-8][-\s]?\d{3,4}[-\s]?\d{4}" + _NOT_DIGIT_AFTER
)

# 車牌
RE_LICENSE_PLATE = re.compile(
    _NOT_ALNUM_BEFORE
    + r"(?:[A-Z]{3}[-\s]?\d{4}|\d{4}[-\s]?[A-Z]{2}|[A-Z]{2}[-\s]?\d{4})"
    + _NOT_ALNUM_AFTER
)

# 健保卡（B5.3：12 碼數字 + ±20 字 context keyword 鎖定）
RE_HEALTH_ID_RAW = re.compile(_NOT_DIGIT_BEFORE + r"\d{12}" + _NOT_DIGIT_AFTER)
HEALTH_ID_CONTEXT_KEYWORDS = ("健保", "卡號", "健保卡", "健保證")
HEALTH_ID_CONTEXT_WINDOW = 20

# 詳細地址 + 鄰別
RE_ADDRESS_DETAIL = re.compile(
    r"(?:[一-鿿]{1,10}(?:路|街|巷|弄|大道))\s*\d+\s*號(?:[^，。\n]{0,15})?"
)
RE_RIN = re.compile(r"\d+\s*鄰")

# email + @-handle
# A.5 後續：local/domain 改 ASCII-only 字元類別。原 `[\w.+-]`/`[\w-]` 中 `\w` 在 Unicode
# 含 CJK → 會把 email 前後中文吃進 match（「聯絡信箱reviewer@x.tw請洽」整串被當 email）
# → 過度遮蔽、連旁邊中文一起消失。前置 lookbehind 防止在 email-ish token 中間起切。
RE_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?![A-Za-z0-9-])"
)
RE_INTERNAL_USER = re.compile(r"@[A-Za-z][A-Za-z0-9._-]+")

# 傷亡含年齡（姓名 + N 歲）
RE_CASUALTY_WITH_AGE = re.compile(
    r"(?:[一-鿿]{1,3}(?:○|[一-鿿]){1,3})\s*[（(]?\s*\d{1,3}\s*歲\s*[)）]?"
)


def has_health_id_context(text: str, start: int, end: int) -> bool:
    """檢查 ±HEALTH_ID_CONTEXT_WINDOW 字元內是否出現鎖定詞。

    避免誤抓：timestamp / 金額 / 序號 / 連續電話號碼。
    """
    left = max(0, start - HEALTH_ID_CONTEXT_WINDOW)
    right = min(len(text), end + HEALTH_ID_CONTEXT_WINDOW)
    window = text[left:right]
    return any(kw in window for kw in HEALTH_ID_CONTEXT_KEYWORDS)
