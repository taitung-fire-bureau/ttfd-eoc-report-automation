"""
mock-site/board_data_generator.py 單元測試。

守住「各局處災情產生器」：筆數隨 severity、四欄齊全、佔位符全填、事件名帶入。
mock-site 非 Python 套件，故以 sys.path 插入後 import。
"""
import re
import sys
from pathlib import Path

import pytest

MOCK_SITE = Path(__file__).resolve().parents[2] / "mock-site"
if str(MOCK_SITE) not in sys.path:
    sys.path.insert(0, str(MOCK_SITE))

import board_data_generator as gen  # noqa: E402


# severity → 期望筆數（high=3+8+8、medium=8+8、low=8）
EXPECTED_COUNTS = {"high": 19, "medium": 16, "low": 8}
PLACEHOLDER_RE = re.compile(r"\{(event|n|m|area|status|km|road|desc)\}")


@pytest.mark.parametrize("severity,count", EXPECTED_COUNTS.items())
def test_count_by_severity(severity, count):
    payload = gen.generate_disaster_payload(severity=severity, event_name="測試演練")
    assert len(payload["disasters"]) == count


def test_payload_structure():
    payload = gen.generate_disaster_payload(severity="high", event_name="測試演練")
    assert set(payload) >= {"disasters", "generated_at", "event_name", "severity"}
    assert payload["event_name"] == "測試演練"
    assert payload["severity"] == "high"


def test_each_disaster_has_four_nonempty_fields():
    payload = gen.generate_disaster_payload(severity="high", event_name="測試演練")
    for d in payload["disasters"]:
        for field in ("category", "content", "department", "timestamp"):
            assert d.get(field), f"{field} 不應為空：{d}"


def test_no_unfilled_placeholders():
    payload = gen.generate_disaster_payload(severity="high", event_name="測試演練")
    for d in payload["disasters"]:
        leftover = PLACEHOLDER_RE.search(d["content"])
        assert leftover is None, f"content 殘留佔位符 {leftover.group()}：{d['content']}"


def test_event_name_in_content():
    payload = gen.generate_disaster_payload(severity="low", event_name="鳳凰颱風")
    for d in payload["disasters"]:
        assert "【鳳凰颱風】" in d["content"]


def test_timestamp_format():
    payload = gen.generate_disaster_payload(severity="low", event_name="測試演練")
    for d in payload["disasters"]:
        # 應可用 BOARD_TIMESTAMP_FMT 解析，否則 strptime 會丟例外
        from datetime import datetime
        datetime.strptime(d["timestamp"], gen.BOARD_TIMESTAMP_FMT)


def test_blank_event_name_falls_back_to_default():
    payload = gen.generate_disaster_payload(severity="low", event_name="   ")
    assert payload["event_name"] == gen.DEFAULT_EVENT_NAME


def test_unknown_severity_defaults_to_high():
    payload = gen.generate_disaster_payload(severity="bogus", event_name="測試演練")
    assert len(payload["disasters"]) == EXPECTED_COUNTS["high"]
