# Dashboard 端對端測試

用 Playwright 開啟真實瀏覽器，檢查 dashboard 主要頁面在執行中的系統是否正確顯示，
補足單元測試與整合測試涵蓋不到的前端行為。

| 檔案 | 檢查範圍 |
|---|---|
| `dashboard_e2e.py` | 登入、歷史紀錄頁、管理後台（穩定度 KPI、A6 人工審核）、異常 Ticket 頁 |
| `qa_widget_e2e.py` | 首頁右下角的教育訓練問答視窗 |

## 安裝

Playwright 只供端對端測試使用，不在 `requirements.txt` 中，需另外安裝：

```bash
python -m pip install playwright
python -m playwright install chromium
```

請使用安裝本專案後端套件的同一個 Python 環境。

## 執行

1. 啟動 dashboard（production 模式，須先設定 `JWT_SECRET`）：

   ```bash
   cd dashboard
   npm run build:safe
   npm run start
   ```

2. 在另一個終端機，於專案根目錄設定 `E2E_PASSWORD` 後執行：

   ```bash
   python tests/e2e/dashboard_e2e.py
   python tests/e2e/qa_widget_e2e.py
   ```

`qa_widget_e2e.py` 需要先以 `backend/scripts/qa_ingest.py` 建立知識庫 `backend/data/qa_kb.json`，否則測試會失敗。

## 環境變數

| 變數 | 說明 |
|---|---|
| `E2E_BASE_URL` | dashboard 網址，預設 `http://localhost:3000` |
| `E2E_USER` | 登入帳號，預設 `admin`；需具管理員權限 |
| `E2E_PASSWORD` | 登入密碼，必填，沒有預設值 |

截圖輸出到 `tests/e2e/_artifacts/`（不納入版本控制）。退出碼 0 為通過、1 為失敗。

## 注意事項

- 請在測試環境執行。`dashboard_e2e.py` 執行期間會暫時改寫 `dashboard/data/audit-history.json`，結束後還原。
- 請使用 production 建置，不要使用 `next dev`。
- 執行前確認 3000 埠沒有其他程式占用。
- 測試瀏覽器以不經代理伺服器的方式連線到本機。
