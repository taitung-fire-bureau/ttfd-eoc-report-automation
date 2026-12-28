"""ISA primitives 單元測試（focus：4 大類 class_ 自動推導）

對應：docs/technical/anomaly_taxonomy.md、TODO-A4
"""

import pytest

from backend.isa.primitives import (
    ERROR_CLASS_MAP,
    call_ollama_chat,
    create_error,
    should_trigger_hard_gate,
)


@pytest.mark.parametrize(
    "code, expected_class",
    [
        ("E001", "A"),
        ("E002", "A"),
        ("E003", "B"),
        ("E004", "C"),
        ("E005", "B"),
        ("E006", "D"),
    ],
)
def test_create_error_auto_class_from_map(code, expected_class):
    """create_error 不傳 class_ 時應依 ERROR_CLASS_MAP 自動帶入"""
    err = create_error(code, "P2", f"{code} test")
    assert err["class_"] == expected_class
    assert err["code"] == code
    assert err["severity"] == "P2"
    assert err["resolved"] is False
    assert err["triggered_at"]  # ISO8601 非空


def test_create_error_explicit_class_overrides_map():
    """顯式傳入 class_ 應蓋過 ERROR_CLASS_MAP 預設值（保留人工指定空間）"""
    err = create_error("E001", "P1", "explicit override", class_="C")
    assert err["class_"] == "C"


def test_create_error_unknown_code_defaults_to_c():
    """未在 map 內的 code 應 fallback 為 C（流程兜底，避免漏分類）"""
    err = create_error("E999", "P2", "unknown code")
    assert err["class_"] == "C"


def test_error_class_map_is_authoritative_source():
    """ERROR_CLASS_MAP 應涵蓋 E001-E006 全部現役代碼"""
    assert set(ERROR_CLASS_MAP.keys()) >= {"E001", "E002", "E003", "E004", "E005", "E006"}


def test_should_trigger_hard_gate_still_works_with_class_field():
    """class_ 欄位加入後，should_trigger_hard_gate 邏輯不應退化"""
    errs = [
        create_error("E001", "P1", "源頭失聯"),
        create_error("E004", "P3", "推論逾時"),
    ]
    assert should_trigger_hard_gate(errs) is True

    only_p3 = [create_error("E004", "P3", "僅 P3")]
    assert should_trigger_hard_gate(only_p3) is False

    resolved_p1 = [{**create_error("E001", "P1", "已修復"), "resolved": True}]
    assert should_trigger_hard_gate(resolved_p1) is False


def test_call_ollama_chat_includes_keep_alive_when_provided(monkeypatch):
    """keep_alive 有指定時，Ollama payload 要帶入同值。"""
    captured = {}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"message": {"content": "ok"}}

    def fake_post(url, json, timeout):
        captured["url"] = url
        captured["json"] = json
        captured["timeout"] = timeout
        return _Resp()

    monkeypatch.setattr("requests.post", fake_post)

    assert call_ollama_chat("system", "user", keep_alive="2h") == "ok"
    assert captured["json"]["keep_alive"] == "2h"


def test_call_ollama_chat_omits_keep_alive_by_default(monkeypatch):
    """keep_alive 不指定時，不改變既有呼叫端 payload。"""
    captured = {}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"message": {"content": "ok"}}

    def fake_post(url, json, timeout):
        captured["json"] = json
        return _Resp()

    monkeypatch.setattr("requests.post", fake_post)

    assert call_ollama_chat("system", "user") == "ok"
    assert "keep_alive" not in captured["json"]
    assert "think" not in captured["json"]
    assert "options" not in captured["json"]


def test_ollama_review_options_and_truncation(monkeypatch):
    captured = {}
    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {"done_reason": "length", "message": {"content": '{"chapters":[]}'}}
    def post(url, json, timeout):
        captured.update(json)
        return Response()
    monkeypatch.setattr('requests.post', post)
    result = call_ollama_chat('system', 'user', thinking=False, context_window=32768,
                             temperature=0.2, max_tokens=4096, seed=101,
                             response_format='json', reject_truncated=True)
    assert result is None
    assert captured['think'] is False and captured['format'] == 'json'
    assert captured['options'] == {'num_ctx':32768,'temperature':0.2,'num_predict':4096,'seed':101}
    # Existing callers retain their previous behavior unless they opt in.
    assert call_ollama_chat('system', 'user') == '{"chapters":[]}'


def test_gemini_retry_after_wait_is_capped(monkeypatch):
    """429 的 Retry-After 極大時（配額日重置常回數千秒），單次等待需被夾在 60s 內。

    2026-07-10 實案：免費層配額耗盡，Google 回超大 Retry-After，
    未夾上限導致 e2e 與正式產報掛死 50 分鐘以上。
    """
    import email.message
    import io
    import urllib.error

    from backend.isa.primitives import _gemini_try_one_key

    headers = email.message.Message()
    headers["Retry-After"] = "40000"

    def fake_urlopen(req, timeout):
        raise urllib.error.HTTPError(
            req.full_url, 429, "quota exhausted", headers, io.BytesIO(b"quota detail")
        )

    sleeps = []
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))

    text, quota_exhausted = _gemini_try_one_key(
        "test-key", "sys", "user", "gemini-2.5-flash", 5.0, 3,
        "https://example.invalid/v1beta",
    )

    assert text is None
    assert quota_exhausted is True
    assert sleeps, "429 重試路徑應有退避睡眠"
    assert all(s <= 60.0 for s in sleeps), f"等待超過上限：{sleeps}"
