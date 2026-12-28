# 部署 Runbook

## 1. 系統架構（部署視角）

本系統是 **Node + Python 混合**單體：

- **Next.js dashboard**（`dashboard/`）是對外的 Web 伺服器（含前端 + API routes）。
- API routes 透過 `spawnSync` 呼叫 **Python 後端腳本**（`backend/scripts/workflow_*.py`），
  路徑相對於 dashboard 的 cwd（`../backend/...`）。
- 因此部署單位**同時需要 Node 與 Python（且裝好 backend 依賴）**，且 dashboard 必須以
  `dashboard/` 為工作目錄啟動（`npm start`），否則 `../backend` 路徑會找不到。

```
[使用者] → Next.js dashboard (Node, port 3000)
              ├── 前端頁面 + /api/*
              └── spawnSync → python ../backend/scripts/workflow_*.py
                                  └── LangGraph workflow + sqlite checkpoint
資料持久化：
  - dashboard/data/*.json（sessions / tickets / audit / users）
  - data/langgraph.sqlite（後端 checkpoint；路徑 = repo root/data）
```

## 2. 必要環境變數（正式環境）

| 變數 | 用途 | 必填 |
|---|---|---|
| `JWT_SECRET` | 登入 token 簽章金鑰；未設則登入 fail-fast | ✅ |
| `DASHBOARD_ALLOWED_ORIGIN` | CORS 允許來源（前端網域/內網位址） | 建議 |
| `CWA_API_KEY` | 氣象署 API | ✅（真實資料） |
| `PYTHON` | dashboard 呼叫的 python 執行檔（容器內預設 `python3`）。**只接受** `python`／`python3`／`python3.N`／`py`，或「實際存在、檔名為 python 樣式（如 `python3.11`、`python.exe`）的絕對或相對路徑（以 cwd 解析）」；設定不合法時明確停止，只有未設定時才自動偵測（專案 `.venv` → 系統 python），見 `dashboard/lib/pythonCommand.js` | 容器內設 |
| `CWA_SSL_VERIFY` / `TTFD_SSL_VERIFY` | SSL 驗證開關 | 視環境 |
| `QA_SIDECAR_URL` | QA 機器人 sidecar 位址（預設 `http://127.0.0.1:8100`）；不可達自動 fallback spawn | 選用 |
| `QA_SIDECAR_TOKEN` | 設了則 dashboard 與 sidecar **兩端須同值**；sidecar `/qa`、`/meta` 需帶 header `x-qa-sidecar-token`（`/health` 免）；未設不擋 | 選用 |
| `LLM_PROVIDER` | QA / A5 的 LLM 後端（demo 用本地 `ollama`；未設依各模組預設） | 視環境 |

> 系統不提供預設密碼，**部署時須自行設定各帳號的密碼**。

> 各 store 路徑覆寫變數（`HITL_SESSION_PATH`、`TICKET_STORE_PATH`、`WORKFLOW_RUNTIME_STORE_PATH`、
> `AUDIT_LEDGER_STORE_PATH`、`EOC_SQLITE_PATH`、`LANGGRAPH_SQLITE_PATH`、`QA_KB_PATH` 等）的值須通過
> 字元白名單（`dashboard/lib/safePath.js`／`backend/utils/safe_path.py`）：允許 ASCII 可列印字元與中日韓文字，
> 不允許控制字元與雙引號、角括號、直線（|）、星號、問號、反引號，冒號只能出現在磁碟代號；
> 不合法時直接報錯，不會改寫到其他位置。

## 3. 用 Docker 部署

根目錄 `Dockerfile` 以「版本標籤 + sha256 digest」固定 Python 與 Node 的基底映像，並以非 root 帳號 `app`（uid 1000）執行。
正式採用前，請先在自己的環境完整執行一次本節步驟。

⚠ 從以 root 執行的舊版映像升級時，既有的 named volume（`dashboard-data`、`backend-data`）須先改為 uid 1000 所有，
否則無法寫入。例如：`docker run --rm -v <volume>:/v alpine chown -R 1000:1000 /v`

```bash
# 1. 設定環境（複製範本後填值）
cp dashboard/.env.example dashboard/.env.local   # 填 JWT_SECRET / CWA_API_KEY / DASHBOARD_ALLOWED_ORIGIN

# 2. 建置 + 啟動
docker compose build
docker compose up -d

# 3. 健康檢查
curl http://localhost:3000/api/health    # 期望 {"status":"ok",...}
```

