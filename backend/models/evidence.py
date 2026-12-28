"""
Evidence Layer Pydantic Schema
對應架構文件 v1.1 第五章：Evidence Metadata 標準格式
"""

import hashlib
import json
import logging
from datetime import datetime, timedelta
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator

from backend.isa.primitives import to_iso8601
from backend.models.source_types import SourceType, VALID_SOURCE_TYPES

logger = logging.getLogger(__name__)

# B3：data_valid_until TTL 依 source_type
# 對應資料來源更新頻率：CWA 10 min 一更、Fire 看板 3 hr 一更、Diff 紀錄 24 hr
DATA_VALID_TTL_MINUTES: dict[str, int] = {
    "CWA_API": 10,
    "Fire_Dept_Scraper": 180,
    "Diff_Log": 1440,
}


def compute_data_valid_until(source_type: str, observation_time: datetime) -> Optional[str]:
    """依 source_type 推算資料失效時刻（ISO 8601）。未知 source_type 回 None。"""
    ttl = DATA_VALID_TTL_MINUTES.get(source_type)
    if ttl is None:
        return None
    return (observation_time + timedelta(minutes=ttl)).isoformat()


class SourceDescriptor(BaseModel):
    """單一來源描述：Evidence 與結構化數值共用。"""

    source_system: Literal[
        "CWA_API",
        "TTFD_BOARD_DB",
        "TTFD_BOARD_TSV",
        "TTFD_BOARD_WEB",
        "EMIC_A3",
        "GOOGLE_SHEETS",
        "WEATHER_STORE",
        "MANUAL",
        "DIFF_LOG",
    ]
    source_mode: Literal["primary", "fallback", "manual"]
    source_locator: str
    source_field: str
    source_record_id: str
    observation_time: datetime
    fetched_at: datetime
    fallback_reason: Optional[str] = None
    workflow_run_id: str = ""

    @model_validator(mode="after")
    def validate_fallback_reason(self) -> "SourceDescriptor":
        """fallback 來源必須說明降級原因。"""
        if self.source_mode == "fallback" and not (
            self.fallback_reason and self.fallback_reason.strip()
        ):
            raise ValueError("fallback 來源必須提供 fallback_reason")
        return self

    def to_dict(self) -> dict[str, Any]:
        """轉成可安全寫入 TypedDict state 的 JSON-friendly dict。"""
        data = self.model_dump()
        data["observation_time"] = to_iso8601(self.observation_time)
        data["fetched_at"] = to_iso8601(self.fetched_at)
        return data

    @classmethod
    def from_dict(cls, data: Any) -> Optional["SourceDescriptor"]:
        """由 state/session JSON 還原來源；壞資料警告後略過，不阻斷舊流程。"""
        if isinstance(data, cls):
            return data
        if not isinstance(data, dict):
            logger.warning("[SourceDescriptor] 來源資料不是物件，已略過")
            return None
        try:
            return cls.model_validate(data)
        except Exception as exc:  # Pydantic 驗證錯誤一律視為可降級的舊/壞資料
            logger.warning("[SourceDescriptor] 來源資料無法反序列化，已略過：%s", exc)
            return None


class EvidenceRecord(BaseModel):
    """
    每筆採集資料的標準 Evidence 記錄
    A1、A2 產出時必須符合此 Schema
    """

    evidence_id: str = Field(
        ...,
        pattern=r"^EVD-\d{8}-(CWA|FIRE|DIFF)-\d{3}$",
        description="格式：EVD-YYYYMMDD-SOURCE-NNN",
        examples=["EVD-20260326-CWA-001", "EVD-20260326-FIRE-003"]
    )

    source_type: SourceType = Field(
        ..., description="資料來源類型"
    )

    source_path: str = Field(
        ..., description="原始 API 端點 URL 或 HTML 路徑"
    )

    observation_time: datetime = Field(
        ..., description="資料發生時間（t_obs），精度至秒"
    )

    collection_time: datetime = Field(
        ..., description="系統取得資料時間（t_col），精度至秒"
    )

    sha256_hash: str = Field(
        ..., min_length=64, max_length=64,
        description="原始資料的 SHA-256 雜湊值"
    )

    content_raw: dict | str = Field(
        ..., description="原始資料（JSON dict 或 HTML 字串）"
    )

    content_summary: str = Field(
        ..., max_length=200,
        description="人類可讀摘要，供 A5 來源標註使用"
    )

    data_lag_minutes: Optional[float] = Field(
        None, description="t_col - t_obs（分鐘），若超過 15 分鐘報告加警語"
    )

    source: Optional[SourceDescriptor] = Field(
        None, description="原始來源的結構化描述"
    )

    # ── 驗證器 ─────────────────────────────────────────────

    @model_validator(mode="after")
    def validate_time_order(self) -> "EvidenceRecord":
        """E003：Observation Time 不可晚於 Collection Time"""
        if self.observation_time > self.collection_time:
            raise ValueError(
                "E003: observation_time 不可晚於 collection_time。"
                f"obs={self.observation_time}, col={self.collection_time}"
            )
        return self

    @model_validator(mode="after")
    def compute_data_lag(self) -> "EvidenceRecord":
        """自動計算 Data Lag（分鐘）"""
        delta = self.collection_time - self.observation_time
        self.data_lag_minutes = round(delta.total_seconds() / 60, 2)
        return self

    # ── 工廠方法 ────────────────────────────────────────────

    @classmethod
    def compute_hash(cls, content: dict | str) -> str:
        """計算原始資料的 SHA-256 Hash"""
        raw = json.dumps(content, ensure_ascii=False, sort_keys=True) \
              if isinstance(content, dict) else content
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def to_evidence_metadata(self) -> dict:
        """轉換為 EOCState 中使用的 EvidenceMetadata 格式。

        B3: `data_valid_until` 由 `compute_data_valid_until()` 依 source_type 推算 —
        CWA 10 min / Fire 3 hr / Diff 24 hr。下游可用此判斷 previous 是否仍可 reuse。
        """
        valid_until = compute_data_valid_until(self.source_type, self.observation_time)
        meta = {
            "evidence_id": self.evidence_id,
            "source_type": self.source_type,
            "source_path": self.source_path,
            "observation_time": self.observation_time.isoformat(),
            "collection_time": self.collection_time.isoformat(),
            "sha256_hash": self.sha256_hash,
            "content_summary": self.content_summary,
            "content": self.content_raw,
        }
        if self.source is not None:
            meta["source"] = self.source.to_dict()
        if valid_until is not None:
            meta["data_valid_until"] = valid_until
        return meta

    def has_data_lag_warning(self) -> bool:
        """超過 15 分鐘 Data Lag 需在報告中加警語"""
        return (self.data_lag_minutes or 0) > 15


class RainfallReading(BaseModel):
    """A1 採集的雨量資料"""
    station_id: str
    station_name: str
    township: str
    rainfall_10min: float = Field(..., ge=0, le=300,
        description="10 分鐘累積雨量（mm），超過 300mm 觸發 E005")
    rainfall_1hr: float = Field(..., ge=0)
    rainfall_24hr: float = Field(..., ge=0)
    observation_time: datetime


class WindReading(BaseModel):
    """A1 採集的風速資料"""
    station_id: str
    station_name: str
    wind_speed: float = Field(..., ge=0, description="平均風速（m/s）")
    gust_speed: float = Field(..., ge=0, description="最大陣風（m/s）")
    wind_direction: str
    observation_time: datetime
