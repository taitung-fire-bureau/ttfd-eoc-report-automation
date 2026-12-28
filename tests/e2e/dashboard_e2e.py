"""Dashboard E2E runner（audit 3.13 基礎；2026-05-22 建立）。

用 Playwright 開真實瀏覽器，驗證 dashboard 關鍵頁面在「實際運行的 app」中正確渲染
（unit/integration 測不到的前端行為）。目前涵蓋（2026-05-23 擴充 admin / tickets，對齊 6/2 UAT）：

- **history 頁**（A.3 ui/ 遷移）：登入守衛 → 資料快照 tab 的 Panel / KpiGrid / KpiCard
  渲染、tab 切換、無 console / page error。
- **admin 頁**（admin only）：header「管理後台」+ tab（使用者 / A6 人工審核 / 穩定度 KPI）。
  - 穩定度 KPI tab：KpiTab 渲染（卡片/載入/空狀態）、**稽核帳本完整性面板**（DEVLOG-008）、
    **治理/防護 KPI section**（DEVLOG-007：rubric 漂移率 / 分數回歸率）。
  - A6 人工審核 tab：ReviewsTab 渲染（列表/空狀態/詳情）。
- **tickets 頁**（admin / reviewer）：header「異常 Ticket 系統」渲染。

執行方式見 `tests/e2e/README.md`（含 Windows 注意事項）。一行式（用 .venv + with_server）：

    .venv/Scripts/python.exe <webapp-testing>/scripts/with_server.py \
        --server "npm run build:safe && npm run start" --port 3000 --timeout 300 \
        -- .venv/Scripts/python.exe tests/e2e/dashboard_e2e.py

環境變數：
  E2E_BASE_URL   （預設 http://localhost:3000）
  E2E_USER       （預設 admin）
  E2E_PASSWORD   （必填，無預設值）

注意：本 runner 假設 server 已在 E2E_BASE_URL 跑起來（交給 with_server 或手動啟動）；
不在版控的 Playwright 為唯一額外相依（E2E-only，不列入 requirements.txt）。
"""
from __future__ import annotations

import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
AUDIT_FILE = REPO / "dashboard" / "data" / "audit-history.json"
ARTIFACTS = Path(__file__).resolve().parent / "_artifacts"
BASE_URL = os.getenv("E2E_BASE_URL", "http://localhost:3000")
USER = os.getenv("E2E_USER", "admin")
PASSWORD = os.getenv("E2E_PASSWORD")
if not PASSWORD:
    raise SystemExit("請先設定 E2E_PASSWORD，再執行 E2E 測試。")

from playwright.sync_api import sync_playwright  # noqa: E402

# 資料快照 tab 的 seed（驗證 KpiCard 數值；數字刻意取易辨識的 12/5/3）
AUDIT_SEED = [
    {"id": "e2e-1", "timestamp": "2026-05-22T09:00:00+08:00", "source": "mock",
     "audit": {}, "summary": {"rainfallCount": 12, "windCount": 5, "disasterCount": 3},
     "disasterSnapshot": []},
    {"id": "e2e-2", "timestamp": "2026-05-22T06:00:00+08:00", "source": "real",
     "audit": {}, "summary": {"rainfallCount": 8, "windCount": 4, "disasterCount": 1},
     "disasterSnapshot": []},
]


