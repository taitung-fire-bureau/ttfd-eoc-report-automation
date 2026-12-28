# -*- coding: utf-8 -*-
"""教育訓練 QA 機器人漂浮視窗 E2E（DEVLOG-034）。

驗證（真實 prod build 上的行為，unit 測不到的部分）：
1. 登入 → 首頁右下角漂浮圓鈕（qa-fab）存在。
2. 點開 → 面板（qa-panel）展開、歡迎訊息渲染。
3. 問手冊內必中的問題 → 出現回答氣泡 + 出處 chips（qa-sources 帶「第 N 頁」）。
   斷言以「確定性的檢索 sources」為主：LLM（Ollama/Gemini）在不在線都能綠
   （LLM 掛 → degraded 原文直出，sources 照樣有）。
4. 問手冊外的無關問題 → 拒答話術（不瞎掰）。
5. 全程無 uncaught page error。

執行方式同 tests/e2e/README.md（prod build + JWT_SECRET + .venv python）：
    cd dashboard && npm run build:safe && npm run start（先設定隨機 JWT_SECRET 與 E2E_PASSWORD）
    .venv/Scripts/python.exe tests/e2e/qa_widget_e2e.py

前置：backend/data/qa_kb.json 已由 qa_ingest.py 建好（KB 缺 → API 503，測試會 FAIL）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ARTIFACTS = Path(__file__).resolve().parent / "_artifacts"
BASE_URL = os.getenv("E2E_BASE_URL", "http://localhost:3000")
USER = os.getenv("E2E_USER", "admin")
PASSWORD = os.getenv("E2E_PASSWORD")
if not PASSWORD:
    raise SystemExit("請先設定 E2E_PASSWORD，再執行 E2E 測試。")

from playwright.sync_api import sync_playwright  # noqa: E402

# 手冊內必中的問題（對齊 EMIC2.0 簡報內容：登入/通報相關，檢索層必有命中）
HIT_QUESTION = "如何登入 EMIC 系統"
# 手冊外的無關問題（檢索分數必低 → 拒答）
MISS_QUESTION = "今天晚餐推薦吃什麼料理"

# QA 查詢含嵌入模型載入 + LLM 呼叫，單題最長等 150 秒
ANSWER_TIMEOUT_MS = 150000


class Checks:
    def __init__(self):
        self.items = []

    def check(self, name, cond):
        self.items.append((name, bool(cond)))
        print(f"  [{'PASS' if cond else 'FAIL'}] {name}")

    @property
    def ok(self):
        return all(ok for _, ok in self.items)


def _login(page):
    page.goto(f"{BASE_URL}/login", wait_until="domcontentloaded", timeout=90000)
    page.get_by_placeholder("請輸入帳號").fill(USER)
    page.get_by_placeholder("請輸入密碼").fill(PASSWORD)
    page.get_by_role("button", name="登入").click()
    page.wait_for_timeout(2000)


def _ask(page, question):
    page.locator("[data-testid='qa-input']").fill(question)
    page.locator("[data-testid='qa-send']").click()
    # 等 loading 出現再消失（= 回答已落地）
    try:
        page.wait_for_selector("[data-testid='qa-loading']", timeout=10000)
    except Exception:  # noqa: BLE001  loading 太快結束沒抓到也沒關係
        pass
    page.wait_for_selector(
        "[data-testid='qa-loading']", state="detached", timeout=ANSWER_TIMEOUT_MS,
    )
    page.wait_for_timeout(400)


def main() -> int:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    checks = Checks()
    page_errors = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
        page = browser.new_page()
        page.set_default_timeout(90000)
        page.on("pageerror", lambda e: page_errors.append(str(e)))

        _login(page)
        checks.check("e2e: login leaves /login", "/login" not in page.url)

        page.goto(f"{BASE_URL}/", wait_until="domcontentloaded", timeout=90000)
        page.wait_for_selector("[data-testid='qa-fab']", timeout=90000)
        page.screenshot(path=str(ARTIFACTS / "qa_1_fab.png"))
        checks.check("floating fab visible", page.locator("[data-testid='qa-fab']").count() == 1)
        checks.check("panel hidden before click",
                     page.locator("[data-testid='qa-panel']").count() == 0)

        # 點開面板
        page.locator("[data-testid='qa-fab']").click()
        page.wait_for_selector("[data-testid='qa-panel']", timeout=10000)
        page.screenshot(path=str(ARTIFACTS / "qa_2_panel.png"))
        checks.check("panel opens on click",
                     page.locator("[data-testid='qa-panel']").count() == 1)
        checks.check("panel title rendered",
                     page.locator("text=教育訓練 QA").count() > 0)

        # 手冊內問題 → 必須有出處 chips（檢索層確定性行為）
        _ask(page, HIT_QUESTION)
        page.screenshot(path=str(ARTIFACTS / "qa_3_answer.png"), full_page=False)
        checks.check("hit question returns sources",
                     page.locator("[data-testid='qa-sources']").count() >= 1)
        chips_text = ""
        if page.locator("[data-testid='qa-sources']").count():
            chips_text = page.locator("[data-testid='qa-sources']").last.inner_text()
        checks.check("sources cite slide page", "頁" in chips_text)
        bubbles = page.locator(".qa-bubble.bot")
        checks.check("bot answer bubble appended", bubbles.count() >= 2)  # 歡迎 + 回答

        # 手冊外問題 → 拒答話術、不出現新出處
        sources_before = page.locator("[data-testid='qa-sources']").count()
        _ask(page, MISS_QUESTION)
        page.screenshot(path=str(ARTIFACTS / "qa_4_refuse.png"))
        checks.check("miss question refused (no fabrication)",
                     page.locator("text=手冊裡沒有寫到").count() >= 1)
        checks.check("miss question adds no sources",
                     page.locator("[data-testid='qa-sources']").count() == sources_before)

        browser.close()

    print("=== page errors (uncaught) ===")
    for e in page_errors:
        print("  ", e)
    passed = checks.ok and not page_errors
    print(f"RESULT: {'PASS' if passed else 'FAIL'}  (artifacts: {ARTIFACTS})")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
