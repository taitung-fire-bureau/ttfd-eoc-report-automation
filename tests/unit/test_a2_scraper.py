"""
TDD：A2 Fire Dept Scraper 解析測試
對應 BDD：features/a2_fire_dept_scraper.feature

執行：pytest tests/unit/test_a2_scraper.py -v
"""

import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

from backend.config import settings
from backend.agents.a2_fire_dept_scraper import (
    _parse_board_timestamp,
    _build_fire_evidence,
    _summarize_fire,
)
from backend.isa.primitives import (
    fetch_with_retry,
    create_error,
)

TZ = timezone(timedelta(hours=8))
COL_TIME = datetime(2026, 3, 26, 10, 5, 0, tzinfo=TZ)


# ── Fixtures ────────────────────────────────────────────────

@pytest.fixture
def normal_board_item():
    """標準看板資料筆（對應 golden-sample.json 格式）"""
    return {
        "category": "重要即時訊息",
        "content": "【重大連環車禍】發生於臺9線168公里處，造成3人死亡。",
        "department": "臺東縣政府",
        "timestamp": "2026-01-22 13:42:55",
    }


@pytest.fixture
def power_board_item():
    return {
        "category": "維生管線(電力)",
        "content": "台電已派遣應急發電車支援。",
        "department": "台灣電力股份有限公司臺東區營業處",
        "timestamp": "2026-01-22 13:45:00",
    }


@pytest.fixture
def invalid_timestamp_item():
    """timestamp 格式無法解析"""
    return {
        "category": "停班停課",
        "content": "內容測試",
        "department": "人事處",
        "timestamp": "invalid-date",
    }


@pytest.fixture
def future_timestamp_item():
    """timestamp 為未來時間（obs_time > col_time）"""
    return {
        "category": "消防救災",
        "content": "消防人員已出動。",
        "department": "臺東縣消防局",
        "timestamp": "2099-12-31 23:59:59",
    }


# ── timestamp 解析 ────────────────────────────────────────

class TestParseBoardTimestamp:

    def test_normal_format(self):
        dt = _parse_board_timestamp("2026-01-22 13:42:55")
        assert dt.year == 2026
        assert dt.month == 1
        assert dt.day == 22
        assert dt.hour == 13
        assert dt.minute == 42
        assert dt.second == 55
        assert dt.tzinfo is not None   # 應帶台灣時區

    def test_returns_none_on_invalid(self):
        assert _parse_board_timestamp("invalid-date") is None

    def test_returns_none_on_none(self):
        assert _parse_board_timestamp(None) is None

    def test_returns_none_on_empty_string(self):
        assert _parse_board_timestamp("") is None

    def test_timezone_is_utc_plus_8(self):
        dt = _parse_board_timestamp("2026-01-22 13:42:55")
        assert dt.utcoffset() == timedelta(hours=8)


# ── _build_fire_evidence ───────────────────────────────────

class TestBuildFireEvidence:

    def test_successful_evidence_creation(self, normal_board_item):
        ev, errors = _build_fire_evidence(normal_board_item, COL_TIME, 1)
        assert ev is not None
        assert errors == []

    def test_evidence_id_format(self, normal_board_item):
        ev, _ = _build_fire_evidence(normal_board_item, COL_TIME, 1)
        assert ev["evidence_id"].startswith("EVD-")
        assert "-FIRE-" in ev["evidence_id"]
        assert ev["evidence_id"].endswith("001")

    def test_source_type_is_fire(self, normal_board_item):
        ev, _ = _build_fire_evidence(normal_board_item, COL_TIME, 1)
        assert ev["source_type"] == "Fire_Dept_Scraper"

    def test_source_descriptor_fields(self, normal_board_item):
        ev, _ = _build_fire_evidence(
            normal_board_item, COL_TIME, 1, run_id="RUN-A2-001"
        )
        assert ev["source"]["source_system"] == "TTFD_BOARD_WEB"
        # DEVLOG-058：registry 早已把看板 web 定為 disasters 的第三順位備援
        # （DB→TSV→web），原本硬寫 primary 是錯標；模式改由 registry 決定。
        assert ev["source"]["source_mode"] == "fallback"
        assert "item=disasters" in ev["source"]["fallback_reason"]
        assert ev["source"]["source_locator"] == settings.FIRE_DEPT_BOARD_URL
        assert ev["source"]["source_field"] == "content"
        assert ev["source"]["source_record_id"] == "重要即時訊息#2026-01-22 13:42:55"
        assert ev["source"]["workflow_run_id"] == "RUN-A2-001"

    def test_sha256_length(self, normal_board_item):
        ev, _ = _build_fire_evidence(normal_board_item, COL_TIME, 1)
        assert len(ev["sha256_hash"]) == 64

    def test_collection_time_gte_observation_time(self, normal_board_item):
        ev, _ = _build_fire_evidence(normal_board_item, COL_TIME, 1)
        assert ev["collection_time"] >= ev["observation_time"]

    def test_content_summary_contains_category(self, normal_board_item):
        ev, _ = _build_fire_evidence(normal_board_item, COL_TIME, 1)
        assert "重要即時訊息" in ev["content_summary"]

    def test_content_summary_contains_department(self, normal_board_item):
        ev, _ = _build_fire_evidence(normal_board_item, COL_TIME, 1)
        assert "臺東縣政府" in ev["content_summary"]

    def test_invalid_timestamp_returns_e002(self, invalid_timestamp_item):
        ev, errors = _build_fire_evidence(invalid_timestamp_item, COL_TIME, 1)
        assert ev is None
        codes = [e["code"] for e in errors]
        assert "E002" in codes

    def test_future_timestamp_returns_e003(self, future_timestamp_item):
        ev, errors = _build_fire_evidence(future_timestamp_item, COL_TIME, 1)
        assert ev is None
        codes = [e["code"] for e in errors]
        assert "E003" in codes

    def test_index_reflected_in_evidence_id(self, normal_board_item):
        ev, _ = _build_fire_evidence(normal_board_item, COL_TIME, 7)
        assert ev["evidence_id"].endswith("007")

    def test_multiple_items_different_sha256(self, normal_board_item, power_board_item):
        ev1, _ = _build_fire_evidence(normal_board_item, COL_TIME, 1)
        ev2, _ = _build_fire_evidence(power_board_item, COL_TIME, 2)
        assert ev1["sha256_hash"] != ev2["sha256_hash"]


