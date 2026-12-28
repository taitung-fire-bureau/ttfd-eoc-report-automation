"""
A1 CWA Data Agent — 氣象署資料採集員
依據：multi_agent_architecture.md v1.1，第二章 Agent 角色定義
BDD：features/a1_cwa_agent.feature
TDD：tests/unit/test_a1_agent.py（29 tests passed ✅）

API 來源：
  雨量站：O-A0002-001  ObsTime.DateTime / RainfallElement.Past10Min.Precipitation
  氣象站：O-A0001-001  WeatherElement.WindSpeed / GustInfo.PeakGustSpeed
"""

import logging
from datetime import datetime
from typing import Optional

import requests

from backend.utils.public_errors import public_reason
from backend.config import settings
from backend.graph.state import EOCState, EvidenceMetadata
from backend.isa.primitives import (
    check_rainfall_physical_limit,
    check_time_order,
    compute_sha256,
    create_error,
    fetch_with_retry,
    generate_evidence_id,
    now_taipei,
    parse_iso8601,
)
from backend.models.evidence import EvidenceRecord, SourceDescriptor
from backend.services.schema_drift import (
    CWA_RAINFALL_SCHEMA,
    CWA_WEATHER_SCHEMA,
    detect_schema_drift,
    summarize_drift,
)
from backend.services import weather_fallback
from backend.services.source_policy import candidate_for, primary_of, resolve_mode

logger = logging.getLogger(__name__)

# 資料項 → 訊息用中文標籤（沿用既有 E001 描述字樣）
_ITEM_LABEL = {"rainfall": "雨量", "wind": "氣象"}

MISSING = "-99"   # CWA API 缺值標記


# ── LangGraph Node ──────────────────────────────────────────

def a1_cwa_agent(state: EOCState) -> dict:
    """
    LangGraph Node：A1 CWA Data Agent

    職責：
    1. 呼叫氣象署 API 取得臺東縣雨量、風速資料
    2. 計算 SHA-256 存證
    3. 封裝為標準 EvidenceMetadata
    4. 偵測異常（E001 / E003 / E005）
    5. 更新 EOCState
    """
    run_id = state.get("run_id", "")
    logger.info(f"[A1] 開始採集 CWA 資料，run_id={run_id}")

    collection_time = now_taipei()
    evidence_list: list[EvidenceMetadata] = []
    errors: list = []   # 只收集本 Agent 新增的錯誤；既有錯誤由 Annotated reducer 保留
    idx = {"n": 1}   # 用 dict 讓內部函式可修改
    rain_stations: list[dict] = []   # 供 EOC_WEATHER_DB 旁路入庫（evidence 不帶 content 原始欄位）
    wind_stations: list[dict] = []

    degradations: list[dict] = []

    # ── 採集雨量 ────────────────────────────────────────────

    _collect_dataset(
        item="rainfall",
        resource=settings.CWA_RAINFALL_RESOURCE,
        schema=CWA_RAINFALL_SCHEMA,
        builder=_build_rainfall_evidence,
        failure_severity="P1",
        collection_time=collection_time,
        idx=idx,
        run_id=run_id,
        evidence_list=evidence_list,
        errors=errors,
        live_stations=rain_stations,
        degradations=degradations,
    )

    # ── 採集風速 ────────────────────────────────────────────

    _collect_dataset(
        item="wind",
        resource=settings.CWA_WEATHER_RESOURCE,
        schema=CWA_WEATHER_SCHEMA,
        builder=_build_weather_evidence,
        failure_severity="P2",
        collection_time=collection_time,
        idx=idx,
        run_id=run_id,
        evidence_list=evidence_list,
        errors=errors,
        live_stations=wind_stations,
        degradations=degradations,
    )

    # ── 判斷 Hard Gate ──────────────────────────────────────

    hard_gate = any(
        err["severity"] in ("P1", "P2") and not err["resolved"]
        for err in errors
    )

    logger.info(
        f"[A1] 完成。evidence={len(evidence_list)} 筆，"
        f"errors={len(errors)}，hard_gate={hard_gate}"
    )

    # ── 常態性氣象觀測入庫────────────────
    # 失效不阻擋主流程——常態收集主力是 backend/scripts/weather_collect.py 排程，
    # 這裡是 pipeline 跑到時順手同步（同去重鍵，重複自動跳過）。
    # DEVLOG-059：備援開啟時**無條件寫**——這張表就是備援的唯一料源，
    # 若沿用 EOC_WEATHER_DB 預設 off，備援永遠讀不到東西（存了才有得退）。
    if (_weather_db_enabled() or weather_fallback.cwa_fallback_enabled()) and (
        rain_stations or wind_stations
    ):
        try:
            from backend.services import weather_store

            inserted = weather_store.insert_observations(
                weather_store.rows_from_stations(
                    rain_stations, wind_stations, collection_time.isoformat()
                )
            )
            logger.info(f"[A1] 氣象觀測入庫 {inserted} 筆（去重後）")
        except Exception as exc:
            logger.warning(f"[A1] 氣象觀測入庫失敗（忽略，不阻擋主流程）：{exc}")

    update: dict = {
        "raw_evidence": evidence_list,
        "active_errors": errors,
        "hard_gate_triggered": hard_gate,
    }
    if degradations:
        # ⚠ `source_degradations` 沒有 Annotated reducer，回傳即整份覆蓋。
        # `pipeline_board_enrich` 會在跑圖前先寫入 EMIC 降級記錄，這裡若直接回傳
        # 自己的清單會把它洗掉，帳本就少一筆 alarm——務必合併既有內容再回傳。
        update["source_degradations"] = list(state.get("source_degradations") or []) + degradations
    return update


