"""SourceDescriptor 與 Evidence source_type 共用白名單測試。"""

from datetime import datetime, timedelta, timezone

import pytest

from backend.agents.format_validation_gate import (
    VALID_SOURCE_TYPES as GATE_SOURCE_TYPES,
)
from backend.isa.primitives import VALID_SOURCE_TYPES as PRIMITIVE_SOURCE_TYPES
from backend.models.evidence import SourceDescriptor, VALID_SOURCE_TYPES


TZ = timezone(timedelta(hours=8))


def make_source_descriptor(**overrides) -> SourceDescriptor:
    values = {
        "source_system": "CWA_API",
        "source_mode": "primary",
        "source_locator": "O-A0002-001",
        "source_field": "rainfall_10min",
        "source_record_id": "C0Z200",
        "observation_time": datetime(2026, 3, 26, 10, 0, tzinfo=TZ),
        "fetched_at": datetime(2026, 3, 26, 10, 5, tzinfo=TZ),
        "workflow_run_id": "RUN-SOURCE-001",
    }
    values.update(overrides)
    return SourceDescriptor(**values)


class TestSourceDescriptorValid:

    def test_valid_descriptor_and_to_dict_serialize_datetimes(self):
        source = make_source_descriptor()

        data = source.to_dict()

        assert data["source_system"] == "CWA_API"
        assert data["observation_time"] == "2026-03-26T10:00:00+08:00"
        assert data["fetched_at"] == "2026-03-26T10:05:00+08:00"
        assert data["workflow_run_id"] == "RUN-SOURCE-001"

    def test_primary_does_not_require_fallback_reason(self):
        source = make_source_descriptor(source_mode="primary")
        assert source.fallback_reason is None

    def test_from_dict_round_trip_restores_datetimes(self):
        source = make_source_descriptor()

        restored = SourceDescriptor.from_dict(source.to_dict())

        assert restored == source
        assert isinstance(restored.observation_time, datetime)
        assert isinstance(restored.fetched_at, datetime)

    def test_from_dict_bad_data_warns_and_returns_none(self, caplog):
        restored = SourceDescriptor.from_dict({"source_system": "BROKEN"})

        assert restored is None
        assert "無法反序列化" in caplog.text


class TestFallbackReasonValidation:

    def test_fallback_reason_missing_raises(self):
        with pytest.raises(ValueError, match="fallback 來源必須提供 fallback_reason"):
            make_source_descriptor(source_mode="fallback")

    def test_fallback_reason_empty_raises(self):
        with pytest.raises(ValueError, match="fallback 來源必須提供 fallback_reason"):
            make_source_descriptor(source_mode="fallback", fallback_reason="")

    def test_fallback_reason_all_spaces_raises(self):
        with pytest.raises(ValueError, match="fallback 來源必須提供 fallback_reason"):
            make_source_descriptor(source_mode="fallback", fallback_reason="   ")


class TestLiteralValidation:

    def test_invalid_source_system_raises(self):
        with pytest.raises(ValueError):
            make_source_descriptor(source_system="UNKNOWN")

    def test_invalid_source_mode_raises(self):
        with pytest.raises(ValueError):
            make_source_descriptor(source_mode="secondary")


class TestSharedSourceTypeAllowlist:

    def test_all_consumers_use_the_exported_allowlist_object(self):
        assert GATE_SOURCE_TYPES is VALID_SOURCE_TYPES
        assert PRIMITIVE_SOURCE_TYPES is VALID_SOURCE_TYPES
        assert VALID_SOURCE_TYPES == ("CWA_API", "Fire_Dept_Scraper", "Diff_Log")
