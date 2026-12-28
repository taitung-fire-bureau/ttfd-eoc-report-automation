import io
import json
import os
import sqlite3
import subprocess
import sys
import urllib.error
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from backend.isa import primitives
from backend.services import db, gemini_key_pool


@pytest.fixture(autouse=True)
def fake_keys(monkeypatch):
    for index, name in enumerate(("GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3"), 1):
        monkeypatch.setenv(name, f"fake-key-{index}")


def test_calls_rotate_even_after_success(monkeypatch):
    seen = []
    def request(key, *args):
        seen.append(key)
        return "OK", False
    monkeypatch.setattr(primitives, "_gemini_try_one_key", request)
    for _ in range(7):
        assert primitives.call_gemini_chat("system", "user") == "OK"
    assert seen == ["fake-key-1", "fake-key-2", "fake-key-3"] * 2 + ["fake-key-1"]


def test_fresh_worker_processes_continue_rotation():
    code = (
        "from backend.isa.primitives import _resolve_gemini_keys; "
        "print(_resolve_gemini_keys(None)[0])"
    )
    # Actual fresh workers, like /api/run-pipeline. No provider calls.
    outputs = [subprocess.check_output(
        [sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[2],
        env=os.environ.copy(), text=True, timeout=20,
    ).strip() for _ in range(4)]
    assert outputs == ["fake-key-1", "fake-key-2", "fake-key-3", "fake-key-1"]


def test_concurrent_workers_do_not_lose_positions():
    with ThreadPoolExecutor(max_workers=6) as executor:
        starts = list(executor.map(lambda _: primitives._resolve_gemini_keys(None)[0], range(18)))
    assert Counter(starts) == {"fake-key-1": 6, "fake-key-2": 6, "fake-key-3": 6}


def test_missing_and_duplicate_keys_are_not_extra_slots(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "  fake-key-1  ")
    monkeypatch.setenv("GEMINI_API_KEY_2", "fake-key-1")
    monkeypatch.setenv("GEMINI_API_KEY_3", "   ")
    assert primitives._resolve_gemini_keys(None) == ["fake-key-1"]
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.delenv("GEMINI_API_KEY_2")
    assert primitives.call_gemini_chat("s", "u") is None


def test_explicit_key_does_not_consume_a_rotation_position():
    assert primitives._resolve_gemini_keys("pinned") == ["pinned"]
    assert primitives._resolve_gemini_keys(None)[0] == "fake-key-1"


def test_saved_rotation_contains_no_credentials():
    primitives._resolve_gemini_keys(None)
    path = db.get_db_path().with_name("gemini-key-rotation.sqlite")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
        stored = conn.execute("SELECT pool_id, next_index FROM key_rotation").fetchall()
    assert len(stored) == 1 and len(stored[0][0]) == 64 and stored[0][1] == 1
    assert "fake-key" not in str(stored)


def test_counter_failure_keeps_all_candidates(monkeypatch, caplog):
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("database locked")
    monkeypatch.setattr(db, "connect", unavailable)
    keys = ["a", "b", "c"]
    assert sorted(gemini_key_pool.rotate_keys(keys)) == keys
    assert "輪替位置暫時無法保存" in caplog.text


class Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps({"candidates": [{"content": {"parts": [{"text": "OK"}]}}]}).encode()


def http_error(code, message="test failure"):
    return urllib.error.HTTPError("https://example.invalid", code, "error", {},
                                  io.BytesIO(json.dumps({"error": {"message": message}}).encode()))


@pytest.mark.parametrize("code", [401, 403, 404, 429])
def test_failed_candidate_moves_on_once(monkeypatch, code):
    seen = []
    def request(req, timeout):
        key = req.get_header("X-goog-api-key")
        assert "fake-key" not in req.full_url
        seen.append(key)
        if key == "fake-key-1":
            raise http_error(code)
        return Response()
    monkeypatch.setattr("urllib.request.urlopen", request)
    assert primitives.call_gemini_chat("s", "u", max_retries=1) == "OK"
    assert seen == ["fake-key-1", "fake-key-2"]


@pytest.mark.parametrize("code,message,next_key", [
    (400, "API key not valid", True),
    (400, "malformed request", False),
    (503, "high demand", False),
])
def test_only_credential_or_quota_errors_switch_keys(monkeypatch, code, message, next_key):
    def request(*args, **kwargs):
        raise http_error(code, message)
    monkeypatch.setattr("urllib.request.urlopen", request)
    assert primitives._gemini_try_one_key("fake", "s", "u", "model", 1, 1,
                                         "https://example.invalid") == (None, next_key)


def test_all_keys_exhausted_are_tried_only_once(monkeypatch):
    seen = []
    def fail(key, *args):
        seen.append(key)
        return None, True
    monkeypatch.setattr(primitives, "_gemini_try_one_key", fail)
    assert primitives.call_gemini_chat("s", "u") is None
    assert seen == ["fake-key-1", "fake-key-2", "fake-key-3"]


def test_content_block_does_not_switch_keys(monkeypatch):
    seen = []
    def blocked(key, *args):
        seen.append(key)
        return None, False
    monkeypatch.setattr(primitives, "_gemini_try_one_key", blocked)
    assert primitives.call_gemini_chat("s", "u") is None
    assert seen == ["fake-key-1"]


def test_error_logs_redact_key(monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise http_error(403, "invalid fake-key-1")
    monkeypatch.setattr("urllib.request.urlopen", fail)
    primitives.call_gemini_chat("s", "u", api_key="fake-key-1", max_retries=1)
    assert "fake-key-1" not in caplog.text
    assert "[REDACTED]" in caplog.text
