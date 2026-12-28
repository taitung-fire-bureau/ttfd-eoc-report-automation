"""Unit tests for B3 `data_valid_until` on EvidenceRecord.to_evidence_metadata().

TODO-B3（EvidenceMetadata 隱含欄位）。
TTL 依 source_type 而定：CWA 10 min / Fire 3 hr / Diff 24 hr。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.models.evidence import (
    DATA_VALID_TTL_MINUTES,
    EvidenceRecord,
    SourceDescriptor,
    compute_data_valid_until,
)

TZ = timezone(timedelta(hours=8))


def _make_record(
    *,
    source_type: str = "CWA_API",
    obs_time: datetime | None = None,
    col_time: datetime | None = None,
) -> EvidenceRecord:
    obs = obs_time or datetime(2026, 6, 1, 8, 0, tzinfo=TZ)
    col = col_time or (obs + timedelta(minutes=2))
    return EvidenceRecord(
        evidence_id="EVD-20260601-CWA-001" if source_type == "CWA_API" else (
            "EVD-20260601-FIRE-001" if source_type == "Fire_Dept_Scraper" else "EVD-20260601-DIFF-001"
        ),
        source_type=source_type,
        source_path="https://example.test/api",
        observation_time=obs,
        collection_time=col,
        sha256_hash="a" * 64,
        content_raw={"x": 1},
        content_summary="dummy",
    )


def test_data_valid_ttl_table_covers_three_sources():
    assert set(DATA_VALID_TTL_MINUTES.keys()) == {"CWA_API", "Fire_Dept_Scraper", "Diff_Log"}


def test_compute_data_valid_until_cwa_is_obs_plus_10min():
    obs = datetime(2026, 6, 1, 8, 0, tzinfo=TZ)
    got = compute_data_valid_until("CWA_API", obs)
    assert got is not None
    expected = (obs + timedelta(minutes=10)).isoformat()
    assert got == expected


def test_compute_data_valid_until_fire_is_obs_plus_3hr():
    obs = datetime(2026, 6, 1, 8, 0, tzinfo=TZ)
    got = compute_data_valid_until("Fire_Dept_Scraper", obs)
    assert got == (obs + timedelta(hours=3)).isoformat()


def test_compute_data_valid_until_diff_is_obs_plus_24hr():
    obs = datetime(2026, 6, 1, 8, 0, tzinfo=TZ)
    got = compute_data_valid_until("Diff_Log", obs)
    assert got == (obs + timedelta(hours=24)).isoformat()


def test_compute_data_valid_until_unknown_source_returns_none():
    obs = datetime(2026, 6, 1, 8, 0, tzinfo=TZ)
    assert compute_data_valid_until("UNKNOWN_SOURCE", obs) is None


def test_to_evidence_metadata_includes_data_valid_until_for_known_source():
    record = _make_record(source_type="CWA_API")
    meta = record.to_evidence_metadata()
    assert "data_valid_until" in meta
    # CWA TTL = 10 min
    expected = (record.observation_time + timedelta(minutes=10)).isoformat()
    assert meta["data_valid_until"] == expected


def test_to_evidence_metadata_omits_data_valid_until_for_unknown_source():
    """如果未來新增非 CWA/Fire/Diff 來源，meta 不應有 data_valid_until 鍵（讓消費端決定處置）。"""
    # 直接呼叫 compute；Pydantic Literal 限制 source_type 為 3 種，故走純函式測試
    obs = datetime(2026, 6, 1, 8, 0, tzinfo=TZ)
    assert compute_data_valid_until("SomeNewSource", obs) is None


def test_to_evidence_metadata_preserves_existing_keys():
    """B3 加入欄位不應破壞既有 keys（A4 / A5 仍依賴 evidence_id / source_type 等）。"""
    record = _make_record()
    meta = record.to_evidence_metadata()
    for key in (
        "evidence_id",
        "source_type",
        "source_path",
        "observation_time",
        "collection_time",
        "sha256_hash",
        "content_summary",
    ):
        assert key in meta, f"missing legacy key: {key}"


def test_to_evidence_metadata_includes_content_raw():
    record = _make_record()

    meta = record.to_evidence_metadata()

    assert meta["content"] == {"x": 1}


def test_to_evidence_metadata_includes_serialized_source_when_present():
    record = _make_record()
    record.source = SourceDescriptor(
        source_system="CWA_API",
        source_mode="primary",
        source_locator="O-A0002-001",
        source_field="rainfall_10min",
        source_record_id="C0Z200",
        observation_time=record.observation_time,
        fetched_at=record.collection_time,
        workflow_run_id="RUN-META-001",
    )

    meta = record.to_evidence_metadata()

    assert meta["source"]["source_record_id"] == "C0Z200"
    assert meta["source"]["observation_time"] == record.observation_time.isoformat()
    assert meta["source"]["fetched_at"] == record.collection_time.isoformat()


def test_to_evidence_metadata_omits_source_when_none():
    meta = _make_record().to_evidence_metadata()
    assert "source" not in meta
