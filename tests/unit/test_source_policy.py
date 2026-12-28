"""WP6 集中式來源政策與四種可用性判定。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.models.evidence import SourceDescriptor
from backend.services import source_policy as policy

TZ8 = timezone(timedelta(hours=8))


class TestRegistry:

    def test_equipment_dispatch_policy_is_board_then_tsv_then_emic(self):
        candidates = policy.policy_for("equipment_dispatch")
        assert [item.runtime_id for item in candidates] == ["db", "tsv", "emic"]
        assert policy.primary_of("equipment_dispatch").source_system == "TTFD_BOARD_DB"
        assert [item.source_system for item in policy.fallbacks_of("equipment_dispatch")] == [
            "TTFD_BOARD_TSV", "EMIC_A3",
        ]

    def test_every_registry_candidate_uses_source_descriptor_legal_values(self):
        now = datetime(2026, 8, 27, 9, 0, tzinfo=TZ8)
        for item, candidates in policy.SOURCE_POLICY.items():
            assert candidates, item
            for candidate in candidates:
                SourceDescriptor(
                    source_system=candidate.source_system,
                    source_mode=candidate.source_mode,
                    source_locator=candidate.locator,
                    source_field="test",
                    source_record_id="test#1",
                    observation_time=now,
                    fetched_at=now,
                    fallback_reason="測試備援原因" if candidate.source_mode == "fallback" else None,
                )

    def test_unknown_item_is_explicit_error(self):
        with pytest.raises(KeyError, match="未登記"):
            policy.policy_for("unknown_item")


class TestAvailabilityPredicates:

    def test_missing_distinguishes_empty_from_zero(self):
        assert all(policy.is_missing(value) for value in (None, "", "  ", [], {}))
        assert policy.is_missing(0) is False
        assert policy.is_missing([0]) is False

    def test_invalid_equipment_rejects_type_negative_and_outlier(self):
        assert policy.is_invalid("bad", "equipment_dispatch") is True
        assert policy.is_invalid([{"鄉鎮市": "臺東市", "消防人": -1}], "equipment_dispatch") is True
        assert policy.is_invalid([{"鄉鎮市": "臺東市", "消防人": 1000001}], "equipment_dispatch") is True
        assert policy.is_invalid([{"鄉鎮市": "臺東市", "消防人": 12}], "equipment_dispatch") is False
        assert policy.is_invalid([{"hr1": 301}], "rainfall") is True
        assert policy.is_invalid([{"gust": 80}], "wind") is False

    def test_stale_uses_item_ttl_and_handles_bad_time_without_raise(self):
        now = datetime(2026, 8, 27, 12, 0, tzinfo=TZ8)
        assert policy.is_stale(now - timedelta(minutes=361), "equipment_dispatch", now) is True
        assert policy.is_stale(now - timedelta(minutes=359), "equipment_dispatch", now) is False
        assert policy.is_stale("not-a-time", "equipment_dispatch", now) is False

    def test_source_down_preserves_value_error_as_configuration_error(self):
        assert policy.is_source_down(RuntimeError("db timeout")) is True
        assert policy.is_source_down(ValueError("缺 EOC_BOARD_DB_URL")) is False
        assert policy.is_source_down({"ok": False}) is True
        assert policy.is_source_down({"status": "timeout"}) is True
        assert policy.is_source_down(503) is True
        assert policy.is_source_down({"ok": True}) is False


class TestResolveMode:
    """A1／A2 採集節點用的 registry 查詢；模式不得在 agent 內硬寫。"""

    def test_primary_candidate_needs_no_fallback_reason(self):
        assert policy.resolve_mode("rainfall", source_system="CWA_API") == ("primary", None)
        assert policy.resolve_mode("wind", source_system="CWA_API") == ("primary", None)

    def test_board_web_is_fallback_with_structured_reason(self):
        mode, reason = policy.resolve_mode("disasters", source_system="TTFD_BOARD_WEB")
        assert mode == "fallback"
        assert "item=disasters" in reason
        assert "primary=" in reason
        # SourceDescriptor 強制 fallback 必須有理由，這裡先驗它真的建得起來
        now = datetime(2026, 8, 27, 9, 0, tzinfo=TZ8)
        SourceDescriptor(
            source_system="TTFD_BOARD_WEB",
            source_mode=mode,
            source_locator="https://emic.ttfd.gov.tw/dspost/public/",
            source_field="content",
            source_record_id="重要即時訊息#1",
            observation_time=now,
            fetched_at=now,
            fallback_reason=reason,
        )

    def test_unregistered_item_or_candidate_raises_key_error(self):
        with pytest.raises(KeyError, match="未登記"):
            policy.resolve_mode("unknown_item", source_system="CWA_API")
        with pytest.raises(KeyError, match="沒有登記此候選來源"):
            policy.resolve_mode("rainfall", source_system="EMIC_A3")
        with pytest.raises(KeyError, match="沒有登記此候選來源"):
            policy.resolve_mode("disasters", runtime_id="emic")
