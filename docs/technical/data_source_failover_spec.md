# 資料取得主備切換規格（Data Source Failover Spec）

設計原則：主路徑（資料庫介接）與備援路徑（匯出快照、網頁讀取）並行，
並明確定義切換備援的觸發條件（如連線逾時秒數、API 錯誤碼）。

## 一、路徑語意

| 場景 | 主路徑 | 備援路徑 | 切換方式 |
|---|---|---|---|
| **回放/正式產報**（board_replay_generate） | 看板 MySQL 直讀（`load_tables_from_db`，`EOC_BOARD_DB_URL`） | TSV 匯出快照（`load_tables`，`backend/data/board_export/`） | `--fallback-tsv` opt-in 自動切換（`load_tables_with_fallback`） |
| **即時運行**（LangGraph A2） | 看板 HTTP API（`a2_fire_dept_scraper`） | 欄位級降級（`degradation.py` carry-forward）＋Hard Gate 人工 | 連線失敗 → E001/P1 攔停轉人工 |
| **氣象採集**（LangGraph A1／dashboard `/api/data`） | CWA 即時 API（`O-A0002-001` 雨量、`O-A0001-001` 氣象） | 氣象排程歷史觀測庫（`weather_observations` 表） | 重試耗盡後**自動**切換；依新鮮度門檻分「備援／過期備援」兩態（見 §二之二） |

## 二、觸發條件表

| # | 條件 | 現值 | 程式錨點 | 異常碼/嚴重度 | 動作 |
|---|---|---|---|---|---|
| 1 | 看板 DB 連線逾時 | **10 秒** | `board_export.py` `pymysql.connect(connect_timeout=10)` | E001 / P2 | `--fallback-tsv` 時切 TSV＋stderr 警語＋帳本 `source_failover` alarm |
| 2 | 看板 DB 連線錯誤（認證失敗/主機不可達/查詢例外） | 即時 | 同上（pymysql 例外家族） | E001 / P2 | 同上 |
| 3 | 連線字串未設定 | — | `load_tables_from_db` `ValueError` | — | **不切換**（設定錯誤不是 failover，照 raise） |
| 4 | 看板表缺必要欄位（schema 變更） | — | `board_export._require_columns` `KeyError` | E002/E007 | 直接失敗，避免產出空報告；不自動切換 |
| 5 | 看板 HTTP API 失敗 | 逾時 **60 秒**（`AGENT_TIMEOUT_SEC`）× retry **3 次**、間隔 **5 秒**（`FETCH_MAX_RETRIES`/`FETCH_WAIT_SECONDS`） | `a2_fire_dept_scraper` + `primitives.fetch_with_retry` | E001 / P1 | Hard Gate 攔停轉人工 |
| 6 | 欄位值異常（物理極限/時間排序） | E003/E005 閾值 | `anomaly_taxonomy.md` | E003/E005 | **欄位級**降級（`degradation.py` 四層 tier），非連線切換 |

## 二之二、CWA 氣象備援

### 觸發與三態

| # | 條件 | 現值 | 程式錨點 | 異常碼/嚴重度 | 動作 |
|---|---|---|---|---|---|
| 7 | CWA 即時 API 失敗 | 逾時 **60 秒**（`AGENT_TIMEOUT_SEC`）× retry **3 次**、間隔 **5 秒**（`FETCH_MAX_RETRIES`/`FETCH_WAIT_SECONDS`） | `a1_cwa_agent._collect_dataset` + `primitives.fetch_with_retry` | 見下三態 | 查 `weather_fallback.load_fallback()` |
| 7a | ↳ 備援命中且 **≤ 門檻** | 門檻見下 | `weather_fallback.load_fallback` → `status="fallback"` | E001 **降 P3** ＋ **E012 / P3** | 注入 evidence（`source_mode=fallback`）、正文標資料時間、**不觸發 Hard Gate** |
| 7b | ↳ 備援命中但 **> 門檻** | 同上 | → `status="stale"` | E001 維持 P1/P2 ＋ **E011 / P2** | 注入 evidence 但標 `data_freshness=stale`、正文標「（過期備援）」、**Hard Gate 轉人工** |
| 7c | ↳ 無備援（表空／讀取例外／旗標關閉） | — | → `status="unavailable"` | E001 維持 P1/P2 ＋ **E011 / P2** | **不注入任何值、不填推估值**、Hard Gate 轉人工 |

雨量失敗為 P1、風速失敗為 P2（沿用原有嚴重度），兩者皆屬 `should_trigger_hard_gate` 的攔停條件。

### 新鮮度門檻 ⚠ 暫定值，待業務單位核定

