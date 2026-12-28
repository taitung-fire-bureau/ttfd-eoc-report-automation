# -*- coding: utf-8 -*-
"""QA 知識庫載入（自 qa_query.py 拆出，邏輯原封不動）。

qa_kb.json 由 backend/scripts/qa_ingest.py 產生（gitignore，改版重跑 ingest）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from backend.utils.safe_path import env_path, safe_path

ROOT = Path(__file__).resolve().parents[3]

DEFAULT_KB_PATH = ROOT / "backend" / "data" / "qa_kb.json"


def load_kb_payload(path: Optional[Path] = None) -> dict:
    """讀完整 KB payload（metadata + chunks）。唯一讀檔來源；遵守 QA_KB_PATH env。

    QA_KB_PATH 與參數 path 都先過 safe_path 的字元白名單。
    """
    kb_path = env_path("QA_KB_PATH") or (safe_path(path, "QA 知識庫路徑") if path else DEFAULT_KB_PATH)
    if not kb_path.exists():
        raise FileNotFoundError(str(kb_path))
    return json.loads(kb_path.read_text(encoding="utf-8"))


def load_kb(path: Optional[Path] = None) -> list:
    """回 chunks 清單（行為不變）。"""
    return load_kb_payload(path).get("chunks", [])


def load_kb_metadata(path: Optional[Path] = None) -> dict:
    """回 KB metadata（payload 去掉 chunks）：供 API/Admin 顯示 KB 版本與來源指紋。"""
    return {k: v for k, v in load_kb_payload(path).items() if k != "chunks"}
