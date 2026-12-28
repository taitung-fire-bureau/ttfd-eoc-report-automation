"""
TDD 測試：A1 CWA Data Agent
對應 BDD：features/a1_cwa_agent.feature
Red → Green → Refactor 流程

執行：pytest tests/unit/test_a1_agent.py -v
"""

import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

from backend.models.evidence import EvidenceRecord
from backend.isa.primitives import (
    compute_sha256,
    generate_evidence_id,
    compute_data_lag_minutes,
    create_error,
    check_rainfall_physical_limit,
    check_time_order,
    should_trigger_hard_gate,
    fetch_with_retry,
    now_taipei,
)

TZ = timezone(timedelta(hours=8))


# ── Fixtures ────────────────────────────────────────────────

@pytest.fixture
def valid_obs_time():
    return datetime(2026, 3, 26, 10, 0, 0, tzinfo=TZ)


@pytest.fixture
def valid_col_time():
    return datetime(2026, 3, 26, 10, 2, 15, tzinfo=TZ)


@pytest.fixture
def valid_evidence(valid_obs_time, valid_col_time):
    """合法的 EvidenceRecord"""
    content = {"station": "卑南", "rainfall_10min": 42.0}
    return EvidenceRecord(
        evidence_id="EVD-20260326-CWA-001",
        source_type="CWA_API",
        source_path="https://opendata.cwa.gov.tw/api/v1/station",
        observation_time=valid_obs_time,
        collection_time=valid_col_time,
        sha256_hash=compute_sha256(content),
        content_raw=content,
        content_summary="卑南鄉 10 分鐘累積雨量 42mm",
    )


# ── Evidence Metadata 欄位完整性 ────────────────────────────

class TestEvidenceMetadataFields:

    def test_evidence_id_present(self, valid_evidence):
        assert valid_evidence.evidence_id is not None

    def test_sha256_present(self, valid_evidence):
        assert len(valid_evidence.sha256_hash) == 64

    def test_observation_time_present(self, valid_evidence):
        assert valid_evidence.observation_time is not None

    def test_collection_time_present(self, valid_evidence):
        assert valid_evidence.collection_time is not None

    def test_source_path_present(self, valid_evidence):
        assert valid_evidence.source_path.startswith("https://")

    def test_collection_time_after_observation_time(self, valid_evidence):
        assert valid_evidence.collection_time >= valid_evidence.observation_time


# ── Evidence ID 格式 ────────────────────────────────────────

class TestEvidenceIDFormat:

    def test_evidence_id_format(self):
        eid = generate_evidence_id("CWA_API", 1)
        parts = eid.split("-")
        assert parts[0] == "EVD"
        assert len(parts[1]) == 8          # YYYYMMDD
        assert parts[2] == "CWA"
        assert len(parts[3]) == 3          # NNN

    def test_evidence_id_fire_format(self):
        eid = generate_evidence_id("Fire_Dept_Scraper", 3)
        assert "FIRE" in eid
        assert eid.endswith("003")

    def test_evidence_id_pydantic_validation(self, valid_obs_time, valid_col_time):
        """Pydantic 正規表達式驗證 evidence_id 格式"""
        content = {"test": 1}
        record = EvidenceRecord(
            evidence_id="EVD-20260326-CWA-001",
            source_type="CWA_API",
            source_path="https://example.com",
            observation_time=valid_obs_time,
            collection_time=valid_col_time,
            sha256_hash=compute_sha256(content),
            content_raw=content,
            content_summary="測試",
        )
        assert record.evidence_id == "EVD-20260326-CWA-001"


# ── SHA-256 可重現性 ────────────────────────────────────────

class TestSHA256:

    def test_sha256_reproducible(self):
        content = {"rainfall": 42.0, "station": "卑南"}
        hash1 = compute_sha256(content)
        hash2 = compute_sha256(content)
        assert hash1 == hash2

    def test_sha256_length(self):
        assert len(compute_sha256({"a": 1})) == 64

    def test_sha256_different_content_different_hash(self):
        h1 = compute_sha256({"rainfall": 42.0})
        h2 = compute_sha256({"rainfall": 43.0})
        assert h1 != h2

    def test_sha256_key_order_invariant(self):
        """dict key 順序不影響 hash"""
        h1 = compute_sha256({"a": 1, "b": 2})
        h2 = compute_sha256({"b": 2, "a": 1})
        assert h1 == h2


# ── E001：網路傳輸異常 ──────────────────────────────────────

