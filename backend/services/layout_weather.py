"""Quick drafts fetch CWA each run and explicitly label saved-data fallback."""
from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from backend.agents.a1_cwa_agent import _call_cwa_api, _filter_taitung
from backend.config import settings
from backend.services import weather_store
from backend.services.report_composer import TAITUNG_TOWNSHIPS, WEATHER_TOP_N
from backend.services.source_policy import cwa_fallback_enabled, ITEM_FALLBACK_MAX_AGE_MINUTES, is_stale
from backend.utils.time_utils import TZ_TAIPEI

logger = logging.getLogger(__name__)
FIELDS = {"rainfall": ("rainfall_1hr", "rainfall_24hr"), "wind": ("wind_speed", "gust_speed")}


def _kind(evidence):
    content = evidence.get("content")
    if isinstance(content, dict):
        for kind in ("wind", "rainfall"):
            if any(field in content for field in FIELDS[kind]):
                return kind
        if "rainfall_3hr" in content:
            return "rainfall"
    return None


def _time(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.astimezone(TZ_TAIPEI) if stamp.tzinfo else None
    except (TypeError, ValueError):
        return None


def _number(value):
    return value if (isinstance(value, (int, float)) and not isinstance(value, bool)
                     and math.isfinite(value) and value >= 0) else None


def _fetch(item):
    resource = settings.CWA_RAINFALL_RESOURCE if item == "rainfall" else settings.CWA_WEATHER_RESOURCE
    result = {"resource": resource, "attempted_at": datetime.now(TZ_TAIPEI).isoformat(), "rows": []}
    try:
        stations = _filter_taitung(_call_cwa_api(resource, timeout=20))
        result["fetched_at"] = datetime.now(TZ_TAIPEI).isoformat()
        result["station_records"] = stations
        result["rows"] = weather_store.rows_from_stations(
            stations if item == "rainfall" else [], stations if item == "wind" else [], result["fetched_at"])
    except Exception as exc:
        # Do not expose request URLs containing the Authorization token.
        result["error"] = type(exc).__name__
    return result


def fetch_weather():
    with ThreadPoolExecutor(max_workers=2) as pool:
        return dict(zip(FIELDS, pool.map(_fetch, FIELDS)))


def _cohort(rows, item, now):
    """Rank one observation time, never fill five slots with older stations."""
    eligible = []
    for row in rows:
        stamp = _time(row.get("obs_time"))
        if (str(row.get("township") or "").replace("台", "臺") not in TAITUNG_TOWNSHIPS
                or not row.get("station_id") or row.get("source") != "CWA_API" or stamp is None
                or not 0 <= (now - stamp).total_seconds() <= ITEM_FALLBACK_MAX_AGE_MINUTES[item] * 60):
            continue
        eligible.append((stamp, row))
    if not eligible:
        return []
    newest = max(stamp for stamp, _ in eligible)
    selected, seen = [], set()
    for stamp, row in eligible:
        if stamp != newest or row["station_id"] in seen:
            continue
        seen.add(row["station_id"])
        values = {field: _number(row.get(field)) for field in FIELDS[item]}
        if (values["rainfall_24hr"] is None if item == "rainfall" else all(v is None for v in values.values())):
            continue
        selected.append({**row, **values, "obs_time": stamp.isoformat()})
    return selected


def select_weather(state, snapshot_id, *, now=None, snapshot=None):
    now = now or datetime.now(TZ_TAIPEI)
    snapshot = fetch_weather() if snapshot is None else snapshot
    evidence = list(state.get("raw_evidence") or [])
    selections = {}
    for item in FIELDS:
        original = [e for e in evidence if _kind(e) == item]
        attempt = snapshot.get(item) or {}
        rows = _cohort(attempt.get("rows", []), item, now)
        system, status = "CWA_API", "live_observations"
        decision = {"board_evidence": original, "board_count": len(original), "attempt": attempt,
                    "requested_count": WEATHER_TOP_N, "warnings": []}
        if not rows and cwa_fallback_enabled():
            try:
                rows = _cohort(weather_store.latest_per_station(item), item, now)
            except Exception as exc:
                logger.warning("Layout weather fallback unavailable: %s", type(exc).__name__)
                decision["fallback_error"] = type(exc).__name__
            system, status = "WEATHER_STORE", "saved_observations"
        if system == "CWA_API" and rows:
            try:
                weather_store.insert_observations(rows)
            except Exception as exc:
                decision["warnings"].append(f"氣象保存觀測入庫失敗（{type(exc).__name__}），本次原值仍保存於草稿快照。")
        selected = []
        for row in rows:
            field = "rainfall_24hr" if item == "rainfall" else "gust_speed" if row.get("gust_speed") is not None else "wind_speed"
            selected.append({"source_type": "CWA_API", "source": {
                "source_system": system, "source_mode": "primary" if system == "CWA_API" else "fallback",
                "source_locator": attempt.get("resource") if system == "CWA_API" else "weather_observations",
                "source_record_id": str(row.get("id") or f"{row['station_id']}@{row['obs_time']}"),
                "source_field": field, "observation_time": row["obs_time"], "fetched_at": row.get("collected_at"),
                "fallback_reason": "即時 API 未取得可用觀測，採用期限內保存資料" if system == "WEATHER_STORE" else None,
                "workflow_run_id": snapshot_id,
            }, "content": {key: row.get(key) for key in ("station_id", "station_name", "township", "obs_time", *FIELDS[item])}})
        # Stale board rows must not survive a failed current-weather request.
        evidence = [e for e in evidence if _kind(e) != item] + selected
        observed = rows[0]["obs_time"] if rows else None
        decision.update(status=status if rows else "unavailable", source_system=system if rows else None,
                        observation_time=observed, fetched_at=attempt.get("fetched_at"),
                        selected_count=len(rows), stale=is_stale(observed, item, now) if observed else False)
        label = "雨量" if item == "rainfall" else "風速"
        if not rows:
            decision["warnings"].append(f"{label}：即時取數未取得可用觀測，且無期限內備援；未沿用舊看板數字。")
        elif system == "WEATHER_STORE":
            decision["warnings"].append(f"{label}：已啟動保存觀測備援，資料時間 {observed}，不是本次新觀測。")
        if decision["stale"]:
            decision["warnings"].append(f"{label}：來源觀測超過 10 分鐘更新門檻；保留原時間，勿視為當下觀測。")
        if rows and len(rows) < WEATHER_TOP_N:
            decision["warnings"].append(f"{label}：同時刻有效臺東測站僅 {len(rows)} 站，不足前五名。")
        selections[item] = decision
    return {**state, "raw_evidence": evidence, "layout_weather_selection": selections}
