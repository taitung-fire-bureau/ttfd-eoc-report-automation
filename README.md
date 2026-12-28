# 災害應變處置報告自動化生成系統

**臺東縣消防局**

**版本**：v1.0.6（2026-12-28）｜變更紀錄見 [CHANGELOG.md](CHANGELOG.md)

> 本專案為臺東縣消防局參加數位發展部「數據賦能 公益創新」資料創新暨技術應用輔導計畫之成果，依 MIT 授權公開於公共程式平臺（code.gov.tw）。
> 公開版不含任何真實災情資料、個人資料、金鑰與機關內部網路設定；執行前請依 `.env.example` 自行設定。

自動化產製「災害應變中心處置報告」，整合多元資料來源，提供即時資料擷取與智能報告生成。

---

## 🎯 專案狀態

**正式發布** | 臺東縣消防局 - 資料創新暨技術應用輔導專案

### 主要功能

✅ **資料整合擷取**
- 中央氣象署開放資料 (雨量/風速)
- 臺東縣消防局災情看板爬蟲
- 版本差異自動偵測
- 邏輯檢查機制

✅ **後台管理系統**
- 使用者認證與權限管理 (admin/editor/reviewer)
- 完整操作紀錄追蹤
- 管理後台界面

✅ **異常處理機制**
- API Shutdown 自動備援
- 爬蟲封鎖處理流程
- 網頁結構變更偵測

---

## 🏗️ 技術架構

### 前端 Dashboard (Next.js)
```
dashboard/
├── lib/          # 核心函式庫 (JWT, 密碼加密, 操作紀錄)
├── contexts/     # React Context (認證狀態)
├── hooks/        # Custom Hooks (useAuth, useActionLog)
├── pages/        # 頁面與 API Routes
│   ├── api/      # RESTful API
│   ├── index.js  # 主控台
│   ├── login.js  # 登入頁面
│   └── admin.js  # 管理後台
└── data/         # 本地資料儲存 (需手動建立初始檔案)
```

### 後端 (Python)
```
backend/
├── agents/       # 各階段處理節點 (資料擷取、異常檢核、草稿撰寫、品質評分、人工審核)
├── graph/        # LangGraph 工作流程與 checkpoint
├── services/     # 共用服務 (固定規則檢核、數值來源追溯、報告帳本、教育訓練問答)
├── scripts/      # 命令列工具 (產報、回溯驗證、評測)
└── models/ isa/ utils/ config/   # 資料模型與共用工具
mock-site/        # 測試用 Mock Server
```

---

## 🚀 快速開始

### 環境需求

- **Node.js** 20.9+ (Dashboard)
- **Python** 3.11.5+ (資料擷取)
- **npm** 或 **yarn**

### 安裝步驟

#### 1. Clone 專案
```bash
git clone https://github.com/taitung-fire-bureau/ttfd-eoc-report-automation.git
cd ttfd-eoc-report-automation
```

#### 2. 設定環境變數

```bash
# 根目錄建立 .env
echo "CWA_API_KEY=你的氣象署API金鑰" > .env

# Dashboard 建立 .env.local (可選)
echo "JWT_SECRET=your-secret-key" > dashboard/.env.local
```

> 📌 **取得 API 金鑰**: [中央氣象署開放資料平台](https://opendata.cwa.gov.tw/)

#### 3. 安裝依賴

```bash
# Python 依賴
pip install -r requirements.txt

# Dashboard 依賴
cd dashboard
npm install
```

#### 4. 初始化資料檔案

```bash
# 建立必要的資料目錄與檔案
mkdir -p dashboard/data
echo "[]" > dashboard/data/action-log.json

# 帳號檔不隨程式提供：請以 dashboard/data/users.json.template 為範本建立
# dashboard/data/users.json，密碼欄填入自行產生的 bcrypt 雜湊
```

#### 5. 啟動服務

```bash
# Terminal 1: Mock Server (測試環境)
cd mock-site
python mock_server.py

# Terminal 2: Dashboard
cd dashboard
npm run dev
```

#### 6. 存取系統

開啟瀏覽器前往: **http://localhost:3000**

系統不提供預設密碼，請使用自行建立的帳號登入。角色分為管理員、編輯者與審核者。

---

## 📖 使用說明

### 1. 資料擷取

系統支援兩種資料來源：
- **正式環境**: 連接真實災害應變中心 (需 VPN)
- **測試環境**: 使用 Mock Server 模擬資料

### 2. 操作紀錄

所有使用者操作將自動記錄至 `dashboard/data/action-log.json`：
- 登入/登出
- 資料擷取
- 編輯/審核
- 報告發布

### 3. 管理後台

管理員可透過 `/admin` 頁面：
- 管理使用者帳號
- 查看操作紀錄
- 監控系統狀態

---

## 🔒 安全性

### 敏感資料保護

本專案已正確設定 `.gitignore` 排除：
- API 金鑰 (`.env`)
- 使用者資料 (`users.json`)
- 操作紀錄 (`action-log.json`)
- Session 資料

### 認證機制

- **JWT Token** 認證
- **bcrypt** 密碼雜湊
- **HttpOnly Cookie** 防 XSS
- **路由保護** 自動攔截

---

## 📚 文件

- [系統架構說明](./docs/architecture/README.md)
- [產報流程地圖](./docs/technical/20260830_pipeline_paths_map.md)
- [異常處理](./docs/architecture/exception_handling.md)
- [固定規則與 AI 提示的分工](./docs/technical/fixed_rules_vs_ai_hints.md)
- [資料來源策略](./docs/technical/data_source_strategy.md)
- [部署說明](./docs/technical/deployment.md)
- [版本變更紀錄](./CHANGELOG.md)

---

## 🛠️ 開發相關

### 專案結構

```
ttfd-eoc-report-automation/
├── backend/            # Python 後端 (工作流程、檢核規則、產報)
├── dashboard/          # Next.js 前端應用
├── mock-site/          # 測試用 Mock Server
├── tests/              # 自動化測試
├── docs/               # 架構與技術文件
├── deploy/             # 部署腳本
├── config/             # 規則與設定檔
├── docx_template/      # 處置報告 Word 範本
├── tools/              # 維運小工具
└── requirements.txt    # Python 依賴
```

### 資料來源

- [中央氣象署開放資料平台](https://opendata.cwa.gov.tw/)
- 臺東縣消防局災情看板 (內部)

### 版本控制

- 分支策略: `main` (穩定版本)
- Commit 規範: 使用中文描述變更內容

---

## ⚠️ 重要提醒

1. **首次部署**: 務必自行設定各帳號的密碼
2. **API 金鑰**: 定期更新並妥善保管
3. **資料備份**: 定期備份 `data/` 目錄
4. **日誌審查**: 每週檢查操作紀錄

---

## 📧 聯絡資訊

**專案負責人**: 臺東縣消防局  
**系統開發聯絡窗口**: 資通作業科／科技救災分隊  
**電子郵件**: fb0131a@ttfd.taitung.gov.tw

---

## 🙏 致謝

本系統於數位發展部「數據賦能 公益創新」資料創新暨技術應用輔導專案期間開發，感謝輔導教練 Connyn Kang-Lin Chang 與 Johnson Yang 的指導。

---

## 📝 授權

本專案以 [MIT License](LICENSE) 授權公開，著作權人為臺東縣消防局。

---

*最後更新: 2026-12-28*