def _collect_dataset(
    *,
    item: str,
    resource: str,
    schema,
    builder,
    failure_severity: str,
    collection_time: datetime,
    idx: dict,
    run_id: str,
    evidence_list: list,
    errors: list,
    live_stations: list,
    degradations: list,
) -> None:
    """採集單一資料項：即時 → 重試 → 備援三態。就地寫入傳入的累積器。

    雨量與風速的差別只有 resource／schema／builder／失敗嚴重度，備援政策完全相同，
    故收斂成同一段；兩邊各寫一次是 DEVLOG-053 那種「改了一邊忘了另一邊」的溫床。
    """
    label = _ITEM_LABEL.get(item, item)

    raw = fetch_with_retry(
        lambda: _call_cwa_api(resource),
        max_retries=settings.FETCH_MAX_RETRIES,
        wait_seconds=settings.FETCH_WAIT_SECONDS,
    )

    if raw is not None:
        # B2: 在解析之前先偵測 schema drift（上游 JSON 結構變動）
        errors.extend(_detect_and_record_drift(raw, schema))
        for station in _filter_taitung(raw):
            ev, errs = builder(station, collection_time, idx["n"], run_id=run_id)
            if ev:
                evidence_list.append(ev)
                live_stations.append(station)   # 只收主流程採信的測站（拒收者不入庫）
                idx["n"] += 1
            errors.extend(errs)
        return

    # ── 即時失敗 → 查歷史觀測庫備援（DEVLOG-059）─────────────
    outcome = weather_fallback.load_fallback(item, now=collection_time)
    timeout_desc = f"CWA {label} API 連續 {settings.FETCH_MAX_RETRIES} 次逾時"

    if outcome.status == "fallback":
        # 備援命中且在新鮮度門檻內：E001 降為 P3（記錄不阻擋），另立 E012 供稽核計數。
        errors.append(create_error("E001", "P3", f"{timeout_desc}（已自動切換歷史觀測庫備援）"))
        errors.append(create_error("E012", "P3", outcome.warning))
        severity = "P3"
        logger.warning("[A1] %s 即時失敗，已切備援：%s", label, outcome.warning)
    else:
        # 過期備援或完全沒有備援：維持原嚴重度並加開 E011，一律轉人工確認。
        errors.append(create_error("E001", failure_severity, timeout_desc))
        errors.append(create_error("E011", "P2", outcome.warning))
        severity = "P2"
        logger.error("[A1] %s 即時與備援皆不可用／已過期：%s", label, outcome.warning)

    degradations.append(outcome.as_record(trigger="source_down", severity=severity))

    if not outcome.usable:
        return

    for station in outcome.stations:
        ev, errs = builder(
            station,
            collection_time,
            idx["n"],
            run_id=run_id,
            runtime_id="weather_store",
            fallback_reason=outcome.reason,
            freshness=outcome.freshness,
        )
        if ev:
            evidence_list.append(ev)
            idx["n"] += 1
        errors.extend(errs)


