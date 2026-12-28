"""
Notifier — 異常 ticket 通知系統（TODO-B6 §9.1）。

對應 docs/technical/exception_ticket_system.md §9.1 後續延伸：
- ticket 建立時 opt-in 觸發
- email SMTP + Slack webhook 兩種 channel
- env-driven 設定，無設定即跳過（不阻擋 ticket 流程）
- 任一 channel 失敗都不應阻擋其他 channel 或 ticket 本身

設計選擇：
- **opt-in via env**：NOTIFIER_EMAIL_ENABLED / NOTIFIER_SLACK_ENABLED
- **純函式 send_ticket_notification(ticket)** — 內部處理 channel 路由
- **吞掉所有例外**：notifier 失敗只 log warning，不 raise
- **依 severity 決定觸發**：可設 NOTIFIER_MIN_SEVERITY=P2 跳過 P3/P4

A.6 強化（2026-05-22）：依嚴重度對 Slack 訊息加 mention，確保高嚴重度
（預設 P1 = 禁止生成）能 ping 到值班，而非只貼頻道。
- NOTIFIER_SLACK_MENTION：mention 字串（如 `<!channel>` / `<!here>` / `<@U123>`）
- NOTIFIER_SLACK_MENTION_MIN_SEVERITY：觸發門檻（預設 P1）
- 未設 NOTIFIER_SLACK_MENTION → 不加 mention（零行為變更）

不在 v0.1 / A.6：
- 重試佇列 / 死信佇列（DLQ）
- Microsoft Teams webhook（Line Notify 已於 2025-03 停用，不採）
- HTML email template（純文字 + Markdown）
"""
from __future__ import annotations

import json
import logging
import os
import smtplib
import ssl
import urllib.request
from email.message import EmailMessage
from typing import Any, Optional

logger = logging.getLogger(__name__)


_SEVERITY_RANK = {"P1": 4, "P2": 3, "P3": 2, "P4": 1}


def _env_bool(key: str, default: bool = False) -> bool:
    val = os.getenv(key, "").lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return default


def _meets_min_severity(severity: str) -> bool:
    """檢查 ticket 是否達 NOTIFIER_MIN_SEVERITY 門檻（缺則接受全部）。"""
    min_sev = os.getenv("NOTIFIER_MIN_SEVERITY", "").strip()
    if not min_sev:
        return True
    return _SEVERITY_RANK.get(severity, 0) >= _SEVERITY_RANK.get(min_sev, 0)


def _slack_mention_prefix(severity: str) -> str:
    """A.6：高嚴重度 ticket 之 Slack mention 前綴。

    讀 NOTIFIER_SLACK_MENTION（mention 字串）與 NOTIFIER_SLACK_MENTION_MIN_SEVERITY
    （預設 P1）。未設 mention → 回空字串（零行為變更）。
    達門檻時回「<mention> 」（含一個空格，接在訊息前）。
    """
    mention = os.getenv("NOTIFIER_SLACK_MENTION", "").strip()
    if not mention:
        return ""
    min_sev = os.getenv("NOTIFIER_SLACK_MENTION_MIN_SEVERITY", "P1").strip() or "P1"
    if _SEVERITY_RANK.get(severity, 0) >= _SEVERITY_RANK.get(min_sev, 0):
        return mention + " "
    return ""


# ── 訊息格式化 ─────────────────────────────────────────────


def format_ticket_summary(ticket: dict) -> dict:
    """把 ticket 轉為通知用的 (subject, plain_body, markdown_body)。"""
    severity = ticket.get("severity", "P?")
    cls = ticket.get("class_", "?")
    tid = ticket.get("id", "TKT-?")
    title = ticket.get("title", "(無標題)")
    description = ticket.get("description", "")
    run_id = ticket.get("run_id") or "—"
    source = ticket.get("source", "?")
    error_codes = ticket.get("error_codes") or []

    subject = f"[{severity}/{cls}] {tid} — {title}"
    plain = (
        f"異常 Ticket 通知\n"
        f"================\n"
        f"ID: {tid}\n"
        f"Severity: {severity}    Class: {cls}\n"
        f"Source: {source}    Run: {run_id}\n"
        f"Error codes: {', '.join(error_codes) if error_codes else '(none)'}\n\n"
        f"Title: {title}\n\n"
        f"Description:\n{description}\n"
    )
    markdown = (
        f"*[{severity}/{cls}]* `{tid}` — {title}\n"
        f"• Source: `{source}`\n"
        f"• Run: `{run_id}`\n"
        f"• Error codes: {', '.join(error_codes) if error_codes else '_(none)_'}\n\n"
        f"```\n{description}\n```"
    )
    return {"subject": subject, "plain": plain, "markdown": markdown}


# ── Email channel ────────────────────────────────────────


