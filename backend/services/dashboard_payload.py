"""
Dashboard 採集資料 → 後端 raw_evidence 轉換（Phase 3：首頁接完整工作流）。

首頁 `/api/data(-mock)` 回傳的 `data`（rainfall/wind/disasters）結構，與後端
A1/A2 產出的 `raw_evidence` 不同。本模組把前者轉成後者，讓
A3→A4→FormatGate→A5→AgentB 能直接吃「首頁已採集的資料」實跑，
不必在後端重新呼叫 A1/A2（避免重複打 CWA / 看板）。

設計重點（誠實對應，不假造數據）：
- rainfall：首頁只有 1/3/24 小時值，**沒有 10 分鐘雨量**，故 `rainfall_10min`
  留 None。d_state.rainfall（依 10min 聚合，見 d_state_extractor）因此可能為空——
  這是正確結果，不是 bug。`rainfall_1hr/3hr/24hr` 照填，content_summary 也帶上。
- wind：`wind_speed` 可直接對應 d_state.wind_speed（by station_id）。
- disasters：轉為 Fire_Dept_Scraper evidence，供 A4 向量嵌入 / A5 RAG 取用。
- observation_time：優先採用 dashboard `_source.obsTime`；缺漏或無法解析時才退回採集時間。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from backend.isa.primitives import (
    compute_sha256,
    generate_evidence_id,
    now_taipei,
    parse_iso8601,
    to_iso8601,
)
from backend.models.evidence import SourceDescriptor
from backend.services.source_policy import candidate_for, primary_of

logger = logging.getLogger(__name__)


def dashboard_data_to_raw_evidence(
    data: dict,
    collection_time: Optional[datetime] = None,
    workflow_run_id: str = "",
) -> list:
    """把首頁 data 轉成後端 raw_evidence 清單。

    Args:
        data: 首頁 `/api/data(-mock)` 回傳的物件（含 rainfall/wind/disasters）。
        collection_time: 採集時間，預設 now_taipei()。
        workflow_run_id: 本次 workflow run id；舊呼叫端省略時維持空字串。
    Returns:
        raw_evidence 清單（每筆含 evidence_id/source_type/observation_time/
        collection_time/sha256_hash/content_summary/content）。
    """
    col_dt = collection_time or now_taipei()
    col_iso = to_iso8601(col_dt)
    evidence: list = []

    cwa_idx = 1   # 雨量 + 風速 共用 CWA 序號
    fire_idx = 1  # 災情用 FIRE 序號

    for st in (data or {}).get("rainfall") or []:
        src = _source(st)
        content = {
            "station_id": src.get("stationId") or f"RAIN-{cwa_idx:03d}",
            "station_name": st.get("name"),
            "township": st.get("town"),
            "rainfall_10min": None,  # 首頁無 10 分鐘資料（不假造）
            "rainfall_1hr": _num(st.get("hr1")),
            "rainfall_3hr": _num(st.get("hr3")),
            "rainfall_24hr": _num(st.get("hr24")),
            "obs_time": src.get("obsTime") or col_iso,
        }
        _mark_freshness(content, src)
        evidence.append(_make_evidence(
            "CWA_API", cwa_idx, content,
            _summarize_rainfall(content),
            src.get("endpoint") or "CWA OpenData / dashboard",
            col_iso,
            source_info=src,
            source_system=_weather_source_system("rainfall", src),
            source_field="rainfall_1hr",
            source_record_id=content["station_id"],
            workflow_run_id=workflow_run_id,
            policy_item="rainfall",
        ))
        cwa_idx += 1

    for st in (data or {}).get("wind") or []:
        src = _source(st)
        content = {
            "station_id": src.get("stationId") or f"WIND-{cwa_idx:03d}",
            "station_name": st.get("name"),
            "township": st.get("town"),
            "wind_speed": _num(st.get("windSpeed")),
            "gust_speed": _num(st.get("gust")),
            "wind_direction": st.get("windDir"),
            "obs_time": src.get("obsTime") or col_iso,
        }
        _mark_freshness(content, src)
        evidence.append(_make_evidence(
            "CWA_API", cwa_idx, content,
            _summarize_wind(content),
            src.get("endpoint") or "CWA OpenData / dashboard",
            col_iso,
            source_info=src,
            source_system=_weather_source_system("wind", src),
            source_field="wind_speed",
            source_record_id=content["station_id"],
            workflow_run_id=workflow_run_id,
            policy_item="wind",
        ))
        cwa_idx += 1

    for d in (data or {}).get("disasters") or []:
        src = _source(d)
        content = dict(d)
        source_path = src.get("endpoint") or "TTFD 看板 / dashboard"
        evidence.append(_make_evidence(
            "Fire_Dept_Scraper", fire_idx, content,
            _summarize_disaster(d),
            source_path,
            col_iso,
            source_info=src,
            source_system=_disaster_source_system(src),
            source_field="content",
            source_record_id=f"{d.get('category', '')}#{d.get('timestamp', '')}",
            workflow_run_id=workflow_run_id,
            policy_item="disasters",
        ))
        fire_idx += 1

    return evidence


# 前端 `dataStatus.a1.<item>.status` → `FallbackOutcome.status`；`ok` 不是降級，不列入
_A1_STATUS_TO_FALLBACK: dict[str, str] = {
    "fallback": "fallback",
    "stale": "stale",
    "unavailable": "unavailable",
}


def weather_degradations_from_data_status(data: dict) -> list[dict]:
    """由首頁 `dataStatus.a1` 還原氣象備援的降級記錄（DEVLOG-059 補強）。

    路徑甲（LangGraph A1）自己 emit `source_degradations`；路徑乙的備援判定發生在
    Node 端（`/api/data`），降級事件原本只到畫面 badge 為止，**帳本一筆都沒有**——
    差距表 C32「備援切換可稽核」在路徑乙對氣象並不成立。

    這裡刻意用同一個 `FallbackOutcome.as_record()` 產生記錄，而不是另外拼一份 dict：
    兩條路徑寫進 `run_alarms` 的欄位與警語文字因此保證一致（存的＝比的）。
    即時（`status='ok'`）不產生任何記錄。
    """
    a1 = ((data or {}).get("dataStatus") or {}).get("a1")
    if not isinstance(a1, dict):
        return []

    from backend.services.weather_fallback import FallbackOutcome

    records: list[dict] = []
    for item in ("rainfall", "wind"):
        info = a1.get(item)
        if not isinstance(info, dict):
            continue
        status = _A1_STATUS_TO_FALLBACK.get(str(info.get("status") or ""))
        if status is None:
            continue
        outcome = FallbackOutcome(
            item=item,
            status=status,
            # 只有 len() 會被 as_record() 取用（station_count）；帶真實列不另造假物件
            stations=list((data or {}).get(item) or []),
            observation_time=_optional_datetime(info.get("obsTime")),
            age_minutes=info.get("ageMinutes"),
            max_age_minutes=info.get("maxAgeMinutes"),
        )
        records.append(
            outcome.as_record(
                trigger="source_down",
                severity="P3" if status == "fallback" else "P2",
            )
        )
    return records


# ── 內部輔助 ─────────────────────────────────────────────────

def _source(station: dict) -> dict:
    return station.get("_source") or {}


def _num(value) -> Optional[float]:
    """首頁以 '-' / '' 表缺值；轉 float，無法轉則回 None。"""
    if value is None or value == "-" or value == "":
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _make_evidence(
    source_type: str,
    index: int,
    content: dict,
    summary: str,
    source_path: str,
    col_iso: str,
    *,
    source_info: Optional[dict] = None,
    source_system: str,
    source_field: str,
    source_record_id: str,
    workflow_run_id: str,
    policy_item: str,
) -> dict:
    src = source_info or {}
    col_dt = parse_iso8601(col_iso)
    obs_dt = _source_datetime(src, "obsTime", col_dt, source_record_id)
    fetched_dt = _source_datetime(src, "fetchedAt", col_dt, source_record_id)
    label = str(src.get("label") or "")
    explicit_mode = src.get("sourceMode")
    candidate = candidate_for(policy_item, source_system=source_system)
    source_mode = (
        explicit_mode
        if explicit_mode in {"primary", "fallback", "manual"}
        else (candidate or primary_of(policy_item)).source_mode
    )
    if not src.get("sourceMode"):
        logger.warning(
            "[dashboard_payload] %s 的 _source.sourceMode 缺漏，依 registry 採 %s",
            source_record_id,
            source_mode,
        )
    fallback_reason = None
    if source_mode == "fallback":
        fallback_reason = str(
            src.get("fallbackReason")
            or label
            or f"依來源政策採用 {source_system} 備援"
        )
    source = SourceDescriptor(
        source_system=source_system,
        source_mode=source_mode,
        source_locator=str(src.get("sourceLocator") or source_path),
        source_field=source_field,
        source_record_id=source_record_id,
        observation_time=obs_dt,
        fetched_at=fetched_dt,
        fallback_reason=fallback_reason,
        workflow_run_id=workflow_run_id,
    )
    return {
        "evidence_id": generate_evidence_id(source_type, index),
        "source_type": source_type,
        "source_path": source_path,
        "observation_time": to_iso8601(obs_dt),
        "collection_time": col_iso,
        "sha256_hash": compute_sha256(content),
        "content_summary": summary,
        "content": content,
        "source": source.to_dict(),
    }


def _source_datetime(
    source_info: dict,
    key: str,
    fallback: datetime,
    source_record_id: str,
) -> datetime:
    """解析 dashboard 來源時間；缺漏/格式錯誤時保留舊有採集時間行為。"""
    value = source_info.get(key)
    if not value:
        logger.warning(
            "[dashboard_payload] %s 的 _source.%s 缺漏，退回 collection_time",
            source_record_id,
            key,
        )
        return fallback
    try:
        return parse_iso8601(str(value))
    except (TypeError, ValueError):
        logger.warning(
            "[dashboard_payload] %s 的 _source.%s 無法解析，退回 collection_time",
            source_record_id,
            key,
        )
        return fallback


def _optional_datetime(value) -> Optional[datetime]:
    """ISO 8601 字串 → datetime；缺漏或壞格式回 None（記錄用，不 fail-closed）。"""
    if not value:
        return None
    try:
        return parse_iso8601(str(value))
    except Exception:  # noqa: BLE001 — 帳本欄位解析失敗不得阻擋產報
        return None


# 備援命中時要標進 content 的新鮮度值；`live` 不標
_FRESHNESS_TO_MARK = frozenset({"fallback", "stale"})


def _mark_freshness(content: dict, source_info: dict) -> None:
    """把 dashboard `_source.freshness` 標進 content（DEVLOG-059 補強）。

    `report_composer._weather_freshness_notice()` 認的是 `content["data_freshness"]`；
    路徑甲（A1）在 `content_raw` 寫這個鍵，路徑乙原本沒寫，導致**同一次備援，
    dashboard 產出的報告正文不會有「非本報時點即時觀測值」警語**。
    路徑乙沒有 Hard Gate（`run_pipeline.py` 會清 `hard_gate_triggered` 續跑），
    少了正文警語等於過期備援值可以無聲進 docx，故補上。

    即時資料一個鍵都不加——`content` 是 SHA-256 的輸入，不得因此漂移。
    """
    freshness = str((source_info or {}).get("freshness") or "")
    if freshness in _FRESHNESS_TO_MARK:
        content["data_freshness"] = freshness


def _weather_source_system(item: str, source_info: dict) -> str:
    """氣象 evidence 的來源系統：以 registry 認得的 `sourceSystem` 為準。

    原本硬寫 `"CWA_API"`。備援上線後 dashboard 回的是 `WEATHER_STORE`，硬寫會讓
    同一次備援在路徑甲記 `WEATHER_STORE`、路徑乙記 `CWA_API`，且與 locator
    （`weather_observations`）自相矛盾。取法同 `_disaster_source_system`：
    只採 registry 認得的值，不讀 label 猜。
    """
    explicit = str((source_info or {}).get("sourceSystem") or "")
    if candidate_for(item, source_system=explicit):
        return explicit
    return primary_of(item).source_system


def _disaster_source_system(source_info: dict) -> str:
    """以明確 sourceSystem 或 locator 映射受控來源；不讀 label 猜模式。"""
    explicit = str((source_info or {}).get("sourceSystem") or "")
    if candidate_for("disasters", source_system=explicit):
        return explicit
    locator = str(
        (source_info or {}).get("sourceLocator")
        or (source_info or {}).get("endpoint")
        or ""
    ).casefold()
    if "snapshot" in locator or "tsv" in locator or "快照" in locator:
        return "TTFD_BOARD_TSV"
    if "board_query.py" in locator or "database" in locator or "資料庫" in locator:
        return "TTFD_BOARD_DB"
    return primary_of("disasters").source_system


def _station_label(content: dict) -> str:
    label = f"{content.get('township') or ''}{content.get('station_name') or ''}".strip()
    return label or "未知測站"


def _summarize_rainfall(content: dict) -> str:
    parts = [_station_label(content)]
    if content.get("rainfall_1hr") is not None:
        parts.append(f"1小時累積雨量 {content['rainfall_1hr']}mm")
    if content.get("rainfall_3hr") is not None:
        parts.append(f"3小時 {content['rainfall_3hr']}mm")
    if content.get("rainfall_24hr") is not None:
        parts.append(f"24小時 {content['rainfall_24hr']}mm")
    return "，".join(parts)


def _summarize_wind(content: dict) -> str:
    parts = [_station_label(content)]
    if content.get("wind_speed") is not None:
        parts.append(f"風速 {content['wind_speed']}m/s")
    if content.get("gust_speed") is not None:
        parts.append(f"陣風 {content['gust_speed']}m/s")
    direction = content.get("wind_direction")
    if direction not in (None, "", "-"):
        parts.append(f"風向 {direction}")
    return "，".join(parts)


def _summarize_disaster(disaster: dict) -> str:
    category = disaster.get("category") or "災情"
    department = disaster.get("department") or ""
    body = (disaster.get("content") or "").strip()
    head = f"[{category}]"
    if department:
        head += f" {department}："
    return (head + body)[:80]