| 資料項 | 門檻 | 依據 |
|---|---|---|
| `rainfall` | **180 分鐘** | 一級開設每 3 小時一報；超過一個報次週期的觀測值屬於上一報，不應充當本報資料 |
| `wind` | **180 分鐘** | 同上 |

- 設定位置：`dashboard/lib/sourcePolicyRegistry.json` → `item_fallback_max_age_minutes`
- 環境變數覆寫：`EOC_WEATHER_FALLBACK_MAX_AGE_MIN`（非數字或負數一律忽略，退回 registry 值）
- 查詢介面：`source_policy.fallback_max_age_minutes(item)` / `is_fallback_expired(obs_time, item, now)`
- **與 `item_ttl_minutes`（雨量/風速 10 分）用途不同**：TTL 定義「還算不算即時值」，
  門檻定義「備援老到什麼程度就不准自動採信」。
- **fail-closed**：門檻有登記但觀測時間缺漏或格式壞掉，一律視為過期轉人工，
  不讓來歷不明的舊值冒充本報資料。

> 【待核定】180 分鐘是依報次節奏推導的暫定值，使用單位應自行核定；調整時修改 registry 的設定值即可。

### 備援資料從哪來

`weather_observations` 表由兩處寫入，同去重鍵（`station_id, obs_time, obs_type, source`）自動跳過重複：

1. 排程 `backend/scripts/weather_collect.py`（建議災時每 10 分鐘執行，平時由 `EOC_WEATHER_BASELINE_MIN` 控制最低頻率）
2. A1 即時採集成功時同步寫入（`EOC_WEATHER_DB=on` 或備援開關開啟時）

⚠ 備援涵蓋範圍取決於已累積的觀測。新安裝的環境沒有歷史觀測，須先執行排程或成功採集過，備援才有資料可讀。

### 落帳

| 事件 | alarm_type | code | severity |
|---|---|---|---|
| 已自動切備援 | `source_fallback` | **E012** | P3 |
| 過期備援 | `source_degradation` | E011 | P2 |
| 主備皆不可用 | `source_degradation` | E011 | P2 |

detail 為 `source_degradations` 整筆 JSON，含**切換原因**（`trigger`）、**來源**（`source_system`）、
**資料時間**（`observation_time`／`age_minutes`／`max_age_minutes`）三項稽核要件。
另因 `active_errors` 本身也會落帳，同一次切換會有一筆 `active_error` 列（人類可讀描述）
與一筆結構化列，計數請用 `alarm_type` 而非 `code`：

```sql
-- 自動切備援次數
SELECT COUNT(*) FROM run_alarms WHERE alarm_type = 'source_fallback';
```

### 兩條產報路徑都走同一套判定

- 路徑甲 LangGraph：`a1_cwa_agent._collect_dataset` → `weather_fallback.load_fallback`
- 路徑乙 dashboard：`pages/api/data.js` → spawn `backend/scripts/weather_fallback_query.py` → 同一個 `load_fallback`

Node 端沒有 sqlite driver，故沿用 `board_query.py` 的 spawn 契約；**只有 CWA 失敗這條罕見路徑才 spawn**。
`/api/data` 的兩個 CWA dataset 各自容錯，單一 dataset 失敗**不會回 HTTP 500**；
`dataStatus.a1` 回報 `ok`／`degraded`／`error` 與逐項 `freshness`。

## 三、回切條件

每次 run 都**先試主路徑**：`load_tables_with_fallback` 無狀態、不黏滯（不記憶上次失敗），
主路徑恢復即自動回主。不做健康檢查輪詢——回放產報是批次型工作，per-run 重試已足夠。

## 四、備援資料新鮮度警語

TSV 是**匯出時點快照**，切換後產出的報告內容截至匯出時點：
- stderr 印 `[board_export] 看板 DB 直讀失敗，切換 TSV 備援（<原因>）`
- `EOC_RUN_LEDGER=on` 時每一報寫 `run_alarms(alarm_type='source_failover', code='E001', severity='P2', detail=<原因>)`，
  後台可查切換史：`SELECT * FROM run_alarms WHERE alarm_type='source_failover'`
- `--fallback-tsv` 為 **opt-in**（預設維持直接失敗），避免值班人員沒注意到用了過期資料

## 五、相關測試

```bash
python -m pytest tests/unit/test_board_export.py -q
python -m pytest tests/unit/test_weather_fallback.py tests/unit/test_a1_weather_fallback.py \
  tests/integration/test_cwa_fallback_pipeline.py -q
cd dashboard && npx jest __tests__/cwaSourceBadge.test.js __tests__/cwaWeatherFallback.test.js
```
