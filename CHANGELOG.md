# 變更紀錄

本檔記錄各版本的主要變更。格式參考 [Keep a Changelog](https://keepachangelog.com/zh-TW/1.1.0/)，版本號採[語意化版本](https://semver.org/lang/zh-TW/)（主版號.次版號.修訂號）。

## [1.0.6] - 2026-12-28

### 變更

- 精簡說明文件，保留安裝、部署、使用、架構與技術說明，並移除 4 支未使用的小工具；程式功能未變更。

## [1.0.5] - 2026-12-22

### 修正

- 版本資訊：README、`pyproject.toml`、`config/settings.yaml`、`dashboard` 與 `deploy/quick/node` 的 `package.json`／`package-lock.json` 統一為 1.0.5。1.0.3、1.0.4 發布時漏改，仍標示 1.0.2（`deploy/quick/node` 為 1.0.0）。
- 補上本檔底部 1.0.3、1.0.4 的版本連結，並更新 README 的最後更新日期。
- README 環境需求更正為 Python 3.11.5 以上、Node.js 20.9 以上，與 `pyproject.toml` 及 Next.js 的實際需求一致。
- 本檔原本把 1.0.3 的三項變更誤記在 1.0.1、1.0.2 段落，已移回 1.0.3；1.0.1、1.0.2 段落恢復為發布當時的內容。

### 安全性

- `deploy/quick/requirements.lock.txt`：soupsieve 2.10 → 4.0.1。1.0.3 重新產生此檔時以 Python 3.11.0 為解析基準，退回有已知弱點的 2.10（CVE-2026-126190、CVE-2026-126191、CVE-2026-126193）；解析基準改為 3.11.5。

### 移除

- `requirements.txt` 移除 17 個沒有任何套件需要的遺留項目：cloudpickle、filelock、fsspec、Jinja2、markdown-it-py、MarkupSafe、mdurl、mpmath、networkx、Pygments、regex、rich、shellingham、sympy、threadpoolctl、tqdm、typer。

### 變更

- `requirements.txt` 註明 `httpx`、`httpx2` 的來源：本專案程式自 1.0.3 起不再使用，但它們是 `langgraph` 的必要遞移相依（`langgraph-sdk`、`langchain-core` 需要 `httpx`，`langsmith` 需要 `httpx2`），安裝時一定會一併裝入，因此保留並釘定版本。
- 新增單元測試，檢查各檔案的版本號、日期與版本連結是否一致。

## [1.0.4] - 2026-12-17

### 安全性

- 修復弱點掃描列出項目：第三方套件更新至修正版，相關測試通過。包含 Next.js 16.5.2（`dashboard` 與 `deploy/quick/node`）、langgraph 1.3.4、langchain-core 1.9.5、langsmith 0.17.0；langgraph 系列更新後改用 `meteorjson`，不再帶入有弱點的 `orjson`。

### 變更

- `requirements.txt` 重新列入 `httpx`、`httpx2`、`httpcore2`：1.0.3 移除後，安裝 `langgraph` 時仍會自動裝入，且版本未釘定。
- `requirements.txt` 移除 scikit-learn、scipy、numpy、joblib、narwhals、safetensors、huggingface_hub、hf-xet。

## [1.0.3] - 2026-12-17

### 安全性

- 修復弱點掃描列出項目：第三方套件更新至修正版或移除未使用套件，相關單元測試通過。
- `deploy/quick/build_release.py` 不再接受外部 `--ref`；固定只從目前 checkout 的 `HEAD` 建立封裝，避免命令列輸入流入 Git。

### 變更

- 程式的 HTTP 呼叫由 `httpx` 改用既有的 `requests`；`requirements.txt` 不再列出 `httpx`、`httpx2`、`orjson` 與 Torch／Transformers／tokenizers ML 堆疊，QA／A4 維持無模型時的降級路徑。
- `filelock`、`PyYAML`、`pydantic`、`click`、`semver` 更新至報告列出的修正版；簡報轉 PDF 工具改用標準函式庫寫入 PNG PDF，不再把 Pillow 帶入公開依賴。

## [1.0.2] - 2026-12-15

### 安全性

- 修正第三次 Fortify 掃描列出的 Critical SSL、High Command Injection、Path Manipulation 與 SSRF 輸入驗證問題：路徑限制在允許根目錄、事件／檔名採白名單、Git ref 採固定格式，驗收 URL 採 scheme 與 host allowlist。

### 移除

- 從公開版移除 `backend/scripts/demo_auto.py` 與 `backend/scripts/inspect_cwa_fields.py`，不再保留停用 TLS 憑證驗證的示範。

### 變更

- 新增共用安全路徑守門模組與相關單元測試；版本更新為 1.0.2。
- `deploy/quick/build_release.py --ref` 只接受 `HEAD`、`vX.Y.Z` 標籤或 7–40 位 commit SHA，不再接受分支名稱。
- `deploy/quick/acceptance.py` 預設只允許連線 `localhost`／`127.0.0.1`／`::1`；驗收其他主機須以 `--allowed-host`（或環境變數 `ACCEPTANCE_ALLOWED_HOSTS`）明確指定，`deploy/quick` 的安裝與檢查腳本已同步加上。

## [1.0.1] - 2026-12-04

### 修正

- `requirements.txt` 的 PyMySQL 版本誤植為不存在的 `2.2.8`，造成 `pip install -r requirements.txt` 無法完成安裝；更正為 `1.2.3`（與 `deploy/quick` 相同）

### 安全性

- 更新有已知弱點的 Python 相依套件：pillow 13.0.0、torch 2.13.0、transformers 5.10.4、sentence-transformers 5.7.0、langgraph 1.2.25（含 langgraph-checkpoint／-postgres／-sqlite／-sdk）、langchain-core 1.9.0、langsmith 0.16.7、urllib3 2.8.0、lxml 6.1.3、soupsieve 4.0.1、filelock 4.2.12、fsspec 2026.9.0、idna 3.21、anyio 4.14.2、certifi 2026.11.20
- 移除程式未使用、先前版本遺留的相依套件（datasets、diskcache、aiohttp、instructor、langchain-community、langchain-openai、pandas、pyarrow 等 39 個）
- `deploy/quick/requirements.lock.txt`：soupsieve 3.0.4 → 4.0.1

### 變更

- `requirements.txt` 改為「直接相依＋全部遞移相依」皆釘定版本，並補列先前漏列的遞移相依（starlette、tokenizers、scikit-learn、et-xmlfile 等），安裝結果可重現、第三方元件掃描可看到完整清單
- `requirements.txt`、`requirements-dev.txt` 改為純 ASCII 內容，避免部分工具以作業系統字碼頁（如 cp950）讀取時解析失敗
- ruff 由 `requirements.txt` 移至 `requirements-dev.txt`（開發工具，正式執行環境不需要）
- `pyproject.toml` 的最低 Python 版本由 3.10 更正為 3.11.5（現行相依套件的實際下限；soupsieve 4.x 需要 3.11.5 以上），已確認 Python 3.11～3.13 可安裝

## [1.0.0] - 2026-12-03

首次於公共程式平臺公開發行，對應 Git 標籤 `v1.0.0`。

### 主要功能

- **資料擷取**：介接中央氣象署開放資料（雨量、風速）與災情看板資料；主要來源異常時改用備援來源，並在報告中註記來源
- **處置報告產製**：依災害應變中心處置報告範本（壹～捌章）產生草稿，可輸出 Word（.docx）檔
- **固定規則檢核**：格式檢查、跨報次數值比對、邏輯一致性檢查，嚴重問題會阻擋發布
- **數值來源追溯**：草稿中的數值可回溯到資料來源的欄位
- **人工審核**：草稿須經審核者核可才能發布；核可、退回修正與發布都留有稽核紀錄
- **後台管理**：使用者帳號與角色權限（admin／editor／reviewer）、操作紀錄
- **教育訓練問答**：可自行建置知識庫的問答功能（知識庫內容不隨本專案提供）

### 相依套件

- Python 相依套件列於 `requirements.txt`
- 前端相依套件列於 `dashboard/package.json` 與 `dashboard/package-lock.json`

[1.0.6]: https://github.com/taitung-fire-bureau/ttfd-eoc-report-automation/tree/v1.0.6
