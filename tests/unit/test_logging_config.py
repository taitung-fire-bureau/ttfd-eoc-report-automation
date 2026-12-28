"""Unit tests for backend.utils.logging_config（R2 結構化 logging）。"""
from __future__ import annotations

import json
import logging
import sys

import pytest

from backend.utils.logging_config import JsonFormatter, configure_logging


@pytest.fixture
def _restore_root_logging():
    """保存 + 還原 root logger，避免 configure_logging 的全域變更影響其他測試。"""
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    yield
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)


def _make_record(name="test.logger", level=logging.INFO, msg="hello %s", args=("world",), exc=None):
    return logging.LogRecord(name, level, __file__, 10, msg, args, exc)


def test_json_formatter_emits_valid_json():
    data = json.loads(JsonFormatter().format(_make_record()))
    assert data["level"] == "INFO"
    assert data["logger"] == "test.logger"
    assert data["message"] == "hello world"
    assert "timestamp" in data


def test_json_formatter_includes_extra_fields():
    rec = _make_record()
    rec.run_id = "RUN-1"
    data = json.loads(JsonFormatter().format(rec))
    assert data["run_id"] == "RUN-1"


def test_json_formatter_includes_exception():
    try:
        raise ValueError("boom")
    except ValueError:
        rec = _make_record(level=logging.ERROR, msg="err", args=(), exc=sys.exc_info())
    data = json.loads(JsonFormatter().format(rec))
    assert "exc_info" in data
    assert "ValueError" in data["exc_info"]


def test_configure_logging_json_mode(monkeypatch, _restore_root_logging):
    monkeypatch.setenv("EOC_LOG_FORMAT", "json")
    root = configure_logging()
    assert len(root.handlers) == 1
    assert isinstance(root.handlers[0].formatter, JsonFormatter)


def test_configure_logging_plain_default(monkeypatch, _restore_root_logging):
    monkeypatch.delenv("EOC_LOG_FORMAT", raising=False)
    root = configure_logging()
    assert len(root.handlers) == 1
    assert not isinstance(root.handlers[0].formatter, JsonFormatter)


def test_configure_logging_idempotent(_restore_root_logging):
    configure_logging()
    configure_logging()
    assert len(logging.getLogger().handlers) == 1  # 不重複堆疊 handler
