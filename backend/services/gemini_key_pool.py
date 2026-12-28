"""Round-robin starting key shared by the short-lived report worker processes.

Only a digest of the key pool and its next position are persisted, never keys.
This distributes requests; Google quotas still apply per project and model.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import sqlite3

from backend.services import db

logger = logging.getLogger(__name__)


def rotate_keys(keys: list[str]) -> list[str]:
    if len(keys) < 2:
        return keys

    pool_id = hashlib.sha256(json.dumps(keys).encode("utf-8")).hexdigest()
    # Separate from the report ledger, but inherit its directory/test isolation.
    path = db.get_db_path().with_name("gemini-key-rotation.sqlite")
    try:
        with db.connect(path, busy_timeout_ms=1000) as conn:
            with db.write_txn(conn):
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS key_rotation (
                        pool_id TEXT PRIMARY KEY,
                        next_index INTEGER NOT NULL
                    )
                """)
                row = conn.execute(
                    "SELECT next_index FROM key_rotation WHERE pool_id = ?", (pool_id,)
                ).fetchone()
                start = int(row[0]) % len(keys) if row else 0
                conn.execute(
                    "INSERT INTO key_rotation(pool_id, next_index) VALUES (?, ?) "
                    "ON CONFLICT(pool_id) DO UPDATE SET next_index=excluded.next_index",
                    (pool_id, (start + 1) % len(keys)),
                )
    except (OSError, sqlite3.Error) as exc:
        # A locked/unwritable counter must not stop report generation. Random
        # selection still distributes starts across independent worker processes.
        logger.warning("[Gemini] 輪替位置暫時無法保存（%s），本次隨機選起點", type(exc).__name__)
        start = secrets.randbelow(len(keys))
    return keys[start:] + keys[:start]
