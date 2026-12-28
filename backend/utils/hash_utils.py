"""
雜湊工具集中模組（audit §3.9）。

集中重複的 SHA-256 計算邏輯（primitives + models/evidence + a5 各自實作過）。

使用方式：
    from backend.utils.hash_utils import compute_sha256, verify_sha256
"""
from __future__ import annotations

import hashlib
import json
from typing import Union


def compute_sha256(content: Union[dict, str]) -> str:
    """計算 SHA-256 hex digest。

    dict 會以 JSON 序列化（sort_keys=True, ensure_ascii=False）以保證跨平台一致性。
    """
    if isinstance(content, dict):
        raw = json.dumps(content, ensure_ascii=False, sort_keys=True)
    else:
        raw = str(content)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verify_sha256(content: Union[dict, str], expected_hash: str) -> bool:
    """驗證 content 的 SHA-256 是否符合 expected。"""
    return compute_sha256(content) == expected_hash


def short_sha256(content: Union[dict, str], length: int = 8) -> str:
    """取 SHA-256 前 N 碼（預設 8）— 用於 generation_version_id 等識別碼後綴。"""
    return compute_sha256(content)[:length]
