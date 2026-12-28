"""Unit tests for backend.services.notifier（TODO-B6 §9.1）。

驗證 ticket 建單通知系統 — email SMTP + Slack webhook 之 opt-in 行為。
無實際網路呼叫；以 monkeypatch + 替身驗證 envelope。
"""
from __future__ import annotations

import json
import secrets

import pytest

from backend.services import notifier as nf


def _sample_ticket(severity="P2", **kwargs):
    base = {
        "id": "TKT-20260515-ABC123",
        "source": "hard_gate",
        "status": "open",
        "severity": severity,
        "class_": "A",
        "title": "Demo schema drift",
        "description": "records.Station 改名為 stations",
        "run_id": "RUN-1",
        "error_codes": ["E007"],
        "evidence_ids": [],
        "assignees": [],
        "fix_actions": [],
    }
    base.update(kwargs)
    return base


# ── format_ticket_summary ────────────────────────────────


def test_format_summary_subject_contains_severity_class_id_title():
    s = nf.format_ticket_summary(_sample_ticket(severity="P1"))
    assert "[P1/A]" in s["subject"]
    assert "TKT-20260515-ABC123" in s["subject"]
    assert "Demo schema drift" in s["subject"]


def test_format_summary_plain_contains_all_fields():
    s = nf.format_ticket_summary(_sample_ticket())
    p = s["plain"]
    assert "TKT-20260515-ABC123" in p
    assert "P2" in p
    assert "hard_gate" in p
    assert "RUN-1" in p
    assert "E007" in p
    assert "records.Station" in p


def test_format_summary_markdown_uses_code_blocks():
    s = nf.format_ticket_summary(_sample_ticket())
    assert "```" in s["markdown"]
    assert "*[P2/A]*" in s["markdown"]


def test_format_summary_handles_missing_fields():
    ticket = {"id": "TKT-1", "severity": "P3", "class_": "B"}
    s = nf.format_ticket_summary(ticket)
    assert "TKT-1" in s["subject"]


# ── min severity 門檻 ────────────────────────────────────


def test_min_severity_skips_p3_when_min_is_p2(monkeypatch):
    monkeypatch.setenv("NOTIFIER_MIN_SEVERITY", "P2")
    result = nf.send_ticket_notification(_sample_ticket(severity="P3"),
                                          email_enabled=True, slack_enabled=True)
    assert result["email"] is None
    assert result["slack"] is None


def test_min_severity_allows_p2_when_min_is_p2(monkeypatch):
    monkeypatch.setenv("NOTIFIER_MIN_SEVERITY", "P2")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "")  # 不實際送
    result = nf.send_ticket_notification(_sample_ticket(severity="P2"),
                                          email_enabled=False, slack_enabled=False)
    # 兩 channel 都 disabled → 都應 None（已過 min severity）
    assert result == {"email": None, "slack": None}


def test_unset_min_severity_accepts_all(monkeypatch):
    monkeypatch.delenv("NOTIFIER_MIN_SEVERITY", raising=False)
    result = nf.send_ticket_notification(_sample_ticket(severity="P4"),
                                          email_enabled=False, slack_enabled=False)
    assert result == {"email": None, "slack": None}


# ── Slack channel（替身注入）─────────────────────────────


def test_slack_no_url_skips(monkeypatch):
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    result = nf.send_ticket_notification(_sample_ticket(),
                                          email_enabled=False, slack_enabled=True)
    assert result["slack"] is False  # url 缺 → False


