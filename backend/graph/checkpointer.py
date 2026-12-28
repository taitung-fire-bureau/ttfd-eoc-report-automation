"""
Checkpointer factory for LangGraph workflow compilation.

This module centralizes saver creation so local development can start with
memory mode and progressively enable persistent checkpointing.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import MemorySaver

from backend.utils.safe_path import safe_path

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
_SQLITE_CONNECTIONS: dict[str, sqlite3.Connection] = {}
_SQLITE_SAVERS: dict[str, Any] = {}
_POSTGRES_CONTEXTS: dict[str, AbstractContextManager] = {}
_POSTGRES_SAVERS: dict[str, Any] = {}


def _create_memory_checkpointer() -> MemorySaver:
    return MemorySaver()


def _resolve_sqlite_path(db_url: str | None = None) -> Path:
    # 參數或 LANGGRAPH_SQLITE_PATH 都是外部設定值：先過 safe_path 的字元白名單。
    configured = db_url or os.getenv("LANGGRAPH_SQLITE_PATH") or "data/langgraph.sqlite"
    path = safe_path(configured, "LangGraph sqlite 路徑")
    if not path.is_absolute():
        path = ROOT / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _create_sqlite_checkpointer(db_url: str | None = None) -> Any:
    try:
        from langgraph.checkpoint.sqlite import SqliteSaver
    except ImportError as exc:  # pragma: no cover - depends on optional package
        raise RuntimeError(
            "sqlite checkpointer requested but langgraph sqlite saver is not installed"
        ) from exc

    sqlite_path = str(_resolve_sqlite_path(db_url=db_url))
    if sqlite_path not in _SQLITE_SAVERS:
        conn = sqlite3.connect(sqlite_path, check_same_thread=False)
        saver = SqliteSaver(conn)
        saver.setup()
        _SQLITE_CONNECTIONS[sqlite_path] = conn
        _SQLITE_SAVERS[sqlite_path] = saver
    return _SQLITE_SAVERS[sqlite_path]


def _create_postgres_checkpointer(db_url: str | None = None) -> Any:
    postgres_url = db_url or os.getenv("LANGGRAPH_POSTGRES_DSN") or os.getenv("DATABASE_URL")
    if not postgres_url:
        raise RuntimeError(
            "postgres checkpointer requested but LANGGRAPH_POSTGRES_DSN/DATABASE_URL is empty"
        )

    try:
        from langgraph.checkpoint.postgres import PostgresSaver
    except ImportError as exc:  # pragma: no cover - depends on optional package
        raise RuntimeError(
            "postgres checkpointer requested but postgres saver is unavailable "
            "(check langgraph-checkpoint-postgres and libpq/psycopg setup)"
        ) from exc

    if postgres_url not in _POSTGRES_SAVERS:
        context = PostgresSaver.from_conn_string(postgres_url)
        try:
            saver = context.__enter__()
            saver.setup()
        except Exception:
            context.__exit__(*sys.exc_info())
            raise
        _POSTGRES_CONTEXTS[postgres_url] = context
        _POSTGRES_SAVERS[postgres_url] = saver
    return _POSTGRES_SAVERS[postgres_url]


def create_checkpointer(mode: str | None = None, db_url: str | None = None) -> Any:
    """
    Create a LangGraph checkpointer.

    Supported modes:
    - memory   : always available
    - sqlite   : requires optional langgraph sqlite saver package
    - postgres : requires langgraph postgres saver plus working psycopg/libpq stack

    If a requested persistent saver is unavailable, this function falls back to
    MemorySaver and logs a warning so local development can continue.
    Postgres is the exception: it fails fast instead of silently degrading.
    """

    normalized_mode = (mode or os.getenv("LANGGRAPH_CHECKPOINTER", "memory")).strip().lower()

    if normalized_mode == "memory":
        logger.info("[Checkpointer] Using MemorySaver")
        return _create_memory_checkpointer()

    if normalized_mode == "sqlite":
        try:
            saver = _create_sqlite_checkpointer(db_url=db_url)
            logger.info("[Checkpointer] Using sqlite saver")
            return saver
        except RuntimeError as exc:
            logger.warning("[Checkpointer] %s Falling back to MemorySaver.", exc)
            return _create_memory_checkpointer()

    if normalized_mode == "postgres":
        saver = _create_postgres_checkpointer(db_url=db_url)
        logger.info("[Checkpointer] Using postgres saver")
        return saver

    logger.warning(
        "[Checkpointer] Unknown mode %r. Falling back to MemorySaver.",
        normalized_mode,
    )
    return _create_memory_checkpointer()
