# Node + Python 混合單體（R2 部署）。
# dashboard(Next.js) 為對外伺服器，會 spawn python 後端腳本，故同一映像需 Node + Python + backend 依賴。
#
# 供應鏈與權限：
# - 基底映像一律以「版本標籤 + sha256 digest」釘死；升級時兩者一起改。
# - 不以 apt-get 安裝任何套件：Python 直接使用官方 python slim 映像（已含 ca-certificates、tzdata），
#   Node／npm 從官方 node 映像複製。requirements.txt 的套件皆有預編譯 wheel，不需編譯工具。
# - 以非 root 帳號（app，uid 1000）執行。
# ⚠ 2026-11 改為上述結構（原為 node:20 映像 + apt-get 安裝 python3／build-essential／curl）；
#   改版後尚未在 Docker 環境重新實測，正式採用前請先依 docs/technical/deployment.md 驗證一次。
FROM node:24.22.3-bookworm-slim@sha256:dc26ae92c9fb15cf6b1d63e20f0944b2efe0f115b20e00be48fb23fceb061c54 AS node

FROM python:3.11.18-slim-bookworm@sha256:a83ba18aef0f865b1a4a611c2cf460fe446f2795673bbb9fe43be570439e3b39

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && groupadd --gid 1000 app \
    && useradd --uid 1000 --gid app --create-home --shell /usr/sbin/nologin app

WORKDIR /app

# 1) 後端 Python 依賴（先複製需求檔以利 layer 快取；版本皆已在 requirements.txt 釘死）
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# 2) 前端依賴（依 package-lock.json 安裝）
COPY dashboard/package.json dashboard/package-lock.json ./dashboard/
RUN cd dashboard && npm ci --no-audit --no-fund

# 3) 複製原始碼並建置前端；執行期需要寫入的目錄交給非 root 帳號
COPY . .
RUN cd dashboard && npm run build \
    && npm prune --omit=dev --no-audit --no-fund \
    && mkdir -p /app/data /app/backend/data /app/dashboard/data /app/dashboard/snapshots /app/歷年處置報告_依事件 \
    && chown -R app:app /app/data /app/backend/data /app/dashboard/data /app/dashboard/snapshots /app/dashboard/.next /app/歷年處置報告_依事件

ENV NODE_ENV=production \
    PYTHON=python3

USER app

# cwd 必須在 dashboard/（API routes 以 ../backend 相對路徑呼叫 python）
WORKDIR /app/dashboard
EXPOSE 3000

# 簡易健康檢查（對應 /api/health；容器內部本機連線）
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD ["node", "-e", "fetch('http://127.0.0.1:3000/api/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"]

CMD ["npm", "start"]