def test_slack_calls_opener_with_payload(monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://example.com/webhook")
    captured = {}

    class _FakeResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def fake_opener(req, timeout=None):
        captured["url"] = req.full_url
        captured["body"] = req.data
        captured["headers"] = dict(req.header_items())
        return _FakeResp()

    result = nf.send_ticket_notification(_sample_ticket(),
                                          email_enabled=False, slack_enabled=True,
                                          slack_opener=fake_opener)
    assert result["slack"] is True
    assert captured["url"] == "https://example.com/webhook"
    body = json.loads(captured["body"].decode("utf-8"))
    assert "text" in body
    assert "TKT-20260515-ABC123" in body["text"]


def test_slack_4xx_response_returns_false(monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://example.com/webhook")

    class _FakeResp:
        status = 403
        def __enter__(self): return self
        def __exit__(self, *a): pass

    result = nf.send_ticket_notification(_sample_ticket(),
                                          email_enabled=False, slack_enabled=True,
                                          slack_opener=lambda req, timeout=None: _FakeResp())
    assert result["slack"] is False


def test_slack_exception_swallowed(monkeypatch):
    """Slack 端拋例外不應 propagate。"""
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://example.com/webhook")

    def boom(req, timeout=None):
        raise RuntimeError("network down")

    result = nf.send_ticket_notification(_sample_ticket(),
                                          email_enabled=False, slack_enabled=True,
                                          slack_opener=boom)
    assert result["slack"] is False


# ── A.6: Slack mention by severity ───────────────────────


def _capture_slack_text(monkeypatch, severity):
    """送一張指定 severity 的 ticket，回傳實際送出的 Slack text。"""
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://example.com/webhook")
    captured = {}

    class _Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def opener(req, timeout=None):
        captured["text"] = json.loads(req.data.decode("utf-8"))["text"]
        return _Resp()

    nf.send_ticket_notification(_sample_ticket(severity=severity),
                                email_enabled=False, slack_enabled=True,
                                slack_opener=opener)
    return captured.get("text", "")


def test_no_mention_when_env_unset(monkeypatch):
    """未設 NOTIFIER_SLACK_MENTION → 不加 mention（零行為變更）。"""
    monkeypatch.delenv("NOTIFIER_SLACK_MENTION", raising=False)
    text = _capture_slack_text(monkeypatch, "P1")
    assert "<!channel>" not in text
    assert text.startswith("*[P1/A]*")


def test_mention_prepended_for_p1_default_threshold(monkeypatch):
    """設 mention、預設門檻 P1 → P1 ticket 前綴 mention。"""
    monkeypatch.setenv("NOTIFIER_SLACK_MENTION", "<!channel>")
    monkeypatch.delenv("NOTIFIER_SLACK_MENTION_MIN_SEVERITY", raising=False)
    text = _capture_slack_text(monkeypatch, "P1")
    assert text.startswith("<!channel> ")


def test_mention_skipped_for_low_severity(monkeypatch):
    """預設門檻 P1 → P3 ticket 不加 mention。"""
    monkeypatch.setenv("NOTIFIER_SLACK_MENTION", "<!channel>")
    monkeypatch.delenv("NOTIFIER_SLACK_MENTION_MIN_SEVERITY", raising=False)
    text = _capture_slack_text(monkeypatch, "P3")
    assert "<!channel>" not in text


def test_mention_custom_min_severity(monkeypatch):
    """NOTIFIER_SLACK_MENTION_MIN_SEVERITY=P2 → P2 加、P4 不加。"""
    monkeypatch.setenv("NOTIFIER_SLACK_MENTION", "<@U123>")
    monkeypatch.setenv("NOTIFIER_SLACK_MENTION_MIN_SEVERITY", "P2")
    assert _capture_slack_text(monkeypatch, "P2").startswith("<@U123> ")
    assert "<@U123>" not in _capture_slack_text(monkeypatch, "P4")


# ── Email channel ────────────────────────────────────────


def test_email_no_host_skips(monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    result = nf.send_ticket_notification(_sample_ticket(), email_enabled=True, slack_enabled=False)
    assert result["email"] is False


def test_email_no_recipient_skips(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.delenv("NOTIFIER_EMAIL_TO", raising=False)
    result = nf.send_ticket_notification(_sample_ticket(), email_enabled=True, slack_enabled=False)
    assert result["email"] is False


def test_email_smtp_exception_swallowed(monkeypatch):
    """SMTP 連線失敗不應 propagate。"""
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("NOTIFIER_EMAIL_TO", "admin@example.invalid")

    class _BoomSmtp:
        def __init__(self, *a, **kw): raise OSError("DNS fail")

    monkeypatch.setattr(nf.smtplib, "SMTP", _BoomSmtp)
    result = nf.send_ticket_notification(_sample_ticket(),
                                          email_enabled=True, slack_enabled=False)
    assert result["email"] is False


def test_email_smtp_sends_when_configured(monkeypatch):
    """完整 SMTP 流程：呼叫 starttls / login / send_message。"""
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_USER", "u")
    monkeypatch.setenv("SMTP_PASSWORD", secrets.token_hex(4))  # 測試用帳密於執行期產生
    monkeypatch.setenv("NOTIFIER_EMAIL_TO", "admin@example.invalid, oncall@example.invalid")

    calls = {"starttls": 0, "login": 0, "send_message": 0}

    class _FakeSmtp:
        def __init__(self, host, port, timeout=None):
            calls["init"] = (host, port)
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def starttls(self, context=None): calls["starttls"] += 1
        def login(self, u, p): calls["login"] += 1
        def send_message(self, msg):
            calls["send_message"] += 1
            calls["to"] = msg["To"]
            calls["subject"] = msg["Subject"]

    monkeypatch.setattr(nf.smtplib, "SMTP", _FakeSmtp)
    result = nf.send_ticket_notification(_sample_ticket(),
                                          email_enabled=True, slack_enabled=False)
    assert result["email"] is True
    assert calls["starttls"] == 1
    assert calls["login"] == 1
    assert calls["send_message"] == 1
    assert "admin@example.invalid" in calls["to"]
    assert "oncall@example.invalid" in calls["to"]


def test_email_smtp_ssl_mode_never_uses_plain_smtp(monkeypatch):
    """SMTP_SECURITY=ssl → 走 SMTPS（預設埠 465），不得建立明文 SMTP 連線。"""
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_SECURITY", "ssl")
    monkeypatch.delenv("SMTP_PORT", raising=False)
    monkeypatch.setenv("NOTIFIER_EMAIL_TO", "admin@example.invalid")

    calls = {}

    class _FakeSmtpSsl:
        def __init__(self, host, port, timeout=None, context=None):
            calls["init"] = (host, port)
            calls["has_context"] = context is not None
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def send_message(self, msg): calls["sent"] = True

    class _PlainSmtpMustNotBeUsed:
        def __init__(self, *a, **kw): raise AssertionError("明文 SMTP 不應被使用")

    monkeypatch.setattr(nf.smtplib, "SMTP_SSL", _FakeSmtpSsl)
    monkeypatch.setattr(nf.smtplib, "SMTP", _PlainSmtpMustNotBeUsed)
    result = nf.send_ticket_notification(_sample_ticket(),
                                          email_enabled=True, slack_enabled=False)
    assert result["email"] is True
    assert calls == {"init": ("smtp.example.com", 465), "has_context": True, "sent": True}


def test_email_starttls_cannot_be_disabled(monkeypatch):
    """舊設定 SMTP_STARTTLS=false 不再能關掉加密：STARTTLS 仍必定執行。"""
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_STARTTLS", "false")
    monkeypatch.setenv("NOTIFIER_EMAIL_TO", "admin@example.invalid")
    calls = {"starttls": 0}

    class _FakeSmtp:
        def __init__(self, host, port, timeout=None): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def starttls(self, context=None): calls["starttls"] += 1
        def send_message(self, msg): pass

    monkeypatch.setattr(nf.smtplib, "SMTP", _FakeSmtp)
    result = nf.send_ticket_notification(_sample_ticket(),
                                          email_enabled=True, slack_enabled=False)
    assert result["email"] is True
    assert calls["starttls"] == 1


# ── 兩 channel 獨立性 ────────────────────────────────────


def test_email_failure_does_not_block_slack(monkeypatch):
    """email 失敗時，slack 仍應嘗試發送。"""
    monkeypatch.delenv("SMTP_HOST", raising=False)  # email 必失敗
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://example.com/webhook")

    class _OkResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass

    result = nf.send_ticket_notification(
        _sample_ticket(),
        email_enabled=True, slack_enabled=True,
        slack_opener=lambda req, timeout=None: _OkResp(),
    )
    assert result["email"] is False
    assert result["slack"] is True


# ── ticket_store.create 整合 ──────────────────────────────


def test_create_ticket_triggers_notifier(monkeypatch, tmp_path):
    """TicketStore.create(notify=True) 應呼叫 send_ticket_notification。"""
    from backend.services.ticket_store import TicketSource, TicketStore

    called = []
    def fake_notify(ticket, **kwargs):
        called.append(ticket)
        return {"email": None, "slack": None}

    monkeypatch.setattr(
        "backend.services.notifier.send_ticket_notification",
        fake_notify,
    )

    store = TicketStore(tmp_path / "tickets.json")
    store.create(source=TicketSource.HARD_GATE, severity="P1", class_="A",
                 title="t", description="d", notify=True)
    assert len(called) == 1
    assert called[0]["severity"] == "P1"


def test_create_ticket_with_notify_false_skips_notifier(monkeypatch, tmp_path):
    from backend.services.ticket_store import TicketSource, TicketStore

    called = []
    monkeypatch.setattr(
        "backend.services.notifier.send_ticket_notification",
        lambda t, **k: called.append(t),
    )

    store = TicketStore(tmp_path / "tickets.json")
    store.create(source=TicketSource.HARD_GATE, severity="P1", class_="A",
                 title="t", description="d", notify=False)
    assert called == []


def test_create_ticket_notifier_failure_does_not_block(monkeypatch, tmp_path):
    """notifier 拋例外不應阻擋 ticket 寫入。"""
    from backend.services.ticket_store import TicketSource, TicketStore

    def boom(*a, **kw):
        raise RuntimeError("notifier broke")
    monkeypatch.setattr(
        "backend.services.notifier.send_ticket_notification",
        boom,
    )

    store = TicketStore(tmp_path / "tickets.json")
    t = store.create(source=TicketSource.HARD_GATE, severity="P1", class_="A",
                     title="t", description="d", notify=True)
    assert t.id.startswith("TKT-")
    # ticket 仍應存在
    again = store.get(t.id)
    assert again is not None