def _send_email(subject: str, body: str) -> bool:
    """以 SMTP 寄送純文字 email；任何失敗回 False（log warning）。

    傳輸一律加密，不提供明文 SMTP（舊的 SMTP_STARTTLS=false 已不再支援）：
    - ``SMTP_SECURITY=starttls``（預設，埠 587）：先建 SMTP 連線，**立即** STARTTLS；
    - ``SMTP_SECURITY=ssl``（埠 465）：一開始就以 TLS 連線（SMTPS）。
    兩種模式都驗證伺服器憑證（``ssl.create_default_context()``），
    帳密與信件內容只在加密通道建立後才送出。
    """
    host = os.getenv("SMTP_HOST")
    if not host:
        logger.debug("[notifier] SMTP_HOST 未設定，跳過 email")
        return False
    implicit_tls = (os.getenv("SMTP_SECURITY") or "starttls").strip().lower() == "ssl"
    port = int(os.getenv("SMTP_PORT") or ("465" if implicit_tls else "587"))
    user = os.getenv("SMTP_USER", "")
    password = os.getenv("SMTP_PASSWORD", "")
    from_addr = os.getenv("SMTP_FROM", user or "noreply@localhost")
    to_addrs = [a.strip() for a in os.getenv("NOTIFIER_EMAIL_TO", "").split(",") if a.strip()]
    if not to_addrs:
        logger.warning("[notifier] NOTIFIER_EMAIL_TO 未設定，跳過 email")
        return False

    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = ", ".join(to_addrs)
    msg["Subject"] = subject
    msg.set_content(body)

    tls_context = ssl.create_default_context()
    try:
        if implicit_tls:
            with smtplib.SMTP_SSL(host, port, timeout=10, context=tls_context) as server:
                if user and password:
                    server.login(user, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=10) as server:
                server.starttls(context=tls_context)
                if user and password:
                    server.login(user, password)
                server.send_message(msg)
        logger.info("[notifier] email 已寄送至 %s", to_addrs)
        return True
    except Exception as e:
        logger.warning("[notifier] email 寄送失敗（吞掉）：%s", e)
        return False


# ── Slack channel ────────────────────────────────────────


def _send_slack(text: str, *, opener: Any = urllib.request.urlopen) -> bool:
    """以 Slack incoming webhook 送訊息；任何失敗回 False。

    Args:
        opener: 注入點（測試用） — 預設 urllib.request.urlopen
    """
    url = os.getenv("SLACK_WEBHOOK_URL")
    if not url:
        logger.debug("[notifier] SLACK_WEBHOOK_URL 未設定，跳過 Slack")
        return False
    try:
        payload = json.dumps({"text": text}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener(req, timeout=10) as resp:
            status = getattr(resp, "status", 200)
            if status >= 400:
                logger.warning("[notifier] Slack 回應 status=%s", status)
                return False
        logger.info("[notifier] Slack 已送出")
        return True
    except Exception as e:
        logger.warning("[notifier] Slack 送出失敗（吞掉）：%s", e)
        return False


# ── 主 API ────────────────────────────────────────────────


def send_ticket_notification(
    ticket: dict,
    *,
    email_enabled: Optional[bool] = None,
    slack_enabled: Optional[bool] = None,
    slack_opener: Any = None,
) -> dict:
    """送出 ticket 建單通知。

    Args:
        ticket: ticket dict（asdict 結構，含 severity / id / title 等）
        email_enabled: 強制覆寫 NOTIFIER_EMAIL_ENABLED env（測試用）
        slack_enabled: 強制覆寫 NOTIFIER_SLACK_ENABLED env（測試用）
        slack_opener: urlopen 替身（測試用）

    Returns:
        dict — {"email": True/False/None(skipped), "slack": ...}
        各 channel 結果；None 表示因 env 或門檻未觸發
    """
    severity = ticket.get("severity", "")
    result: dict[str, bool | None] = {"email": None, "slack": None}

    if not _meets_min_severity(severity):
        logger.debug("[notifier] ticket %s severity=%s 未達 min_severity，整體跳過",
                     ticket.get("id"), severity)
        return result

    summary = format_ticket_summary(ticket)

    email_on = email_enabled if email_enabled is not None else _env_bool("NOTIFIER_EMAIL_ENABLED", False)
    if email_on:
        result["email"] = _send_email(summary["subject"], summary["plain"])

    slack_on = slack_enabled if slack_enabled is not None else _env_bool("NOTIFIER_SLACK_ENABLED", False)
    if slack_on:
        kwargs = {"opener": slack_opener} if slack_opener is not None else {}
        slack_text = _slack_mention_prefix(severity) + summary["markdown"]
        result["slack"] = _send_slack(slack_text, **kwargs)

    return result
