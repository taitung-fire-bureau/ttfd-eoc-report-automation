"""常態性氣象觀測入庫，沿用 db.py WAL+write_txn，冪等去重。"""
from __future__ import annotations

from pathlib import Path
import sqlite3

from backend.services import db

_COLUMNS = (
    "obs_time",
    "station_id",
    "station_name",
    "township",
    "obs_type",
    "rainfall_10min",
    "rainfall_1hr",
    "rainfall_24hr",
    "wind_speed",
    "gust_speed",
    "wind_direction",
    "alert_level",
    "source",
    "collected_at",
)


def _resolve_path(db_path: str | Path | None) -> Path:
    return Path(db_path) if db_path is not None else db.get_db_path()


def _ensure_schema(conn) -> None:
    db.init_weather_schema(conn)


def observations_at_time(obs_type: str, observation_time: str, *, db_path=None) -> list[dict]:
    """唯讀取得指定觀測時刻；供版型草稿選前五，不讀最新資料補舊報。"""
    if obs_type not in ("rainfall", "wind"):
        raise ValueError(f"Unknown observation type: {obs_type}")
    path = _resolve_path(db_path).resolve()
    if not path.exists():
        return []
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM weather_observations WHERE obs_type = ? "
            "AND datetime(obs_time) = datetime(?) AND source = 'CWA_API' "
            "ORDER BY id DESC", (obs_type, observation_time),
        ).fetchall()
        return [dict(row) for row in rows]


def insert_observations(rows: list[dict], *, db_path: str | Path | None = None) -> int:
    """寫入常態性氣象觀測列；以站號、時間、類型、來源冪等去重。"""
    if not rows:
        return 0

    inserted = 0
    placeholders = ", ".join("?" for _ in _COLUMNS)
    column_sql = ", ".join(_COLUMNS)
    sql = (
        f"INSERT INTO weather_observations ({column_sql}) VALUES ({placeholders}) "
        "ON CONFLICT(station_id, obs_time, obs_type, source) DO NOTHING"
    )

    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            for row in rows:
                values = tuple(row.get(col) for col in _COLUMNS)
                cur = conn.execute(sql, values)
                if cur.rowcount == 1:
                    inserted += 1
    return inserted


def rows_from_evidence(
    evidence_list: list[dict], *, alert_level: str | None = None
) -> list[dict]:
    """將帶 `content` 原始欄位的 EvidenceMetadata 映射成 weather_observations 可寫入列。

    ⚠ A1 的 `to_evidence_metadata()` **不帶** `content` 鍵——餵真實 A1 metadata 會
    靜默回傳空列（外部程式審查 2026-07-07）。A1/collector 入庫請用 `rows_from_stations()`；
    本函式僅適用於自帶 content 的 evidence dict（如 board_export.build_evidence 產物）。
    """
    rows: list[dict] = []
    for ev in evidence_list:
        content = ev.get("content") or {}
        if any(key in content for key in ("wind_speed", "gust_speed", "wind_direction")):
            obs_type = "wind"
        elif any(
            key in content
            for key in ("rainfall_10min", "rainfall_1hr", "rainfall_24hr")
        ):
            obs_type = "rainfall"
        else:
            continue

        station_id = content.get("station_id")
        obs_time = ev.get("observation_time")
        if not station_id or not obs_time:
            continue

        rows.append(
            {
                "obs_time": obs_time,
                "station_id": station_id,
                "station_name": content.get("station_name"),
                "township": content.get("township"),
                "obs_type": obs_type,
                "rainfall_10min": content.get("rainfall_10min"),
                "rainfall_1hr": content.get("rainfall_1hr"),
                "rainfall_24hr": content.get("rainfall_24hr"),
                "wind_speed": content.get("wind_speed"),
                "gust_speed": content.get("gust_speed"),
                "wind_direction": content.get("wind_direction"),
                "alert_level": alert_level,
                "source": ev.get("source_type") or "CWA_API",
                "collected_at": ev.get("collection_time"),
            }
        )
    return rows


