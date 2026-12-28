import io
import json
import urllib.error

import pytest

from tools.gemini_key_probe import probe_one


@pytest.mark.parametrize("code,expected", [(401, "INVALID"), (403, "INVALID"),
                                         (404, "MODEL_UNAVAILABLE"), (429, "RATE_LIMITED"),
                                         (503, "OVERLOADED")])
def test_probe_distinguishes_auth_model_quota_and_service_errors(monkeypatch, code, expected):
    def fail(req, timeout):
        assert "test-secret" not in req.full_url
        assert req.get_header("X-goog-api-key") == "test-secret"
        raise urllib.error.HTTPError(req.full_url, code, "error", {}, io.BytesIO(
            json.dumps({"error": {"message": "test-secret test failure"}}).encode()))
    monkeypatch.setattr("urllib.request.urlopen", fail)
    status, note = probe_one("test-secret", "test-model", 1)
    assert status == expected
    assert "test-secret" not in note
    if code == 429:
        assert "每日額度用完" not in note and "RPM／TPM／RPD" in note
