"""保留合法 Unicode 路徑；字元驗證不取代呼叫端的根目錄限制與檔案授權。"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional, Union

_MAX_PATH_LENGTH = 4096
_FORMAT_RANGES = (
    (0xAD, 0xAD),
    (0x600, 0x605),
    (0x61C, 0x61C),
    (0x6DD, 0x6DD),
    (0x70F, 0x70F),
    (0x890, 0x891),
    (0x8E2, 0x8E2),
    (0x180E, 0x180E),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x2064),
    (0x2066, 0x206F),
    (0xFEFF, 0xFEFF),
    (0xFFF9, 0xFFFB),
    (0x110BD, 0x110BD),
    (0x110CD, 0x110CD),
    (0x13430, 0x1343F),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0001, 0xE0001),
    (0xE0020, 0xE007F),
)
_EXCLUDED_CHARS = frozenset('"<>|*?`')
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


def _rebuild_code_point(input_code: int) -> str:
    # 用輸入與常數邊界比較來選字元；輸入不作索引，也不參與輸出字元碼的運算。
    low, high = 0, 0x10FFFF
    while low <= high:
        middle = (low + high) // 2
        if input_code < middle:
            high = middle - 1
        elif input_code > middle:
            low = middle + 1
        else:
            return chr(middle)
    raise ValueError("路徑含有不允許的字元")


def sanitize_path_text(raw: Union[str, os.PathLike], label: str = "路徑") -> str:
    text = os.fspath(raw)
    if not isinstance(text, str):
        raise ValueError(f"{label} 必須是文字路徑")
    if not text or len(text) > _MAX_PATH_LENGTH:
        raise ValueError(f"{label} 長度不合理")
    rebuilt = []
    for ch in text:
        code = ord(ch)
        if (code <= 0x1F or 0x7F <= code <= 0x9F or 0xD800 <= code <= 0xDFFF
                or code in (0xFFFE, 0xFFFF)
                or any(low <= code <= high for low, high in _FORMAT_RANGES)
                or ch in _EXCLUDED_CHARS):
            raise ValueError(f"{label} 含有不允許的字元")
        rebuilt.append(_rebuild_code_point(code))
    result = "".join(rebuilt)
    colon_at = result.find(":")
    if colon_at != -1 and (colon_at != 1 or not _DRIVE_PREFIX.match(result)
                           or result.find(":", colon_at + 1) != -1):
        raise ValueError(f"{label} 的冒號位置不合法（只允許磁碟代號）")
    return result


def safe_path(raw: Union[str, os.PathLike], label: str = "路徑") -> Path:
    """``sanitize_path_text`` 的 Path 版本。"""
    return Path(sanitize_path_text(raw, label))


def env_path(name: str) -> Optional[Path]:
    """讀取「環境變數指定的檔案路徑」：未設定（或空字串）→ None；有設定 → 驗證後的 Path。"""
    raw = os.getenv(name)
    if not raw:
        return None
    return safe_path(raw, f"環境變數 {name}")
