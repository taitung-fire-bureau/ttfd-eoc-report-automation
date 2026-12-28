# 資料來源政策 Registry

## 1. 適用範圍與權威順序

本文件定義正式產報與 dashboard 共用的來源優先序，以及「缺漏／無效／逾時／來源失效」四種切換條件。
機器可讀的單一真實來源是 `dashboard/lib/sourcePolicyRegistry.json`；本文件說明其語意，不另維護第二份可執行順序。

政策原則如下：

1. 災情看板正式 DB 是縣內結構化資料主來源。
2. 出動人車在 registry 中以看板 `rescue` 為主；DB 失效先退 TSV，看板該資料項不可用時才以 EMIC A3 臺東縣級合計補「合計」列。
   EMIC A3 只有縣級合計、沒有鄉鎮市明細，因此不作為主來源。
   Google Sheet 人車裝備通報表的優先層由產報流程另外處理，不在 registry 中，見
   [`data_source_strategy.md`](./data_source_strategy.md)。
3. 主來源正常時不呼叫 EMIC。若上游已帶入 EMIC 值供勾稽，報告仍保留看板值。
4. 兩來源不一致時保存雙值與雙方 `SourceDescriptor`，寫入既有 `source_conflicts`／`run_alarms`，並要求 A6 人工複核。
5. CWA 即時 API 重試耗盡後改讀本機保存的歷史觀測，依新鮮度門檻分「備援可用／過期備援」兩態，
   過期與無備援一律轉人工（見 §6）。registry 只列出已有取數程式的候選來源。

## 2. Registry 結構與政策表

每個候選來源包含：

| 欄位 | 說明 |
|---|---|
| `source_system` | `SourceDescriptor.source_system` 的合法值 |
| `source_mode` | `primary` 或 `fallback` |
| `locator` | 表名、API 代號或快照路徑 |
| `runtime_id` | 現有呼叫端使用的相容短名，例如 `db`、`tsv`、`web`、`emic` |
| `label` | dashboard 與警示使用的人類可讀名稱 |

目前政策摘要：

| 資料項 | 候選順序 |
|---|---|
| `rainfall` | CWA `O-A0002-001`（primary）→ 氣象排程歷史觀測庫 `weather_observations`（fallback） |
| `wind` | CWA `O-A0001-001`（primary）→ 氣象排程歷史觀測庫 `weather_observations`（fallback） |
| `board_tables` | 看板 DB（primary）→ 看板 TSV（fallback） |
| `disasters` | 看板 DB（primary）→ 看板 TSV（fallback）→ 看板 web（fallback） |
| `equipment_dispatch` | 看板 DB `rescue`（primary）→ TSV `rescue`（fallback）→ EMIC `ERA2_A3`（fallback） |
| 其他既有看板結構項 | 對應看板 DB 表（primary）→ 同表 TSV（fallback） |

「其他既有看板結構項」包含 `emergency_setup`、`river_levels`、`debris_flow`、
`evacuation_rows`、`shelter_rows`、`casualty_rows`、`climbing_liaison`、
`fisher_relocation`、`flooding`、`water_facility`、`electricity`、
`traffic_incidents` 與 `warning_zone`。完整 locator 以 JSON 為準。

Python 查詢介面位於 `backend/services/source_policy.py`：

- `policy_for(item)`：完整有序 tuple。
- `primary_of(item)`：主來源。
- `fallbacks_of(item)`：備援 tuple。
- `candidate_for(item, source_system=... | runtime_id=...)`：把執行期結果映射回政策候選。

dashboard 對應介面位於 `dashboard/lib/sourcePolicy.js`，直接 import 同一份 JSON；前端沒有另一套手寫順序。

## 3. 四種切換判定

### 3.1 缺漏 `is_missing(value)`

`None`、空字串（含全空白）、空 list、空 dict 為缺漏。數值 `0` 與 `[0]` 是有效的零值，不是缺漏。

### 3.2 無效 `is_invalid(value, item)`

逐資料項讀 `item_rules`：

- 先驗證容器型別，例如出動人車必須是 `list[dict]`、縣級合計必須是 dict。
- 有 `required_fields` 的資料項不得缺必要欄。
- 出動人車 19 個數值欄必須可轉數字、不得小於 0 或大於 1,000,000。
- 雨量上限 300、風速上限 150；這些上限只用於來源有效性判定，不改報告正文。
- 缺漏由 `is_missing` 單獨分類，`is_invalid` 不把空值重複標成無效。

### 3.3 逾時 `is_stale(observation_time, item, now)`

依 JSON 的 `item_ttl_minutes` 判定。雨量／風速沿用 10 分鐘精神，dashboard 災情 180 分鐘，
看板結構資料 360 分鐘（涵蓋二級開設每 6 小時報次節奏），EMIC A3 縣級合計 20 分鐘。
時間字串無法解析時不丟例外，也不在此函式誤判；由缺漏／無效或上游格式檢核處理。

### 3.4 來源失效 `is_source_down(exc_or_status)`

- Python 連線／查詢例外視為來源失效，可走下一候選。
- `ValueError`（尤其缺 `EOC_BOARD_DB_URL`）是設定錯誤，不在 `board_export.load_tables_with_fallback()` 內切 TSV，維持既有 raise 契約。
- HTTP `>=400`、共享狀態碼 `down/error/failed/timeout/unavailable/degraded`、`{ok: false}` 皆為失效。
- dashboard 的 JS helper 讀相同 `source_down_statuses`，不另寫狀態清單。