def _weather_source(
    item: str,
    *,
    runtime_id: str,
    fallback_reason: str | None,
    source_record_id: str,
    source_field: str,
    observation_time: datetime,
    fetched_at: datetime,
    run_id: str,
) -> tuple[SourceDescriptor, str]:
    """依 registry 決定來源九欄，回 (descriptor, source_path)。

    DEVLOG-058：來源模式查集中式 registry，不在 agent 內硬寫優先序。
    DEVLOG-059：source_system／locator 也一併交給 registry，備援與即時共用同一段。
    """
    candidate = candidate_for(item, runtime_id=runtime_id) or primary_of(item)
    source_mode, default_reason = resolve_mode(item, runtime_id=runtime_id)
    if candidate.runtime_id == "cwa":
        source_path = f"{settings.CWA_API_BASE}/{candidate.locator}"
    else:
        source_path = f"氣象排程歷史觀測庫:{candidate.locator}"
    descriptor = SourceDescriptor(
        source_system=candidate.source_system,
        source_mode=source_mode,
        fallback_reason=(fallback_reason or default_reason) if source_mode == "fallback" else None,
        source_locator=candidate.locator,
        source_field=source_field,
        source_record_id=source_record_id,
        observation_time=observation_time,
        fetched_at=fetched_at,
        workflow_run_id=run_id,
    )
    return descriptor, source_path


def _weather_db_enabled() -> bool:
    """EOC_WEATHER_DB 旗標（on/1/true/yes 視為開啟；預設 off）。"""
    import os

    return (os.getenv("EOC_WEATHER_DB") or "off").strip().lower() in {"on", "1", "true", "yes"}


# ── B2 Schema Drift 偵測 ────────────────────────────────────

def _detect_and_record_drift(payload: dict, schema) -> list[dict]:
    """B2: 偵測 schema drift 並轉為 ActiveError 清單。

    每組 drift 合成單一 E007 ActiveError；critical drift 提升為 P2 並可能觸發
    Hard Gate（因 critical 表示後續解析會失敗），warn drift 為 P3 警示。
    """
    drift_events = detect_schema_drift(payload, schema)
    if not drift_events:
        return []

    summary = summarize_drift(drift_events, schema.source_name) or schema.source_name
    has_critical = any(e.critical for e in drift_events)
    severity = "P2" if has_critical else "P3"
    logger.warning(f"[A1] E007 schema drift（{severity}）：{summary}")
    return [create_error("E007", severity, summary)]


# ── API 呼叫 ────────────────────────────────────────────────

def _call_cwa_api(resource_id: str, *, timeout: float | None = None) -> dict:
    """呼叫 CWA 開放資料 API，回傳完整 JSON"""
    if not settings.CWA_API_TOKEN:
        raise ValueError("CWA_API_TOKEN 未設定，請在 .env 加入 CWA_API_TOKEN=your_token")

    url = f"{settings.CWA_API_BASE}/{resource_id}"
    resp = requests.get(
        url,
        params={"Authorization": settings.CWA_API_TOKEN, "format": "JSON"},
        timeout=settings.AGENT_TIMEOUT_SEC if timeout is None else timeout,
        verify=settings.CWA_SSL_VERIFY,
    )
    resp.raise_for_status()
    return resp.json()


