"""
Format Validation Gate 單元測試
驗證 A4 → A5 之間的格式驗證邏輯
"""

from datetime import timedelta

import pytest

from backend.agents.format_validation_gate import (
    REQUIRED_FIELDS,
    TIME_RANGE_HOURS,
    VALID_SOURCE_TYPES,
    format_validation_gate,
)
from backend.isa.primitives import now_taipei


def _now_iso() -> str:
    return now_taipei().strftime("%Y-%m-%dT%H:%M:%S")


def _make_chunk(
    evidence_id="EVD-20260409-CWA-001",
    source_type="CWA_API",
    observation_time=None,
    content_summary="台東市 10 分鐘累積雨量 5.0mm",
    **overrides,
) -> dict:
    """建立合法的 evidence_chunk"""
    chunk = {
        "evidence_id": evidence_id,
        "source_type": source_type,
        "observation_time": observation_time or _now_iso(),
        "content_summary": content_summary,
    }
    chunk.update(overrides)
    return chunk


class TestFormatValidationGatePass:
    """格式驗證通過的情境"""

    def test_single_valid_chunk(self):
        state = {"evidence_chunks": [_make_chunk()], "run_id": "test-001"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is True
        assert result["format_gate_failures"] == []

    def test_multiple_valid_chunks(self):
        chunks = [
            _make_chunk(evidence_id="EVD-20260409-CWA-001"),
            _make_chunk(evidence_id="EVD-20260409-FIRE-001", source_type="Fire_Dept_Scraper"),
            _make_chunk(evidence_id="EVD-20260409-DIFF-001", source_type="Diff_Log"),
        ]
        state = {"evidence_chunks": chunks, "run_id": "test-002"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is True
        assert len(result["format_gate_failures"]) == 0

    def test_all_valid_source_types(self):
        for st in VALID_SOURCE_TYPES:
            chunk = _make_chunk(source_type=st)
            state = {"evidence_chunks": [chunk], "run_id": f"test-{st}"}
            result = format_validation_gate(state)
            assert result["format_gate_passed"] is True, f"source_type={st} should pass"


class TestFormatValidationGateFail:
    """格式驗證不通過的情境"""

    def test_empty_evidence_chunks(self):
        state = {"evidence_chunks": [], "run_id": "test-empty"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False
        assert len(result["format_gate_failures"]) == 1
        assert "無任何 Evidence Chunks" in result["format_gate_failures"][0]

    def test_none_evidence_chunks(self):
        state = {"evidence_chunks": None, "run_id": "test-none"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False

    def test_missing_evidence_id(self):
        chunk = _make_chunk()
        del chunk["evidence_id"]
        state = {"evidence_chunks": [chunk], "run_id": "test-miss-id"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False
        assert any("evidence_id" in f for f in result["format_gate_failures"])

    def test_missing_source_type(self):
        chunk = _make_chunk()
        del chunk["source_type"]
        state = {"evidence_chunks": [chunk], "run_id": "test-miss-src"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False
        assert any("source_type" in f for f in result["format_gate_failures"])

    def test_missing_observation_time(self):
        chunk = _make_chunk()
        del chunk["observation_time"]
        state = {"evidence_chunks": [chunk], "run_id": "test-miss-time"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False

    def test_missing_content_summary(self):
        chunk = _make_chunk()
        del chunk["content_summary"]
        state = {"evidence_chunks": [chunk], "run_id": "test-miss-summary"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False

    def test_invalid_source_type(self):
        chunk = _make_chunk(source_type="INVALID_SOURCE")
        state = {"evidence_chunks": [chunk], "run_id": "test-bad-src"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False
        assert any("INVALID_SOURCE" in f for f in result["format_gate_failures"])

    def test_observation_time_too_old(self):
        old_time = (now_taipei() - timedelta(hours=TIME_RANGE_HOURS + 1)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
        chunk = _make_chunk(observation_time=old_time)
        state = {"evidence_chunks": [chunk], "run_id": "test-old-time"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False
        assert any("超出合理範圍" in f for f in result["format_gate_failures"])

    def test_observation_time_in_future(self):
        future_time = (now_taipei() + timedelta(hours=TIME_RANGE_HOURS + 1)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
        chunk = _make_chunk(observation_time=future_time)
        state = {"evidence_chunks": [chunk], "run_id": "test-future-time"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False

    def test_unparseable_observation_time(self):
        chunk = _make_chunk(observation_time="not-a-date")
        state = {"evidence_chunks": [chunk], "run_id": "test-bad-time"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False
        assert any("無法解析" in f for f in result["format_gate_failures"])

    def test_multiple_failures_reported(self):
        """一筆 chunk 有多個問題，應全部回報"""
        chunk = {"observation_time": "not-a-date"}  # 缺 evidence_id, source_type, content_summary + 時間錯誤
        state = {"evidence_chunks": [chunk], "run_id": "test-multi-fail"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False
        assert len(result["format_gate_failures"]) >= 2


class TestFormatValidationGateEdgeCases:
    """邊界情境"""

    def test_time_exactly_at_boundary(self):
        """剛好在 24 小時邊界上應通過"""
        boundary_time = (now_taipei() - timedelta(hours=TIME_RANGE_HOURS - 0.1)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
        chunk = _make_chunk(observation_time=boundary_time)
        state = {"evidence_chunks": [chunk], "run_id": "test-boundary"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is True

    def test_iso8601_with_timezone(self):
        """帶時區的 ISO 8601 格式應能解析"""
        tz_time = now_taipei().strftime("%Y-%m-%dT%H:%M:%S") + "+08:00"
        chunk = _make_chunk(observation_time=tz_time)
        state = {"evidence_chunks": [chunk], "run_id": "test-tz"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is True

    def test_mixed_valid_and_invalid_chunks(self):
        """混合合法與不合法的 chunks，只要有一筆不合格就不通過"""
        chunks = [
            _make_chunk(evidence_id="EVD-20260409-CWA-001"),
            {"evidence_id": "EVD-20260409-CWA-002"},  # 缺多個欄位
        ]
        state = {"evidence_chunks": chunks, "run_id": "test-mixed"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False

    def test_empty_string_fields_treated_as_missing(self):
        """空字串應視為缺少欄位"""
        chunk = _make_chunk(evidence_id="", source_type="")
        state = {"evidence_chunks": [chunk], "run_id": "test-empty-str"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False


class TestFormatValidationGateRulesLibrary:
    """規則庫（禁用詞）接線測試"""

    def test_forbidden_term_in_summary_blocks(self):
        chunk = _make_chunk(content_summary="據說台東市出現嚴重災情")
        state = {"evidence_chunks": [chunk], "run_id": "test-forbidden"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False
        assert any("據說" in f and "禁用詞" in f for f in result["format_gate_failures"])

    def test_clean_summary_passes(self):
        chunk = _make_chunk(content_summary="台東市 10 分鐘雨量 5mm，無災情")
        state = {"evidence_chunks": [chunk], "run_id": "test-clean"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is True

    def test_meeting_minutes_context_exempts_quantifier(self):
        """F1: 會議紀錄語境豁免量詞類，但仍擋推測詞。"""
        chunk = _make_chunk(
            content_summary="本鄉滯留遊客大約 9 位，協調聯繫一些問題",
            context_type="meeting_minutes",
        )
        state = {"evidence_chunks": [chunk], "run_id": "test-meeting"}
        result = format_validation_gate(state)
        # 量詞「大約」「一些」豁免 → 全綠
        assert result["format_gate_passed"] is True, result["format_gate_failures"]

    def test_meeting_minutes_context_still_blocks_speculation(self):
        """F1: 會議紀錄不豁免推測性用詞，正式紀錄仍禁用『據說』。"""
        chunk = _make_chunk(
            content_summary="據說現場狀況嚴重",
            context_type="meeting_minutes",
        )
        state = {"evidence_chunks": [chunk], "run_id": "test-meeting-speculation"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False
        assert any("據說" in f for f in result["format_gate_failures"])

    def test_default_context_blocks_quantifier(self):
        """F1 預設值：未指定 context_type 時仍嚴格擋量詞。"""
        chunk = _make_chunk(content_summary="本鄉滯留遊客大約 9 位")
        state = {"evidence_chunks": [chunk], "run_id": "test-strict"}
        result = format_validation_gate(state)
        assert result["format_gate_passed"] is False
        assert any("大約" in f for f in result["format_gate_failures"])