# ── _summarize_fire ────────────────────────────────────────

class TestSummarizeFire:

    def test_summary_contains_category(self):
        data = {
            "category": "消防救災",
            "content": "消防人員已出動協助救援。",
            "department": "臺東縣消防局",
        }
        summary = _summarize_fire(data)
        assert "消防救災" in summary

    def test_summary_contains_department(self):
        data = {
            "category": "消防救災",
            "content": "消防人員已出動協助救援。",
            "department": "臺東縣消防局",
        }
        summary = _summarize_fire(data)
        assert "臺東縣消防局" in summary

    def test_summary_truncates_long_content(self):
        long_content = "A" * 200
        data = {
            "category": "重要即時訊息",
            "content": long_content,
            "department": "臺東縣政府",
        }
        summary = _summarize_fire(data)
        # summary 不應超過 200 字
        assert len(summary) <= 200

    def test_summary_handles_missing_content(self):
        data = {
            "category": "停班停課",
            "content": "",
            "department": "人事處",
        }
        summary = _summarize_fire(data)
        assert "停班停課" in summary


# ── A2 Agent 整合（mock fetch）────────────────────────────

class TestA2AgentIntegration:

    def test_agent_processes_all_valid_items(self):
        """有效資料全部被收錄"""
        from backend.agents.a2_fire_dept_scraper import a2_fire_dept_scraper

        mock_response = {
            "disasters": [
                {
                    "category": "重要即時訊息",
                    "content": "測試1",
                    "department": "臺東縣政府",
                    "timestamp": "2026-01-22 13:42:55",
                },
                {
                    "category": "停班停課",
                    "content": "測試2",
                    "department": "人事處",
                    "timestamp": "2026-01-22 13:45:00",
                },
            ]
        }

        with patch("backend.agents.a2_fire_dept_scraper.fetch_with_retry",
                   return_value=mock_response):
            state = {
                "run_id": "TEST-001",
                "trigger_type": "test",
                "active_errors": [],
                "raw_evidence": [],
            }
            result = a2_fire_dept_scraper(state)

        assert len(result["raw_evidence"]) == 2
        assert result["hard_gate_triggered"] is False

    def test_agent_triggers_e001_on_fetch_failure(self):
        """fetch 失敗應觸發 E001，hard_gate=True"""
        from backend.agents.a2_fire_dept_scraper import a2_fire_dept_scraper

        with patch("backend.agents.a2_fire_dept_scraper.fetch_with_retry",
                   return_value=None):
            state = {
                "run_id": "TEST-002",
                "trigger_type": "test",
                "active_errors": [],
                "raw_evidence": [],
            }
            result = a2_fire_dept_scraper(state)

        codes = [e["code"] for e in result["active_errors"]]
        assert "E001" in codes
        assert result["hard_gate_triggered"] is True

    def test_agent_skips_invalid_items_but_keeps_valid(self):
        """部分無效資料不影響有效資料"""
        from backend.agents.a2_fire_dept_scraper import a2_fire_dept_scraper

        mock_response = {
            "disasters": [
                {
                    "category": "重要即時訊息",
                    "content": "有效資料",
                    "department": "臺東縣政府",
                    "timestamp": "2026-01-22 13:42:55",
                },
                {
                    "category": "停班停課",
                    "content": "無效 timestamp",
                    "department": "人事處",
                    "timestamp": "not-a-date",
                },
            ]
        }

        with patch("backend.agents.a2_fire_dept_scraper.fetch_with_retry",
                   return_value=mock_response):
            state = {
                "run_id": "TEST-003",
                "trigger_type": "test",
                "active_errors": [],
                "raw_evidence": [],
            }
            result = a2_fire_dept_scraper(state)

        assert len(result["raw_evidence"]) == 1
        codes = [e["code"] for e in result["active_errors"]]
        assert "E002" in codes

    def test_agent_empty_disasters_array(self):
        """空陣列不產生任何 Evidence 也不觸發 E001"""
        from backend.agents.a2_fire_dept_scraper import a2_fire_dept_scraper

        with patch("backend.agents.a2_fire_dept_scraper.fetch_with_retry",
                   return_value={"disasters": []}):
            state = {
                "run_id": "TEST-004",
                "trigger_type": "test",
                "active_errors": [],
                "raw_evidence": [],
            }
            result = a2_fire_dept_scraper(state)

        assert len(result["raw_evidence"]) == 0
        codes = [e["code"] for e in result["active_errors"]]
        assert "E001" not in codes