def _filter_taitung(raw: dict) -> list[dict]:
    """只保留臺東縣測站"""
    stations = raw.get("records", {}).get("Station", [])
    return [
        s for s in stations
        if s.get("GeoInfo", {}).get("CountyName") == settings.TARGET_COUNTY
    ]


# ── 雨量 Evidence 建立 ──────────────────────────────────────

def _build_rainfall_evidence(
    station: dict,
    collection_time: datetime,
    index: int,
    run_id: str = "",
    *,
    runtime_id: str = "cwa",
    fallback_reason: Optional[str] = None,
    freshness: str = "live",
) -> tuple[Optional[EvidenceMetadata], list]:
    """
    從單一測站的 rainfall 資料建立 EvidenceRecord
    回傳：(EvidenceMetadata | None, [errors])

    `runtime_id="weather_store"` 時走備援：測站 dict 由
    `weather_fallback.stations_from_rows()` 還原成 API 原始形狀，
    因此 E003／E005／SHA-256／content_summary 全部沿用同一段程式，
    差別只在來源九欄與 `data_freshness` 標記。
    """
    errors = []

    try:
        obs_time = parse_iso8601(station["ObsTime"]["DateTime"])
    except (KeyError, ValueError) as e:
        errors.append(create_error("E002", "P2", public_reason(e)))
        return None, errors

    # E003：時間排序
    if check_time_order(obs_time, collection_time):
        errors.append(create_error(
            "E003", "P2",
            f"{station['StationName']} observation_time({obs_time}) > collection_time({collection_time})"
        ))
        return None, errors

    rainfall_10min = _safe_float(
        station.get("RainfallElement", {})
               .get("Past10Min", {})
               .get("Precipitation")
    )
    rainfall_1hr = _safe_float(
        station.get("RainfallElement", {}).get("Past1hr", {}).get("Precipitation")
    )
    rainfall_24hr = _safe_float(
        station.get("RainfallElement", {}).get("Past24hr", {}).get("Precipitation")
    )

    # E005：物理極限
    if rainfall_10min is not None and check_rainfall_physical_limit(rainfall_10min):
        errors.append(create_error(
            "E005", "P1",
            f"數值偏離物理極限：{station['StationName']} "
            f"10 分鐘雨量 {rainfall_10min}mm > {settings.RAINFALL_10MIN_LIMIT}mm"
        ))

    content_raw = {
        "station_id": station.get("StationId"),
        "station_name": station.get("StationName"),
        "township": station.get("GeoInfo", {}).get("TownName"),
        "rainfall_10min": rainfall_10min,
        "rainfall_1hr": rainfall_1hr,
        "rainfall_24hr": rainfall_24hr,
        "obs_time": station["ObsTime"]["DateTime"],
    }
    if freshness != "live":
        # 只有備援才加這個鍵：即時路徑的 content_raw 一個位元組都不動，
        # 既有 SHA-256 存證與 golden 樣本不受影響。
        content_raw["data_freshness"] = freshness

    source, source_path = _weather_source(
        "rainfall",
        runtime_id=runtime_id,
        fallback_reason=fallback_reason,
        source_record_id=station.get("StationId") or "",
        source_field="rainfall_10min",
        observation_time=obs_time,
        fetched_at=collection_time,
        run_id=run_id,
    )

    try:
        record = EvidenceRecord(
            evidence_id=generate_evidence_id("CWA_API", index),
            source_type="CWA_API",
            source_path=source_path,
            observation_time=obs_time,
            collection_time=collection_time,
            sha256_hash=compute_sha256(content_raw),
            content_raw=content_raw,
            content_summary=_summarize_rainfall(content_raw),
            source=source,
        )
        return record.to_evidence_metadata(), errors

    except Exception as e:
        errors.append(create_error("E002", "P2", public_reason(e)))
        return None, errors


