"""
Runtime store persistence — workflow-runs.json CRUD（audit §3.2）。

從 workflow_runtime.py 抽出，集中所有 JSON store IO 邏輯。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from backend.utils.atomic_io import atomic_write_text
from backend.utils.safe_path import env_path

ROOT = Path(__file__).resolve().parents[2]


def get_runtime_store_path() -> Path:
    """讀取 store 路徑（env override 優先；值須通過 safe_path 的字元白名單）。"""
    configured = env_path("WORKFLOW_RUNTIME_STORE_PATH")
    if configured is not None:
        return configured
    return ROOT / "data" / "workflow-runs.json"


def iso_now() -> str:
    """目前時刻的 ISO 8601（含時區）。"""
    return datetime.now().astimezone().isoformat()


def make_thread_id(run_id: str, session_id: str | None = None) -> str:
    """thread_id 格式：THREAD-<run_id>[-<session_id>]。"""
    if session_id:
        return f"THREAD-{run_id}-{session_id}"
    return f"THREAD-{run_id}"


def ensure_runtime_store() -> None:
    path = get_runtime_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("[]", encoding="utf-8")


def read_runtime_runs() -> list[dict]:
    ensure_runtime_store()
    try:
        return json.loads(get_runtime_store_path().read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError("workflow runtime store is invalid JSON") from exc


def write_runtime_runs(runs: list[dict]) -> None:
    ensure_runtime_store()
    atomic_write_text(
        get_runtime_store_path(),
        json.dumps(runs, ensure_ascii=False, indent=2),
    )


def get_runtime_index(runs: list[dict], thread_id: str) -> int:
    for index, run in enumerate(runs):
        if run["threadId"] == thread_id:
            return index
    raise RuntimeError(f"workflow thread not found: {thread_id}")
