"""CWA 即時 API 失敗後的氣象備援讀取（DEVLOG-059）。

正式流程（`backend/agents/a1_cwa_agent.py` 與 `dashboard/pages/api/data.js` 共用同一套判定）：

1. 先打 CWA 即時 API，失敗由 `isa.primitives.fetch_with_retry` 依 `settings.FETCH_MAX_RETRIES`
   重試（預設 3 次、間隔 5 秒）。
2. 重試仍失敗 → 本模組查 `weather_observations` 表（氣象排程每 10 分鐘累積）的
   **每站最近一次成功觀測**。
3. 依 `source_policy.is_fallback_expired()` 分三態：

   ``fallback``    備援可用（觀測時間在門檻內）→ 注入 evidence，標 `source_mode=fallback`，
                   走 E012／P3「已自動切換備援」，**不觸發 Hard Gate**。
   ``stale``       備援過期（超過門檻，暫定 180 分）→ 仍注入 evidence 但標 `freshness=stale`，
                   正文加「（過期備援）」警語，走 E011／P2 轉人工確認。
   ``unavailable`` 連備援都沒有 → **不注入任何值、不捏造資料**，走 E011／P2 轉人工。

設計原則：本模組只回報事實（有沒有、多舊、為什麼切），**不決定 severity 也不寫 state**，
那是 agent 的職責；如此 dashboard CLI 與 LangGraph 節點才能共用同一份判定。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from backend.services import weather_store
from backend.services.source_policy import (
    candidate_for,
    cwa_fallback_enabled,
    fallback_max_age_minutes,
    is_fallback_expired,
    primary_of,
)
from backend.utils.time_utils import TZ_TAIPEI, now_taipei

logger = logging.getLogger(__name__)

# 資料項 → weather_observations.obs_type
ITEM_OBS_TYPE: dict[str, str] = {"rainfall": "rainfall", "wind": "wind"}

FallbackStatus = Literal["fallback", "stale", "unavailable"]

# 備援命中時 evidence／前端要帶的新鮮度標記
FRESHNESS_BY_STATUS: dict[str, str] = {
    "fallback": "fallback",
    "stale": "stale",
    "unavailable": "unavailable",
}


@dataclass(frozen=True)
class FallbackOutcome:
    """一次備援查詢的結果；`status` 決定 agent 走哪一條分支。"""

    item: str
    status: FallbackStatus
    stations: list[dict] = field(default_factory=list)
    observation_time: datetime | None = None
    age_minutes: float | None = None
    max_age_minutes: int | None = None
    reason: str = ""
    dropped_stale_stations: int = 0

    @property
    def freshness(self) -> str:
        return FRESHNESS_BY_STATUS.get(self.status, "unavailable")

    @property
    def usable(self) -> bool:
        """是否有實際資料可注入（過期備援仍算有資料，只是要標記並轉人工）。"""
        return self.status in ("fallback", "stale") and bool(self.stations)

    def as_record(self, *, trigger: str, severity: str) -> dict:
        """轉成 `state["source_degradations"]` 的一列（落 run_alarms 用）。

        `report_store._extract_alarms` 會把整筆 dump 進 alarm detail，切換原因、
        來源、資料時間三項稽核要件都在這裡一次帶齊。
        """
        return {
            "item": self.item,
            "trigger": trigger,
            "status": _RECORD_STATUS[self.status],
            "severity": severity,
            "source_system": "WEATHER_STORE",
            "observation_time": (
                self.observation_time.isoformat() if self.observation_time else None
            ),
            "age_minutes": self.age_minutes,
            "max_age_minutes": self.max_age_minutes,
            "station_count": len(self.stations),
            "warning": self.warning,
        }

    @property
    def warning(self) -> str:
        label = {"rainfall": "雨量", "wind": "風速"}.get(self.item, self.item)
        if self.status == "fallback":
            return (
                f"中央氣象署{label}即時資料取得失敗，已自動改用歷史觀測庫備援"
                f"（資料時間 {_fmt(self.observation_time)}，已 {_fmt_age(self.age_minutes)}）"
            )
        if self.status == "stale":
            return (
                f"中央氣象署{label}即時資料取得失敗，備援資料已超過新鮮度門檻"
                f"（資料時間 {_fmt(self.observation_time)}，已 {_fmt_age(self.age_minutes)}，"
                f"門檻 {self.max_age_minutes} 分）；已標示為過期備援並轉人工確認"
            )
        return (
            f"中央氣象署{label}即時資料取得失敗，且歷史觀測庫無可用備援；"
            f"參章{label}欄位維持空白（不填入推估值），請人工確認"
        )


# `source_degradations` 的 status 用既有詞彙，方便 SQL 直接篩
_RECORD_STATUS = {
    "fallback": "fallback_used",
    "stale": "fallback_stale",
    "unavailable": "no_source_available",
}


def _fmt(value: datetime | None) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if value else "不明"


def _fmt_age(minutes: float | None) -> str:
    if minutes is None:
        return "時間不明"
    if minutes >= 60:
        return f"{minutes / 60:.1f} 小時"
    return f"{minutes:.0f} 分鐘"


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return parsed.replace(tzinfo=TZ_TAIPEI) if parsed.tzinfo is None else parsed


def stations_from_rows(rows: list[dict], obs_type: str) -> list[dict]:
    """`weather_store.rows_from_stations()` 的逆映射：DB 列 → CWA 測站形狀。

    刻意還原成 API 原始結構，讓 `a1_cwa_agent._build_rainfall_evidence` /
    `_build_weather_evidence` 原封不動重用——E003 時間排序、E005 物理極限、
    SHA-256 存證與 content_summary 全部沿用同一段程式，備援與即時只差來源欄位。
    """
    stations: list[dict] = []
    for row in rows or []:
        station_id = row.get("station_id")
        obs_time = row.get("obs_time")
        if not station_id or not obs_time:
            continue
        station: dict[str, Any] = {
            "StationId": station_id,
            "StationName": row.get("station_name") or station_id,
            "ObsTime": {"DateTime": obs_time},
            "GeoInfo": {
                "CountyName": "臺東縣",
                "TownName": row.get("township"),
            },
        }
        if obs_type == "rainfall":
            station["RainfallElement"] = {
                "Past10Min": {"Precipitation": row.get("rainfall_10min")},
                "Past1hr": {"Precipitation": row.get("rainfall_1hr")},
                "Past24hr": {"Precipitation": row.get("rainfall_24hr")},
            }
        else:
            station["WeatherElement"] = {
                "WindSpeed": row.get("wind_speed"),
                "GustInfo": {"PeakGustSpeed": row.get("gust_speed")},
                "WindDirection": row.get("wind_direction") or "",
            }
        stations.append(station)
    return stations


def load_fallback(
    item: str,
    *,
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> FallbackOutcome:
    """查歷史觀測庫取得 `item` 的備援資料並分類三態。

    任何讀取例外一律降級成 `unavailable`——備援機制本身壞掉不得反過來打斷產報，
    但也絕不可靜默：呼叫端會依 status 落 E011 並轉人工。
    """
    obs_type = ITEM_OBS_TYPE.get(item)
    if obs_type is None:
        raise ValueError(f"非氣象資料項，無備援政策：{item}")

    current = now or now_taipei()
    max_age = fallback_max_age_minutes(item)

    if not cwa_fallback_enabled():
        return FallbackOutcome(
            item=item,
            status="unavailable",
            max_age_minutes=max_age,
            reason="trigger=source_down; fallback=disabled(EOC_CWA_FALLBACK=off)",
        )

    try:
        rows = weather_store.latest_per_station(obs_type, db_path=db_path)
    except Exception as exc:  # noqa: BLE001 — 備援失效不得阻擋主流程
        logger.warning("[weather_fallback] 讀取歷史觀測庫失敗（降級為無備援）：%s", exc)
        return FallbackOutcome(
            item=item,
            status="unavailable",
            max_age_minutes=max_age,
            reason=f"trigger=source_down; fallback_error={type(exc).__name__}",
        )

    if not rows:
        return FallbackOutcome(
            item=item,
            status="unavailable",
            max_age_minutes=max_age,
            reason="trigger=source_down; fallback=empty_store",
        )

    fresh_rows = [
        row
        for row in rows
        if not is_fallback_expired(row.get("obs_time"), item, current)
    ]
    selected = fresh_rows or rows
    status: FallbackStatus = "fallback" if fresh_rows else "stale"

    newest = max(
        (dt for dt in (_as_datetime(row.get("obs_time")) for row in selected) if dt),
        default=None,
    )
    age_minutes = (
        round((current - newest).total_seconds() / 60, 1) if newest else None
    )

    return FallbackOutcome(
        item=item,
        status=status,
        stations=stations_from_rows(selected, obs_type),
        observation_time=newest,
        age_minutes=age_minutes,
        max_age_minutes=max_age,
        reason=build_fallback_reason(
            item, status=status, observation_time=newest, age_minutes=age_minutes,
            max_age_minutes=max_age,
        ),
        dropped_stale_stations=len(rows) - len(selected),
    )


def build_fallback_reason(
    item: str,
    *,
    status: str,
    observation_time: datetime | None,
    age_minutes: float | None,
    max_age_minutes: int | None,
) -> str:
    """組 `SourceDescriptor.fallback_reason`（沿用 source_policy 的 trigger=... 格式）。

    `SourceDescriptor` 在 `source_mode="fallback"` 時強制 `fallback_reason` 非空，
    所以這裡永遠回傳非空字串。
    """
    primary = primary_of(item)
    parts = [
        "trigger=source_down",
        f"item={item}",
        f"primary={primary.label}",
        f"fallback={(candidate_for(item, runtime_id='weather_store') or primary).label}",
    ]
    if observation_time is not None:
        parts.append(f"obs_time={observation_time.isoformat()}")
    if age_minutes is not None:
        parts.append(f"age_min={age_minutes}")
    if status == "stale":
        parts.append("stale=true")
        if max_age_minutes is not None:
            parts.append(f"max_age_min={max_age_minutes}")
    return "; ".join(parts)


__all__ = [
    "FallbackOutcome",
    "ITEM_OBS_TYPE",
    "build_fallback_reason",
    "cwa_fallback_enabled",
    "load_fallback",
    "stations_from_rows",
]
