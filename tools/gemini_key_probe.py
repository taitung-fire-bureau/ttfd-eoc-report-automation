"""三把 Gemini 金鑰可用性檢查；不代表剩餘每日額度。

對 GEMINI_API_KEY / GEMINI_API_KEY_2 / GEMINI_API_KEY_3 各發一次最小的
generateContent 請求，區分授權、模型、限流及服務忙碌問題。

用法：
    .venv/Scripts/python.exe tools/gemini_key_probe.py           # 探測三把
    .venv/Scripts/python.exe tools/gemini_key_probe.py --model gemini-3.6-flash

注意：
  - 每把金鑰發一次最小請求；手動查看用，勿掛排程。
  - 額度按「專案」計，太平洋午夜重置＝台灣下午 3 點（夏令）/ 4 點（冬令）。
    同專案的多把金鑰不會增加額度；依模型／方案以 AI Studio 顯示為準。
  - 429 可能是每分鐘請求、token 或其他配額限制，不一定是每日額度耗盡。
  - 不重試、不退避：探針只看當下狀態，撞 429 直接回報。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

# Windows 主控台預設 cp950，印 emoji/中文會 UnicodeEncodeError → 強制 UTF-8
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
KEY_NAMES = ("GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3")
DEFAULT_MODEL = "gemini-3.6-flash"


def resolve_model(cli_model: str | None) -> str:
    """模型名優先序：--model > 環境變數 GEMINI_MODEL > 根目錄 .env > 預設值。"""
    if cli_model:
        return cli_model
    env_model = (os.environ.get("GEMINI_MODEL") or "").strip()
    if env_model:
        return env_model
    dotenv = Path(__file__).resolve().parent.parent / ".env"
    if dotenv.is_file():
        for line in dotenv.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("GEMINI_MODEL="):
                value = line.split("=", 1)[1].strip().strip('"').strip("'")
                if value:
                    return value
    return DEFAULT_MODEL


def probe_one(key: str, model: str, timeout: float) -> tuple[str, str]:
    """回傳 (狀態標記, 說明)。發最小 payload、限制輸出 token 以省額度。"""
    url = f"{BASE_URL}/models/{model}:generateContent"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": "ping"}]}],
        "generationConfig": {"maxOutputTokens": 1},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout):
            return "OK", "200 本次請求通過（不代表剩餘每日額度）"
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8", errors="replace"))
            detail = body.get("error", {}).get("message", "").replace(key, "[REDACTED]")[:240]
        except Exception:
            pass
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        if exc.code == 429:
            note = "429 限流或配額不足；請到 AI Studio 確認 RPM／TPM／RPD"
            if retry_after:
                note += f"，Retry-After={retry_after}s"
            return "RATE_LIMITED", note
        if exc.code == 404:
            return "MODEL_UNAVAILABLE", f"404 此金鑰無法使用指定模型：{detail}"
        if exc.code in (401, 403):
            return "INVALID", f"{exc.code} 金鑰無效或未授權：{detail}"
        if exc.code >= 500:
            return "OVERLOADED", f"{exc.code} 伺服器端問題（非額度）：{detail}"
        return "ERROR", f"{exc.code} {detail}"
    except Exception as exc:  # 連線失敗、逾時等
        return "UNREACHABLE", f"連線失敗：{type(exc).__name__}"


def main() -> int:
    ap = argparse.ArgumentParser(description="三把 Gemini 金鑰額度健檢探針")
    ap.add_argument("--model", help=f"探測用模型（預設讀 GEMINI_MODEL/.env，再退 {DEFAULT_MODEL}）")
    ap.add_argument("--timeout", type=float, default=20.0, help="單次請求逾時秒數（預設 20）")
    args = ap.parse_args()

    model = resolve_model(args.model)
    icons = {"OK": "✅", "RATE_LIMITED": "🔴", "INVALID": "❌",
             "OVERLOADED": "⚠️", "ERROR": "⚠️", "UNREACHABLE": "⚠️"}
    print(f"模型：{model}（每把發 1 次最小請求）")
    print("實際配額：https://aistudio.google.com/rate-limit")
    print("RPD＝每日請求上限，RPM＝每分鐘請求上限，TPM＝每分鐘輸入 token 上限。")
    print("同專案的多把金鑰共用配額；一份報告可能呼叫模型多次。\n")

    any_found = False
    exit_code = 0
    for name in KEY_NAMES:
        key = (os.environ.get(name) or "").strip()
        if not key:
            print(f"⬜ {name:<18} 未設定")
            continue
        any_found = True
        status, note = probe_one(key, model, args.timeout)
        print(f"{icons.get(status, '⚠️')} {name:<18} {status:<18} {note}")
        if status != "OK":
            exit_code = 1

    if not any_found:
        print("\n三把金鑰都沒設定（應在 Windows 使用者環境變數）", file=sys.stderr)
        return 2
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