class TestE001NetworkError:

    def test_fetch_with_retry_fails_after_max_retries(self):
        mock_fn = MagicMock(side_effect=ConnectionError("timeout"))
        result = fetch_with_retry(mock_fn, max_retries=3, wait_seconds=0)
        assert result is None
        assert mock_fn.call_count == 3

    def test_fetch_with_retry_succeeds_on_second_attempt(self):
        mock_fn = MagicMock(side_effect=[ConnectionError("timeout"), {"data": "ok"}])
        result = fetch_with_retry(mock_fn, max_retries=3, wait_seconds=0)
        assert result == {"data": "ok"}
        assert mock_fn.call_count == 2

    def test_e001_error_structure(self):
        error = create_error("E001", "P1", "CWA API 連續 3 次逾時")
        assert error["code"] == "E001"
        assert error["severity"] == "P1"
        assert error["resolved"] is False
        assert "triggered_at" in error

    def test_hard_gate_triggered_on_p1_error(self):
        errors = [create_error("E001", "P1", "逾時")]
        assert should_trigger_hard_gate(errors) is True

    def test_hard_gate_not_triggered_on_p4_error(self):
        errors = [create_error("E001", "P4", "僅記錄")]
        assert should_trigger_hard_gate(errors) is False

    def test_hard_gate_not_triggered_when_error_resolved(self):
        error = create_error("E001", "P1", "逾時")
        error["resolved"] = True
        assert should_trigger_hard_gate([error]) is False


# ── E005：數值偏離物理極限 ──────────────────────────────────

class TestE005PhysicalLimit:

    def test_rainfall_over_300mm_triggers_e005(self):
        assert check_rainfall_physical_limit(350.0) is True

    def test_rainfall_exactly_300mm_not_triggers_e005(self):
        assert check_rainfall_physical_limit(300.0) is False

    def test_rainfall_under_300mm_not_triggers_e005(self):
        assert check_rainfall_physical_limit(42.0) is False

    def test_pydantic_rejects_rainfall_over_300(self, valid_obs_time, valid_col_time):
        from backend.models.evidence import RainfallReading
        with pytest.raises(Exception):
            RainfallReading(
                station_id="C0Z200",
                station_name="卑南",
                township="卑南鄉",
                rainfall_10min=350.0,   # 超過 300，Pydantic 應拒絕
                rainfall_1hr=500.0,
                rainfall_24hr=800.0,
                observation_time=valid_obs_time,
            )


# ── E003：時間排序異常 ──────────────────────────────────────

class TestE003TimeOrder:

    def test_obs_time_after_col_time_triggers_e003(self):
        obs = datetime(2026, 3, 26, 10, 5, 0, tzinfo=TZ)
        col = datetime(2026, 3, 26, 10, 0, 0, tzinfo=TZ)
        assert check_time_order(obs, col) is True

    def test_normal_time_order_no_e003(self):
        obs = datetime(2026, 3, 26, 10, 0, 0, tzinfo=TZ)
        col = datetime(2026, 3, 26, 10, 2, 0, tzinfo=TZ)
        assert check_time_order(obs, col) is False

    def test_pydantic_rejects_inverted_time(self):
        obs = datetime(2026, 3, 26, 10, 5, 0, tzinfo=TZ)
        col = datetime(2026, 3, 26, 10, 0, 0, tzinfo=TZ)
        content = {"test": 1}
        with pytest.raises(Exception, match="E003"):
            EvidenceRecord(
                evidence_id="EVD-20260326-CWA-001",
                source_type="CWA_API",
                source_path="https://example.com",
                observation_time=obs,
                collection_time=col,
                sha256_hash=compute_sha256(content),
                content_raw=content,
                content_summary="測試",
            )


# ── Data Lag 警告 ────────────────────────────────────────────

class TestDataLag:

    def test_data_lag_calculation(self):
        obs = datetime(2026, 3, 26, 10, 0, 0, tzinfo=TZ)
        col = datetime(2026, 3, 26, 10, 20, 0, tzinfo=TZ)
        lag = compute_data_lag_minutes(obs, col)
        assert lag == 20.0

    def test_data_lag_warning_over_15min(self, valid_obs_time):
        late_col = datetime(2026, 3, 26, 10, 20, 0, tzinfo=TZ)
        content = {"test": 1}
        record = EvidenceRecord(
            evidence_id="EVD-20260326-CWA-001",
            source_type="CWA_API",
            source_path="https://example.com",
            observation_time=valid_obs_time,
            collection_time=late_col,
            sha256_hash=compute_sha256(content),
            content_raw=content,
            content_summary="測試",
        )
        assert record.has_data_lag_warning() is True

    def test_no_data_lag_warning_under_15min(self, valid_evidence):
        assert valid_evidence.has_data_lag_warning() is False
