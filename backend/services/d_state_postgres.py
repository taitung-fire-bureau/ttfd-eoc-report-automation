"""
PostgreSQL 持久化 D State Vector + Diff Log（audit §3.3 + §3.11）。

從 a4_context_manager.py 抽出。目前狀態：USE_POSTGRES_D_STATE=false（feature
flag）— 此模組僅在 7/31 milestone 後啟用，現階段不會被呼叫到。

保留原因：規劃文件已存在（postgres_*.md 系列），未來啟用方便。
"""
from __future__ import annotations

import json
import logging
from typing import Optional

try:
    import psycopg2
except ImportError:
    psycopg2 = None  # type: ignore

from backend.config import settings
from backend.graph.state import DStateVector

logger = logging.getLogger(__name__)


def persist_to_postgres(d_state: DStateVector, diff_entries: list, run_id: str) -> None:
    """持久化 D State Vector 與 Diff Log 至 PostgreSQL。

    連線失敗或寫入失敗時僅記錄 error log，不拋出例外，不阻斷流程。
    """
    if psycopg2 is None:
        logger.warning("[d_state_postgres] psycopg2 未安裝，跳過 PostgreSQL 持久化")
        return

    try:
        conn = psycopg2.connect(settings.DATABASE_URL)
        cur = conn.cursor()
        _ensure_tables(cur)

        cur.execute(
            """INSERT INTO d_state_snapshots
               (run_id, timestamp, rainfall, wind_speed, power_outage, evacuation, traffic_blocks)
               VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (run_id) DO UPDATE SET
                 timestamp = EXCLUDED.timestamp,
                 rainfall = EXCLUDED.rainfall,
                 wind_speed = EXCLUDED.wind_speed,
                 power_outage = EXCLUDED.power_outage,
                 evacuation = EXCLUDED.evacuation,
                 traffic_blocks = EXCLUDED.traffic_blocks
            """,
            (
                run_id,
                d_state["timestamp"],
                json.dumps(d_state["rainfall"], ensure_ascii=False),
                json.dumps(d_state["wind_speed"], ensure_ascii=False),
                d_state["power_outage"],
                d_state["evacuation"],
                json.dumps(d_state["traffic_blocks"], ensure_ascii=False),
            )
        )

        for entry in diff_entries:
            cur.execute(
                """INSERT INTO diff_log
                   (snapshot_id, run_id, user_id, timestamp,
                    original_text, modified_text, mod_reason_tag)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (snapshot_id) DO NOTHING
                """,
                (
                    entry["snapshot_id"],
                    run_id,
                    entry["user_id"],
                    entry["timestamp"],
                    entry["original_text"],
                    entry["modified_text"],
                    entry["mod_reason_tag"],
                )
            )

        conn.commit()
        cur.close()
        conn.close()
        logger.info(
            f"[d_state_postgres] 持久化成功：run_id={run_id}，diff_entries={len(diff_entries)}"
        )

    except Exception as e:
        logger.error(f"[d_state_postgres] PostgreSQL 持久化失敗（不阻斷流程）：{e}")


def load_previous_d_state_from_db(db_url: str) -> Optional[dict]:
    """從 PostgreSQL d_state_snapshots 表載入最新的 D State Vector。

    使用方式（在啟動新的 LangGraph run 前呼叫）：
        prev = load_previous_d_state_from_db(settings.DATABASE_URL)
        initial = make_initial_state(run_id, previous_d_state=prev)

    回傳 None：第一次執行 / psycopg2 未安裝 / DB 連線失敗。
    """
    if psycopg2 is None:
        logger.warning("[d_state_postgres] psycopg2 未安裝，無法載入 previous_d_state")
        return None
    try:
        conn = psycopg2.connect(db_url)
        cur = conn.cursor()
        cur.execute("""
            SELECT rainfall, wind_speed, power_outage, evacuation, traffic_blocks, timestamp
            FROM d_state_snapshots
            ORDER BY created_at DESC
            LIMIT 1
        """)
        row = cur.fetchone()
        cur.close()
        conn.close()
        if not row:
            return None
        return {
            "rainfall":       json.loads(row[0]) if isinstance(row[0], str) else (row[0] or {}),
            "wind_speed":     json.loads(row[1]) if isinstance(row[1], str) else (row[1] or {}),
            "power_outage":   row[2] or 0,
            "evacuation":     row[3] or 0,
            "traffic_blocks": json.loads(row[4]) if isinstance(row[4], str) else (row[4] or []),
            "timestamp":      str(row[5]),
        }
    except Exception as e:
        logger.error(f"[d_state_postgres] load_previous_d_state_from_db 失敗：{e}")
        return None


def _ensure_tables(cur) -> None:
    """確保 PostgreSQL 資料表存在（冪等）。"""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS d_state_snapshots (
            run_id       VARCHAR PRIMARY KEY,
            timestamp    TIMESTAMPTZ,
            rainfall     JSONB DEFAULT '{}',
            wind_speed   JSONB DEFAULT '{}',
            power_outage INTEGER DEFAULT 0,
            evacuation   INTEGER DEFAULT 0,
            traffic_blocks JSONB DEFAULT '[]',
            created_at   TIMESTAMPTZ DEFAULT NOW()
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS diff_log (
            id            SERIAL PRIMARY KEY,
            snapshot_id   VARCHAR UNIQUE,
            run_id        VARCHAR,
            user_id       VARCHAR DEFAULT 'system',
            timestamp     TIMESTAMPTZ,
            original_text TEXT,
            modified_text TEXT,
            mod_reason_tag VARCHAR DEFAULT '資料更新',
            created_at    TIMESTAMPTZ DEFAULT NOW()
        )
    """)