def _safe_float(value):
    """CWA 欄位值轉 float，-99（缺值標記）與不可解析回 None。

    與 a1_cwa_agent._safe_float 同語意；服務層不反向 import agent，故就地實作。
    """
    if value is None or str(value) == "-99":
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def rows_from_stations(
    rain_stations: list[dict],
    wind_stations: list[dict],
    collected_at: str,
    *,
    alert_level: str | None = None,
) -> list[dict]:
    """CWA API 原始測站 dict → weather_observations 可寫入列。

    注意：A1 的 to_evidence_metadata() 不帶 content 原始欄位（state 瘦身），
    故入庫映射從「API 測站原始 dict」做，而非 EvidenceMetadata——
    weather_collect CLI 與 a1_cwa_agent 旁路皆走本函式。
    缺 StationId 或 ObsTime 的站跳過（去重鍵不完整）。
    """
    rows: list[dict] = []
    for station in rain_stations or []:
        sid = station.get("StationId")
        obs_time = (station.get("ObsTime") or {}).get("DateTime")
        if not sid or not obs_time:
            continue
        rain = station.get("RainfallElement") or {}
        rows.append({
            "obs_time": obs_time,
            "station_id": sid,
            "station_name": station.get("StationName"),
            "township": (station.get("GeoInfo") or {}).get("TownName"),
            "obs_type": "rainfall",
            "rainfall_10min": _safe_float((rain.get("Past10Min") or {}).get("Precipitation")),
            "rainfall_1hr": _safe_float((rain.get("Past1hr") or {}).get("Precipitation")),
            "rainfall_24hr": _safe_float((rain.get("Past24hr") or {}).get("Precipitation")),
            "alert_level": alert_level,
            "source": "CWA_API",
            "collected_at": collected_at,
        })
    for station in wind_stations or []:
        sid = station.get("StationId")
        obs_time = (station.get("ObsTime") or {}).get("DateTime")
        if not sid or not obs_time:
            continue
        we = station.get("WeatherElement") or {}
        rows.append({
            "obs_time": obs_time,
            "station_id": sid,
            "station_name": station.get("StationName"),
            "township": (station.get("GeoInfo") or {}).get("TownName"),
            "obs_type": "wind",
            "wind_speed": _safe_float(we.get("WindSpeed")),
            "gust_speed": _safe_float((we.get("GustInfo") or {}).get("PeakGustSpeed")),
            "wind_direction": we.get("WindDirection") or None,
            "alert_level": alert_level,
            "source": "CWA_API",
            "collected_at": collected_at,
        })
    return rows


def latest_observations(
    limit: int = 20, *, db_path: str | Path | None = None
) -> list[dict]:
    """依觀測時間倒序讀回最近的氣象觀測列。"""
    if limit <= 0:
        return []
    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT * FROM weather_observations ORDER BY obs_time DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]


# ── 備援讀取（DEVLOG-059）────────────────────────────────────

_VALUE_COLUMNS = {
    "rainfall": ("rainfall_10min", "rainfall_1hr", "rainfall_24hr"),
    "wind": ("wind_speed", "gust_speed"),
}


def latest_per_station(
    obs_type: str,
    *,
    since: str | None = None,
    db_path: str | Path | None = None,
) -> list[dict]:
    """每個測站取最新一筆「有值」的觀測列，供 CWA 即時失敗時當備援。

    與 `latest_observations()` 的差別：那支是給排程印摘要用的扁平 TOP-N，同一測站會
    重複佔位；備援需要的是「每站一筆最新值」，且**全欄皆 NULL 的列不算成功觀測**
    （測站回報缺值時 `_safe_float` 會寫入 None，這種列拿來產報等於填假資料）。

    `since` 為 ISO 8601 字串下限（含）；不給表示不設下限——新鮮度門檻的判定屬於
    `source_policy.is_fallback_expired()`，這裡只負責忠實回報「最近一次成功觀測」，
    過期與否由呼叫端決定，避免把「沒有資料」與「資料太舊」混為一談。
    """
    value_columns = _VALUE_COLUMNS.get(obs_type)
    if not value_columns:
        return []

    params: list = [obs_type]
    since_clause = ""
    if since:
        since_clause = "AND w.obs_time >= ? "
        params.append(since)

    # 「同站更新的一列不存在」＝本列即該站最新；有值條件內外都要帶，否則會被
    # 一列全 NULL 的較新觀測擋掉，變成整站沒有備援。
    inner_has_value = " OR ".join(f"w2.{col} IS NOT NULL" for col in value_columns)
    outer_has_value = " OR ".join(f"w.{col} IS NOT NULL" for col in value_columns)
    sql = (
        "SELECT w.* FROM weather_observations w "
        f"WHERE w.obs_type = ? {since_clause}AND ({outer_has_value}) "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM weather_observations w2"
        "  WHERE w2.station_id = w.station_id AND w2.obs_type = w.obs_type"
        f"    AND ({inner_has_value})"
        "    AND (w2.obs_time > w.obs_time"
        "         OR (w2.obs_time = w.obs_time AND w2.id > w.id))"
        ") "
        "ORDER BY w.obs_time DESC, w.station_id"
    )

    with db.connect(_resolve_path(db_path)) as conn:
        _ensure_schema(conn)
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]