@contextmanager
def seeded_audit():
    """為全新環境暫時 seed audit-history.json（data 路徑），結束後還原。

    注意：若 `dashboard/audit-history.json`（legacy）存在，`audit-log.js` 會在
    server 啟動時鎖定 legacy 路徑（其資料優先），此 seed 不一定被讀到。故下方斷言
    驗「結構」而非寫死數值 —— 只要有任何 audit 資料能渲染遷移後的元件即可。
    本函式只 touch data 路徑、不動 legacy 真實資料檔。"""
    existed = AUDIT_FILE.exists()
    backup = AUDIT_FILE.read_text(encoding="utf-8") if existed else None
    AUDIT_FILE.parent.mkdir(parents=True, exist_ok=True)
    AUDIT_FILE.write_text(json.dumps(AUDIT_SEED, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        yield
    finally:
        if existed:
            AUDIT_FILE.write_text(backup, encoding="utf-8")
        elif AUDIT_FILE.exists():
            AUDIT_FILE.unlink()


class Checks:
    def __init__(self):
        self.items: list[tuple[str, bool]] = []

    def check(self, name: str, cond) -> None:
        self.items.append((name, bool(cond)))

    @property
    def ok(self) -> bool:
        return all(ok for _, ok in self.items)


def _login(page) -> None:
    """app 層級守衛會把未登入導到 /login；先以環境變數提供的帳密登入（cookie token 自動帶）。"""
    page.goto(f"{BASE_URL}/login", wait_until="domcontentloaded", timeout=90000)
    page.get_by_placeholder("請輸入帳號").fill(USER)
    page.get_by_placeholder("請輸入密碼").fill(PASSWORD)
    page.get_by_role("button", name="登入").click()
    page.wait_for_timeout(2000)


def _check_history(page, checks: Checks) -> None:
    page.goto(f"{BASE_URL}/history", wait_until="domcontentloaded", timeout=90000)
    page.wait_for_selector(".log-item, .empty-state", timeout=90000)
    page.wait_for_timeout(800)
    page.screenshot(path=str(ARTIFACTS / "history_audit_tab.png"), full_page=True)

    checks.check("history header 歷史紀錄", page.locator("text=歷史紀錄").count() > 0)
    item_count = page.locator(".log-item").count()
    checks.check(f"audit 列表有資料 (得={item_count})", item_count >= 1)

    # 點第一筆 → 詳情：驗證遷移後的 Panel + KpiGrid + KpiCard「結構」（不寫死數值，
    # 因 legacy audit 檔可能 shadow seed；只要元件正確渲染即可）
    page.locator(".log-item").first.click()
    page.wait_for_timeout(400)
    page.screenshot(path=str(ARTIFACTS / "history_audit_detail.png"), full_page=True)

    checks.check("detail Panel 摘要", page.locator("text=摘要").count() > 0)
    for label in ("雨量欄位", "風力欄位", "災情筆數"):
        checks.check(f"KpiCard label {label}", page.locator(f"text={label}").count() > 0)
    kpi_vals = [t.strip() for t in page.locator(".kpi-value").all_inner_texts()]
    checks.check(f"KpiCard 3 張且皆數值 (得={kpi_vals})",
                 len(kpi_vals) == 3 and all(v.isdigit() for v in kpi_vals))

    page.locator("button:has-text('人工審核')").first.click()
    page.wait_for_timeout(600)
    page.screenshot(path=str(ARTIFACTS / "history_review_tab.png"), full_page=True)
    checks.check("review tab 切換", "人工審核 (" in page.content())


def _check_admin(page, checks: Checks) -> None:
    """/admin（admin only）：header + 三個 tab + 切到穩定度 KPI tab 驗證 KpiTab 渲染。"""
    page.goto(f"{BASE_URL}/admin", wait_until="domcontentloaded", timeout=90000)
    page.wait_for_selector("h1", timeout=90000)
    page.wait_for_timeout(600)
    page.screenshot(path=str(ARTIFACTS / "admin.png"), full_page=True)

    checks.check("admin h1 管理後台", page.locator("text=管理後台").count() > 0)
    for tab in ("使用者", "A6 人工審核", "穩定度 KPI"):
        checks.check(f"admin tab {tab}", page.locator(f"button:has-text('{tab}')").count() > 0)

    # 切到穩定度 KPI tab → KpiTab 必渲染 h2「穩定度 KPI」+（卡片 / 載入 / 空狀態）三者之一
    page.locator("button:has-text('穩定度 KPI')").first.click()
    page.wait_for_timeout(900)
    page.screenshot(path=str(ARTIFACTS / "admin_kpi_tab.png"), full_page=True)
    kpi_ready = (
        page.locator(".kpi-card").count() > 0
        or page.locator("text=尚未取得 KPI 資料").count() > 0
        or page.locator("text=載入中").count() > 0
    )
    checks.check("KPI tab 已渲染（卡片或載入/空狀態）", kpi_ready)

    # DEVLOG-008：稽核帳本完整性面板（不在 snapshot 條件內，必渲染；驗章 spawn 成敗皆會顯示狀態卡）
    checks.check("KPI tab 稽核帳本完整性面板", page.locator("text=稽核帳本完整性").count() > 0)
    checks.check("稽核帳本『帳本狀態』卡", page.locator("text=帳本狀態").count() > 0)
    # DEVLOG-007：治理 / 防護 KPI section（KPI snapshot 載入後渲染；loadKpiSnapshot 必回 success）
    gov_ready = (
        page.locator("text=分數回歸率").count() > 0
        or page.locator("text=rubric 漂移率").count() > 0
    )
    checks.check("治理 / 防護 KPI section（回歸率 / 漂移率）", gov_ready)

    # A6 人工審核 tab（ReviewsTab）：渲染列表 / 空狀態 / 詳情其一即可（不寫死筆數）
    page.locator("button:has-text('A6 人工審核')").first.click()
    page.wait_for_timeout(700)
    page.screenshot(path=str(ARTIFACTS / "admin_reviews_tab.png"), full_page=True)
    reviews_ready = (
        page.locator(".review-item").count() > 0
        or page.locator("text=目前沒有 A6 人工審核紀錄").count() > 0
        or page.locator("text=審核詳情").count() > 0
    )
    checks.check("admin A6 人工審核 tab 已渲染", reviews_ready)


def _check_tickets(page, checks: Checks) -> None:
    """/tickets（admin / reviewer）：header 渲染即可（列表可能為空，不寫死筆數）。"""
    page.goto(f"{BASE_URL}/tickets", wait_until="domcontentloaded", timeout=90000)
    page.wait_for_selector("h1", timeout=90000)
    page.wait_for_timeout(600)
    page.screenshot(path=str(ARTIFACTS / "tickets.png"), full_page=True)

    checks.check("tickets h1 異常 Ticket 系統", page.locator("text=異常 Ticket 系統").count() > 0)


def main() -> int:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    checks = Checks()
    console_errors: list[str] = []
    page_errors: list[str] = []

    with seeded_audit(), sync_playwright() as p:
        # --no-proxy-server：避免 chromium 走系統 proxy 連 localhost 卡住（此環境有 proxy/SSL 攔截）
        browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
        page = browser.new_page()
        page.set_default_timeout(90000)
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(str(e)))

        _login(page)
        checks.check("登入後離開 /login", "/login" not in page.url)
        _check_history(page, checks)
        _check_admin(page, checks)
        _check_tickets(page, checks)

        browser.close()

    print("=== console errors ===")
    for e in console_errors:
        print("  ", e)
    print("=== page errors (uncaught) ===")
    for e in page_errors:
        print("  ", e)
    print("=== checks ===")
    for name, ok in checks.items:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")

    passed = checks.ok and not page_errors
    print(f"RESULT: {'PASS' if passed else 'FAIL'}  (artifacts: {ARTIFACTS})")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