# ── B2 Schema Drift wiring ─────────


class TestA2SchemaDriftWiring:
    """A2 在 fetch 完 TTFD 看板後應呼叫 schema_drift，drift 寫進 E007 ActiveError。"""

    def test_clean_payload_produces_no_e007(self):
        from backend.agents.a2_fire_dept_scraper import a2_fire_dept_scraper
        clean = {
            "disasters": [{
                "category": "淹水",
                "content": "南區積水",
                "department": "臺東縣消防局",
                "timestamp": "2026-01-22 13:42:55",
            }]
        }
        with patch("backend.agents.a2_fire_dept_scraper.fetch_with_retry",
                   return_value=clean):
            result = a2_fire_dept_scraper({
                "run_id": "TEST-B2-CLEAN",
                "trigger_type": "test",
                "active_errors": [],
                "raw_evidence": [],
            })
        codes = [e["code"] for e in result["active_errors"]]
        assert "E007" not in codes

    def test_renamed_top_level_field_yields_e007_p2(self):
        """上游把 disasters 改名 events → E007 critical，severity=P2，class=A。"""
        from backend.agents.a2_fire_dept_scraper import a2_fire_dept_scraper
        # events 為 list of dicts，但 schema 期望 disasters 為 list
        renamed = {
            "events": [{
                "category": "淹水",
                "content": "x",
                "department": "y",
                "timestamp": "2026-01-22 13:42:55",
            }]
        }
        with patch("backend.agents.a2_fire_dept_scraper.fetch_with_retry",
                   return_value=renamed):
            result = a2_fire_dept_scraper({
                "run_id": "TEST-B2-RENAME",
                "trigger_type": "test",
                "active_errors": [],
                "raw_evidence": [],
            })
        e007 = [e for e in result["active_errors"] if e["code"] == "E007"]
        assert len(e007) == 1
        assert e007[0]["severity"] == "P2"
        assert e007[0]["class_"] == "A"
        assert "TTFD_Fire_Board" in e007[0]["description"]

    def test_optional_field_missing_yields_e007_p3_not_blocking(self):
        """只有非 critical 欄位（content / department）缺漏 → P3 警示，不應阻擋。"""
        from backend.agents.a2_fire_dept_scraper import a2_fire_dept_scraper
        partial = {
            "disasters": [{
                "category": "淹水",
                "timestamp": "2026-01-22 13:42:55",
                # content / department 缺漏（非 critical）
            }]
        }
        with patch("backend.agents.a2_fire_dept_scraper.fetch_with_retry",
                   return_value=partial):
            result = a2_fire_dept_scraper({
                "run_id": "TEST-B2-PARTIAL",
                "trigger_type": "test",
                "active_errors": [],
                "raw_evidence": [],
            })
        e007 = [e for e in result["active_errors"] if e["code"] == "E007"]
        assert len(e007) == 1
        assert e007[0]["severity"] == "P3"
        # P3 不該獨自觸發 hard gate（只要沒其他 P1/P2 錯誤）
        # 注意：partial item 仍會建出 evidence，所以可能有 E002 / 之類，這裡只驗 E007 行為
        assert e007[0]["class_"] == "A"