# ── 風速 Evidence 建立 ──────────────────────────────────────

def _build_weather_evidence(
    station: dict,
    collection_time: datetime,
    index: int,
    run_id: str = "",
    *,
    runtime_id: str = "cwa",
    fallback_reason: Optional[str] = None,
    freshness: str = "live",
) -> tuple[Optional[EvidenceMetadata], list]:
    """從單一測站的 weather 資料建立 EvidenceRecord（備援語意同雨量版）"""
    errors = []

    try:
        obs_time = parse_iso8601(station["ObsTime"]["DateTime"])
    except (KeyError, ValueError) as e:
        errors.append(create_error("E002", "P2", public_reason(e)))
        return None, errors

    if check_time_order(obs_time, collection_time):
        errors.append(create_error("E003", "P2", f"{station['StationName']} 時間排序異常"))
        return None, errors

    we = station.get("WeatherElement", {})
    wind_speed = _safe_float(we.get("WindSpeed"))
    gust_speed = _safe_float(we.get("GustInfo", {}).get("PeakGustSpeed"))
    wind_dir   = we.get("WindDirection", "")

    content_raw = {
        "station_id": station.get("StationId"),
        "station_name": station.get("StationName"),
        "township": station.get("GeoInfo", {}).get("TownName"),
        "wind_speed": wind_speed,
        "gust_speed": gust_speed,
        "wind_direction": wind_dir,
        "obs_time": station["ObsTime"]["DateTime"],
    }
    if freshness != "live":
        content_raw["data_freshness"] = freshness

    source, source_path = _weather_source(
        "wind",
        runtime_id=runtime_id,
        fallback_reason=fallback_reason,
        source_record_id=station.get("StationId") or "",
        source_field="wind_speed",
        observation_time=obs_time,
        fetched_at=collection_time,
        run_id=run_id,
    )

    try:
        record = EvidenceRecord(
            evidence_id=generate_evidence_id("CWA_API", index),
            source_type="CWA_API",
            source_path=source_path,
            observation_time=obs_time,
            collection_time=collection_time,
            sha256_hash=compute_sha256(content_raw),
            content_raw=content_raw,
            content_summary=_summarize_weather(content_raw),
            source=source,
        )
        return record.to_evidence_metadata(), errors

    except Exception as e:
        errors.append(create_error("E002", "P2", public_reason(e)))
        return None, errors


# ── 輔助函式 ────────────────────────────────────────────────

def _safe_float(value) -> Optional[float]:
    """將 CWA 欄位值轉為 float，MISSING（-99）回傳 None"""
    if value is None or str(value) == MISSING:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _summarize_rainfall(data: dict) -> str:
    """生成雨量摘要（供 A5 來源標註用）"""
    name     = data.get("station_name", "未知測站")
    township = data.get("township", "")
    r10      = data.get("rainfall_10min")
    r1h      = data.get("rainfall_1hr")
    r24      = data.get("rainfall_24hr")

    parts = [f"{township}{name}"]
    if r10 is not None:
        parts.append(f"10 分鐘累積雨量 {r10}mm")
    if r1h is not None:
        parts.append(f"1 小時 {r1h}mm")
    if r24 is not None:
        parts.append(f"24 小時 {r24}mm")
    return "，".join(parts)


def _summarize_weather(data: dict) -> str:
    """生成風速摘要（供 A5 來源標註用）"""
    name      = data.get("station_name", "未知測站")
    township  = data.get("township", "")
    wind      = data.get("wind_speed")
    gust      = data.get("gust_speed")
    direction = data.get("wind_direction")

    parts = [f"{township}{name}"]
    if wind is not None:
        parts.append(f"風速 {wind}m/s")
    if gust is not None:
        parts.append(f"陣風 {gust}m/s")
    if direction:
        parts.append(f"風向 {direction}°")
    return "，".join(parts)