正式 `pipeline_board_enrich` 為相容既有部署，仍在較外層捕捉缺 URL，嘗試明確的純 TSV 快照路徑；
這不改變 `board_export` 本身「設定錯誤不是自動 failover」的契約。

## 4. 正式接點
正式 dashboard 產報 `backend/scripts/run_pipeline.py` 在 Board enrichment 後即保存實際來源與衝突；
A5 把看板／EMIC 結構化來源合併進 `report_sources` 與草稿機器可讀 `sources`，正文不加任何字。
dashboard 建立 HITL session 時保存完整 draft 物件，因此 A6／歷史頁能顯示 primary／fallback badge。

## 5. EMIC A3 補位與衝突

EMIC 補位的 `SourceDescriptor` 九欄如下：

- `source_system=EMIC_A3`、`source_mode=fallback`
- `source_locator` 為實際 `ERA2_A3.json` URL
- `source_field` 列出實際 A3 欄位
- `source_record_id=ERA2_A3#臺東縣#<rpt_time>`
- `observation_time=rpt_time`、`fetched_at` 為本次抓取時間
- `fallback_reason` 使用 `trigger=missing|invalid|stale|source_down` 的結構化字串
- `workflow_run_id` 沿用本次 pipeline run

每次報告採用或勾稽來源會寫入 `state.source_usage_records`。`EOC_RUN_LEDGER=on` 時，
`run_pipeline` 將每筆完整 descriptor 寫入 `run_steps.payload`；來源衝突則沿用
`report_store.record_state_alarms()` 產生 `alarm_type=source_conflict`、`code=E008`。

看板與已提供的 EMIC 值衝突時：

1. `equipment_dispatch` 原看板明細不變，composer 仍以其產出 16 鄉鎮市矩陣。
2. EMIC 值另存於 `equipment_dispatch_emic_comparison`。
3. `source_conflicts` 保存雙值、雙來源、建議與理由，`requires_human_review=true`。
4. `run_pipeline` 即使 Agent B 通過，仍回 `humanReviewRequired=true` 並把衝突帶入 A6。

兩來源都不可用時不建立假來源：保留全 0 骨架，輸出承辦補填警示，並在
`source_degradations` 記 `no_source_available`；`EOC_RUN_LEDGER=on` 時再由
`run_pipeline._record_source_alarms_if_enabled()` 落 `run_alarms`，
`alarm_type=source_degradation`、`code=E011`（見 `docs/technical/anomaly_taxonomy.md`）。

### 5.1 衝突偵測的適用範圍

主來源正常時不呼叫 EMIC，因此**看板與 EMIC 的衝突不會由系統主動觸發**。
`state.emic_equipment_dispatch_county_total` 只有上游帶入才有值，入口是
`run_pipeline` 的 `payload.emicEquipmentDispatchCountyTotal`（或 `data.` 同名鍵），
目前 dashboard 沒有提供這個值。

`board_export.py` 的「看板結構表 vs 承辦自由文字」衝突則使用相同的 `source_conflicts` 契約，每報都會檢查。

## 6. 備援新鮮度門檻

`item_ttl_minutes` 與 `item_fallback_max_age_minutes` 是**兩把不同的尺**，不要混用：

| 設定 | 問的問題 | 雨量／風速現值 | 查詢介面 |
|---|---|:-:|---|
| `item_ttl_minutes` | 這筆值還算不算「即時」？ | 10 分 | `is_stale(obs_time, item, now)` |
| `item_fallback_max_age_minutes` | 備援老到什麼程度就不准自動採信？ | **180 分** | `is_fallback_expired(obs_time, item, now)` |

備援資料必然比 TTL 舊，因此不能用 10 分鐘的 TTL 判斷備援是否可用。

### 6.1 180 分鐘的依據 ⚠ 暫定值，待業務單位核定

一級開設每 3 小時一報。超過一個報次週期的觀測值屬於**上一報**的資料，
不應充當本報的即時觀測。這是依報次節奏推導的工程暫定值，**尚未經業務單位正式核定**；
核定後只需改 registry 一個數字，程式與測試都不必動。

- 環境變數覆寫：`EOC_WEATHER_FALLBACK_MAX_AGE_MIN`（非數字或負數一律忽略、退回 registry 值，
  避免打錯字就把門檻靜默關掉）
- 功能開關：`EOC_CWA_FALLBACK`，**預設 on**；設 off 時，CWA 失敗直接觸發 Hard Gate

### 6.2 fail-closed

門檻有登記但觀測時間缺漏或格式壞掉時，`is_fallback_expired()` 一律回 `True`（視為過期）。
寧可轉人工，也不讓來歷不明的舊值冒充本報資料。

### 6.3 三態與異常碼

| 狀態 | `source_degradations.status` | 異常碼 | Hard Gate |
|---|---|---|:-:|
| 備援可用（≤ 門檻） | `fallback_used` | E012 / P3 | ❌ |
| 過期備援（> 門檻） | `fallback_stale` | E011 / P2 | ✅ |
| 無備援 | `no_source_available` | E011 / P2 | ✅ |

過期備援仍會注入 evidence，但標 `data_freshness=stale`、正文加「（過期備援）」警語，
且必須經人工確認——**過期備援不得冒充即時資料**。
完整切換條件表見 `docs/technical/data_source_failover_spec.md` §二之二。

## 7. 與既有策略文件的關係

`docs/technical/data_source_strategy.md` 說明 CWA／看板／EMIC 的治理定位與章節責任；本文件與
`dashboard/lib/sourcePolicyRegistry.json` 負責可執行的候選順序與切換條件。兩者若有順序文字差異，以 registry 為準。