資料持久化以 named volume 掛載 `dashboard/data` 與 `data/`（見 `docker-compose.yml`）。

## 4. 不用 Docker（手動）

```bash
# 後端依賴
python -m pip install -r requirements.txt
# 前端建置
cd dashboard && npm ci && npm run build
# 啟動（cwd 必須在 dashboard/）
JWT_SECRET=... CWA_API_KEY=... PYTHON=python npm start
```

## 5. 注意事項

- **映像偏大**：backend 依賴含 numpy/scipy/pandas/ragas 等，pip 安裝量大；build 時間長。
- **SSL 攔截環境**：build 時 pip/npm/base image 下載可能撞憑證攔截，
  必要時於 build 環境設定信任 CA 或暫時放寬（勿留於正式映像）。
- **不要把 sqlite / JSON store 放進映像層**：以 volume 掛載，否則重啟即遺失（且多副本不一致）。
- 健康檢查端點 `/api/health` 可供 LB / k8s liveness/readiness 使用。

## 5.1 快速產報部署（`deploy/quick/`）的對內 HTTPS

`deploy/quick` 的閘道伺服器（`server.cjs`）只提供 **HTTPS**，主機 nginx 以 HTTPS 連上游並驗證憑證：

- `install-release.sh` 首次安裝時於 `/opt/eoc-quick/tls/upstream/` 產生對內自簽憑證（CN／SAN＝`localhost`、`127.0.0.1`，
  檔案屬 uid 1000），`compose.yaml` 以唯讀方式掛載到容器的 `/app/tls`；容器內健康檢查透過 `NODE_EXTRA_CA_CERTS` 信任它。
- `nginx.conf` 使用 `proxy_pass https://127.0.0.1:3000` 並 `proxy_ssl_verify on`；還原演練（`verify-host.sh`）同樣以 HTTPS ＋ `--ca` 驗收。
- 基底映像以「版本標籤 + sha256 digest」直接寫在 `deploy/quick/Dockerfile`，`install-release.sh` 檢查並記錄。
- ⚠ **從舊版升級前**，須先產生 `tls/upstream` 憑證並更新 nginx 設定，否則 nginx 連不上新版容器。

## 6. 教育訓練 QA 機器人 sidecar（選用）

QA 機器人預設走 **spawn-per-request**：dashboard `/api/qa` 每次 spawn `backend/scripts/qa_query.py`，
每次重載嵌入模型（5–15s）。**選用**常駐 sidecar 可消除冷啟延遲；**不啟也能運作**（自動 fallback spawn）。

- **前置**：先建好知識庫 `backend/data/qa_kb.json`（`python backend/scripts/qa_ingest.py`；gitignore，手冊改版需重跑）。
- **啟動 sidecar**（與 dashboard 同主機，常駐）：

  ```bash
  # cwd = repo root；啟動時載入 KB + SentenceTransformer 常駐記憶體
  .venv/Scripts/python.exe -m uvicorn backend.services.qa.server:app --port 8100
  # demo 用本地 LLM：另設 LLM_PROVIDER=ollama
  ```

- **dashboard 對接**：設 `QA_SIDECAR_URL`（預設 `http://127.0.0.1:8100`）。`/api/qa` 優先打 sidecar，
  逾時/不可達自動 fallback spawn（`QA_SIDECAR_TIMEOUT_MS` 預設 8000）。
- **內部鑑權（選用）**：設 `QA_SIDECAR_TOKEN` 後，dashboard 與 sidecar **兩端須填相同值**，否則 sidecar
  回 403 → dashboard 視為不可達 → fallback spawn（功能不中斷但失去常駐效益）。`/health` 永遠免 token。
- **探活 / 一致性比對**：`GET /health` 回 `ok/kb_loaded/model_loaded/vectors_trusted` +
  `chunkCount/source_file_hash/ingest_version/embedding_model`，可供 LB/k8s 探活，並比對 sidecar 與 fallback
  spawn 是否讀到**同一份 KB**（`source_file_hash` 不一致代表兩路 KB 版本不同步）。
- **程序監管**：本文件不含 sidecar 的 systemd／pm2／容器化監管設定，請依使用單位的環境自行規劃；
  sidecar 停止時，dashboard 會自動 fallback。
