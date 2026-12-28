# 快速產報正式部署映像。
# 供應鏈與權限：
# - 基底映像一律以「版本標籤 + sha256 digest」釘死；升級時兩者一起改，並重跑 install-release.sh 的驗收。
# - 執行階段不以 apt-get 安裝任何套件：Python 直接使用官方 python slim 映像（已含 ca-certificates、
#   tzdata、openssl），Node 只從官方 node 映像複製執行檔。
# - 以非 root 帳號（node，uid 1000）執行；對內服務也走 HTTPS（憑證由 install-release.sh 產生、
#   compose.yaml 唯讀掛載到 /app/tls）。
FROM node:24.22.3-bookworm-slim@sha256:dc26ae92c9fb15cf6b1d63e20f0944b2efe0f115b20e00be48fb23fceb061c54 AS build
WORKDIR /app/dashboard
COPY dashboard/package*.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY dashboard/ ./
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm run build -- --webpack && npm prune --omit=dev --ignore-scripts

FROM python:3.11.18-slim-bookworm@sha256:a83ba18aef0f865b1a4a611c2cf460fe446f2795673bbb9fe43be570439e3b39
COPY --from=build /usr/local/bin/node /usr/local/bin/node
RUN groupadd --gid 1000 node \
    && useradd --uid 1000 --gid node --create-home --shell /usr/sbin/nologin node
COPY deploy/quick/requirements.lock.txt /tmp/quick-requirements.txt
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r /tmp/quick-requirements.txt
WORKDIR /app
COPY backend/ backend/
COPY docx_template/ docx_template/
COPY --from=build /app/dashboard/ dashboard/
COPY deploy/quick/server.cjs dashboard/quick-server.cjs
COPY deploy/quick/bootstrap.cjs dashboard/quick-bootstrap.cjs
COPY release-manifest.json /app/release-manifest.json
RUN mkdir -p /app/data /app/dashboard/data /app/歷年處置報告_依事件 /app/tls \
    && chown -R node:node /app/data /app/dashboard/data /app/歷年處置報告_依事件
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PYTHON=/opt/venv/bin/python PYTHONDONTWRITEBYTECODE=1 TZ=Asia/Taipei \
    NODE_EXTRA_CA_CERTS=/app/tls/upstream.crt
USER node
WORKDIR /app/dashboard
HEALTHCHECK --interval=20s --timeout=5s --start-period=30s \
    CMD ["node", "-e", "fetch('https://localhost:3000/api/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"]
CMD ["node", "quick-server.cjs"]
