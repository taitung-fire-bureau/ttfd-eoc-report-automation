"""
系統設定（從環境變數讀取，開發時可用 .env）
"""
import os

from dotenv import load_dotenv

load_dotenv()

# 消防局看板
FIRE_DEPT_BOARD_URL = os.getenv(
    "FIRE_DEPT_BOARD_URL",
    "http://localhost:8081/api/disasters"   # mock server 端點
)

# CWA API
CWA_API_TOKEN = os.getenv("CWA_API_TOKEN", "")
CWA_API_BASE  = "https://opendata.cwa.gov.tw/api/v1/rest/datastore"
CWA_RAINFALL_RESOURCE = "O-A0002-001"   # 雨量站
CWA_WEATHER_RESOURCE  = "O-A0001-001"   # 綜合氣象站

# 臺東縣篩選
TARGET_COUNTY = "臺東縣"

# 採集設定
FETCH_MAX_RETRIES    = 3
FETCH_WAIT_SECONDS   = 5
AGENT_TIMEOUT_SEC    = 60   # E004 觸發閾值
EOC_WEATHER_GATE = os.getenv('EOC_WEATHER_GATE', 'board').strip().lower()
EOC_WEATHER_BASELINE_MIN = int(os.getenv('EOC_WEATHER_BASELINE_MIN', '0'))

# A2 看板限流（TODO-C2）— token bucket：每 2 秒一個 token，burst 3
# 正常 3hr/6hr 週期不會碰到；保護 retry burst / 重疊 run / 開發環境暴打
A2_RATE_LIMIT_PER_SEC = float(os.getenv("A2_RATE_LIMIT_PER_SEC", "0.5"))
A2_RATE_LIMIT_BURST   = int(os.getenv("A2_RATE_LIMIT_BURST", "3"))

# SSL 設定（政府網站憑證問題，關閉驗證）
CWA_SSL_VERIFY = False

# 物理極限
RAINFALL_10MIN_LIMIT = 300.0   # mm，超過觸發 E005
DATA_LAG_WARN_MIN    = 15      # 分鐘，超過在報告加警語

# PostgreSQL（audit §3.11：feature flag — 預設關，避免目前 sqlite 模式下走無效路徑）
# 啟用條件：USE_POSTGRES_D_STATE=true 且 psycopg2 已安裝
# 對應 7/31 milestone：Postgres 啟用後改為 true（連 docs/technical/postgres_enablement_checklist.md）
USE_POSTGRES_D_STATE = os.getenv("USE_POSTGRES_D_STATE", "false").lower() in ("1", "true", "yes")
# 連線字串（含帳密）一律由部署環境提供，程式碼不設帶帳密的預設值。
# 空字串時 psycopg2 會改用 libpq 的 PGHOST／PGUSER／PGPASSWORD 等環境變數。
DATABASE_URL = os.getenv("DATABASE_URL", "")

# 向量嵌入
EMBEDDING_MODEL = os.getenv(
    "EMBEDDING_MODEL",
    "paraphrase-multilingual-MiniLM-L12-v2"   # 支援中文，384 維
)
EMBEDDING_DIM = 384

# Ollama LLM（本地）
OLLAMA_BASE_URL    = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_MODEL       = os.getenv("OLLAMA_MODEL", "llama3.2")
OLLAMA_TIMEOUT     = float(os.getenv("OLLAMA_TIMEOUT", "120"))
OLLAMA_MAX_RETRIES = int(os.getenv("OLLAMA_MAX_RETRIES", "3"))
OLLAMA_RETRY_WAIT  = int(os.getenv("OLLAMA_RETRY_WAIT", "0"))    # 測試預設 0 秒，生產建議設 5
OLLAMA_KEEP_ALIVE  = os.getenv("OLLAMA_KEEP_ALIVE", "2h")   # 模型常駐時長，避免閒置卸載後首題冷啟動
