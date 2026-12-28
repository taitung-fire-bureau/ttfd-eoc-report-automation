# 五道檢核的權責邊界：四道固定規則 ＋ 一道 AI 品質提示

---

## 0. 一句話

**前三道與第五道是固定規則，AI 無法使用時照常執行；第四道才是 AI，只給提示、不負責放行。**

---

## 1. 五道檢核

| # | 關卡 | 由誰執行 | 依賴 AI？ | 阻擋力 | 程式位置 |
|:-:|---|---|:-:|---|---|
| ① | **格式檢查** | Format Gate | ❌ 否 | 阻擋（部分規則只警告） | `backend/agents/format_validation_gate.py` → `backend/services/format_rules.py` |
| ② | **資料異常檢查** | A3 | ❌ 否 | P1/P2 阻擋、P3 標記 | `backend/agents/a3_anomaly_auditor.py` → `backend/services/logic_checks.py` |
| ③ | **跨報累計檢查** | A3 | ❌ 否 | P2 阻擋（有訂正註記時降 P3） | `backend/agents/a3_anomaly_auditor.py` → `backend/services/cross_report_checks.py` |
| ④ | **草稿品質提示** | Agent B | ✅ **是** | **不阻擋**，只提示並轉人工 | `backend/agents/agent_b_scorer.py` → `backend/services/ai_quality.py` |
| ⑤ | **數值來源檢核** | value_source_gate | ❌ 否 | P2（路徑乙仍產草稿，但禁止核准與發布） | `backend/agents/value_source_gate.py` → `backend/services/value_provenance.py` |

拓撲順序（`backend/graph/workflow.py`）：

```
A1/A2 採集 → ② A3 資料異常＋③ 跨報累計 → Hard Gate → A4 → ① Format Gate → A5 草擬
        → ⑤ 數值來源檢核 → ④ Agent B 品質提示 → A6 人工
```

⑤ 是唯一排在 A5 **之後**的固定規則——「草稿裡的每個數字說不說得出從哪裡來」必須等草稿
組出來才驗得了，但仍趕在人工簽名之前。它不呼叫 LLM，所以 AI 全掛時照跑（見 §5）。
詳見 `docs/technical/value_provenance_spec.md`。

**前三道固定規則全部排在 A5（第一個呼叫 LLM 的節點）之前。**
全系統只有兩處呼叫 LLM：A5 的開場白（`a5_drafting_specialist.py`）與 Agent B 的 judge（`agent_b_scorer.py`）。

---

## 2. 第一道：格式檢查

規則資料在 `backend/config/agent_rules.yaml` 的 `format_rules:`，讀取者 `backend/services/format_rules.py`。

| rule_id | 檢查什麼 | 阻擋 |
|---|---|:-:|
| `FMT-EMPTY-INPUT` | 整批 evidence 為空 | ✅ |
| `FMT-REQUIRED` | 必填欄位（含空值政策） | ✅ |
| `FMT-TYPE` | 欄位型別 | ✅ |
| `FMT-ENUM` | `source_type` 白名單 | ✅ |
| `FMT-DATETIME` | 日期時間可解析 ＋ ±24 小時 | ✅ |
| `FMT-SCHEMA` | chunk 結構（重用 `schema_drift`） | ✅ |
| `FMT-FORBIDDEN` | 禁用詞（規則庫） | ✅ |
| `FMT-UNIT` | 單位用語（釐米→毫米） | ⚠ 只警告 |
| `FMT-TEMPLATE` | 已知範本錯字（支援縣市**害**） | ⚠ 只警告 |

### 空值政策

數值 0 是有效值（例如「死亡 0 人」），不視為未填。各種「空」的判定如下：

```yaml
null_policy:
  none_is_missing: true
  empty_string_is_missing: true
  whitespace_only_is_missing: true
  zero_is_missing: false      # ← 0 是有效數值
  false_is_missing: false
  empty_collection_is_missing: true
```

### 為什麼單位與範本用語只警告不擋

這兩類抓的是**承辦人長年沿用的既有文字**。擋下來會讓報告在災害期間產不出來，
因此只標記出來，讓承辦人看見並逐步修正。

⚠ 臺／台正規化**未納入預設**：「台東」在既有文字中極為普遍，開啟會讓每份報告都出現警告。
要啟用時，在 YAML 的 `template_phrases` 加一列即可。

### fail-safe

YAML 缺 `format_rules:` 區段或整份讀不到時，**逐鍵回退**到 `format_rules._DEFAULT_RULES`。
回退後仍會檢查，不會因設定缺漏而放行。

---

## 3. 第二道：資料異常檢查（邏輯自洽）

規則在 `agent_rules.yaml` 的 `logic_constraints:`，每條以 `check:` 與 `params:` 指定檢查方式。

| id | 規則 | 對應需求 | 碼／嚴重度 | 狀態 |
|---|---|---|---|---|
| LC003 | 雨量時距單調性（10min/1hr/3hr/24hr 不可互相矛盾） | 明顯超出合理範圍 | E013 / P2 | ✅ 生效 |
| LC004 | 開設級別不得跳階 | — | E013 / P2 | ✅ 生效 |
| LC006 | 數值欄位不得為負 | 非法負值 | E013 / P2 | ✅ 生效 |
| LC007 | 收容合計 ＝ 收容男 ＋ 收容女 | 總數與分項不一致 | E013 / P2 | ✅ 生效 |
| LC008 | 結構表關鍵欄位缺漏 | 關鍵欄位缺漏 | E013 / **P3** | ✅ 生效 |
| LC009 | 已知範本／單位用語錯誤 | 已知模板錯誤 | **E014** / P3 | ✅ 生效 |
| LC010 | 累計撤離 ≥ 本期實際撤離 | 總數與分項不一致 | E013 / P2 | ✅ 生效 |
| LC001 | 傷亡不超過受影響人數 | 總數與分項不一致 | E013 / P1 | ⏸ **恆 skip** |
| LC002 | 撤離不超過行政區人口 | — | E013 / P1 | ⏸ **恆 skip** |
| LC005 | CWA 與 TTFD 同欄位差距超閾值 | — | E013 / P1 | ⏸ **恆 skip** |

### ⚠ 三條恆 skip 的規則，必須如實說明

LC001／LC002／LC005 需要的基準資料**本系統目前沒有**：

- LC001 需要「受影響人數」欄位——無此資料來源
- LC002 需要行政區總人口基準表——未匯入
- LC005 需要 CWA 與 TTFD 同測站同欄位的**成對**數值——正式路徑未成對取得

三條都已實作（`check: not_supported`），執行時回 `skip` 並在
`state["logic_check_results"]` 留下明確理由，也落 `run_alarms(alarm_type='logic_check_skip')`。
基準資料補齊後把 YAML 的 `check:` 換成真正的檢查函式即可生效。

**對外不得宣稱這三條「有在檢查」。**

### LC008 為什麼是 P3

看板資料常有欄位未填。設成 P2 會讓多數報次都觸發 Hard Gate，因此預設為 P3。嚴重度在 YAML 可調。

### skip 一律帶理由

本模組的核心原則：**每一條規則的 pass / fail / skip 全數寫進 `state["logic_check_results"]`**。
「因為缺輸入所以沒跑」必須是稽核看得見的事，不能靜靜不跑。

---

## 4. 第三道：跨報累計檢查

基本規則為 X1 累計倒退（E009）與 X2 時間倒流（E010），另處理欄位語意邊界與合法情境。

### 只檢查語意上屬於累計值的欄位

`backend/services/cross_report_checks.py` 的三張登錄表：

| 分類 | 欄位 | 行為 |
|---|---|---|
| `cumulative_strict` | `evacuated_cumulative` | 倒退＝確定矛盾 |
| `cumulative_review` | `deaths` / `injuries` / `missing` / `casualty_total` | 倒退→標「待複核，請確認是否上一報誤填」 |
| `snapshot` | `case_count` / `shelter_current` / `road_blocked_current` | **合法下降，永不檢查** |

`case_count`（案件數）是本報當下的案件表列數，結案後就會減少，不是累計欄位，
因此登錄在 `SNAPSHOT_FIELDS`，不做倒退檢查。

### 四種合法情境的明確處理

| 情境 | 判定依據 | 處理 |
|---|---|---|
| **第一報** | `report_seq <= 1` | 整段 skip（`first_report`） |
| **事件切換** | 上一報 `event_key` ≠ 本報 | 整段 skip（`event_switched`）——跨事件累計值本就不連續 |
| **合法歸零** | 本期 0、前期 > 0，且 `emergency_response_level` 含撤除／解除／結束 | 該欄位 skip（`zero_reset_standdown`） |
| **資料訂正** | `state["cross_report_overrides"]` 命中該欄位 | E009 由 P2 **降 P3**（不觸發 Hard Gate），描述引用訂正理由與註記人 |

⚠ 撤除**只豁免「歸零」**，一般下降仍照常檢查——否則「撤除」會變成萬用免死金牌。

### 資料訂正註記的格式

```json
{"field": "evacuated_cumulative", "reason": "上一報誤植多一個 0",
 "actor": "值班承辦", "recorded_at": "2026-08-29T10:00:00+08:00"}
```

由 `run_pipeline` 從 payload 的 `crossReportOverrides` 讀入，或直接放進 state。
**目前沒有前端畫面可填寫這個註記**，只提供後端契約與 payload 通道。

### 訊息五要素

E009 的描述同時包含**欄位、前值、本值、報次、來源**：

> 跨報累計倒退：累計撤離人數（evacuated_cumulative）由第 4 報 80 降為第 5 報 30（來源：board）（累計值理應只增不減）

報次來自 snapshot 的 `report_seq`（A4 寫入），來源是 `board`（看板結構表）或 `evidence`。

### skip 落帳

每次 skip 都產生一筆結構化記錄（`check` / `reason` / `field` / `detail`），
寫入 `state["cross_report_skips"]`，並落 `run_alarms(alarm_type='cross_report_skip', severity='P4')`。

---

## 5. 第四道：AI 品質提示

### 這一道做什麼

Agent B 用 LLM 對草稿打四個維度的分數（數據準確度 40%、資料覆蓋 25%、
語氣符合 20%、邏輯連貫 15%），提醒承辦人哪裡要看。
**它不負責安全放行**——分數低只會轉人工，不會自己攔停或自己放行。

### AI 停擺時會怎樣

| 項目 | 行為 |
|---|---|
| 前三道固定規則 | **照常執行**（它們不呼叫 LLM，且排在 A5 之前） |
| A5 草稿 | 照常產出（`report_composer` 是 deterministic 組裝，LLM 只寫開場白） |
| Agent B scorecard | 產「未評分卡」：分數全 `None`、`ai_quality_status=AI_QUALITY_UNAVAILABLE` |
| 判決 | `NOT_ASSESSED`（**不是 FAIL**） |
| 事件碼 | E015 / **P3**（標記不阻擋，不觸發 Hard Gate） |
| 人工審核 | 照常進入 A6 |
| 禁用詞檢查 | **照常執行並回報**——那是確定性規則，與 AI 死活無關 |

### 為什麼要有 NOT_ASSESSED

「AI 無法使用」與「報告品質不合格」是兩種不同情況，必須分開記錄：

- `NOT_ASSESSED` 落 `run_alarms(alarm_type='ai_quality_unavailable', P3)`
- 品質不合格落 `agent_b_fail`（P2）

⚠ `requires_override_reason` 對 `NOT_ASSESSED` **仍然要求理由**，畫面顯示「AI 評分未執行，請人工確認」。

### 三態

| 狀態 | 意義 |
|---|---|
| `AI_QUALITY_SCORED` | 四維度正常評出分數 |
| `AI_QUALITY_PARTIAL` | 評出分數，但過程退用過備援 provider（Gemini → Ollama） |
| `AI_QUALITY_UNAVAILABLE` | AI 全掛，沒有任何分數 |

### AI 分數與確定性規則的分帳

`answer_relevancy` 由兩部分組成：`LLM 分數 − 0.15 × 禁用詞命中數`。scorecard 同時保留：

- `answer_relevancy_llm` — LLM 原值
- `rule_violation_penalty` — 確定性規則造成的扣分額
- `answer_relevancy` — 扣分後（門檻判定仍用這個）
- `rule_violations` — 命中的禁用詞明細

---

## 6. 已知限制

### 6.1 兩條正式路徑的檢核範圍不同

| | 固定規則 ＋ AI 提示 | 發布阻擋 |
|---|:-:|:-:|
| **路徑乙** `run_pipeline.py`（首頁「執行採集流程」或「產生處置報告」） | ✅ 執行（含精確數值來源與前一報比對） | ✅ 草稿仍可檢視；P1/P2 設 `publicationAllowed=false`，A6 畫面、API 與帳本三層阻擋 |
| **路徑甲** `workflow_runtime.py`（`/api/workflow/start`，審核流程） | ❌ 不執行 | ✅ 以 `interrupt()` 等待人工決定 |

路徑甲使用 `backend/graph/runtime_hard_gate.build_runtime_graph` 建立的審核流程圖，
只處理人工決定，**不含 A3／Format Gate／A5／Agent B**。畫面列出的異常來自
`dashboard/pages/api/logic-check.js`，不是 A3 的結果。

`backend/graph/workflow.py` 的完整流程圖目前只供測試使用。在這張圖裡，`value_source_gate` 會設
`hard_gate_triggered=True`，但 `route_after_agent_b` 不讀這個旗標，因此 E016 不會讓流程停下來。
正式流程的阻擋由路徑乙的 `publicationAllowed` 與審核 API 負責。

### 6.2 第五道數值檢查的範圍

第五道不是檢查「全報是否出現過相同數字」，而是逐一比對位置：報告的 `line/start/end`
（表格另含 row/column）對應到來源的 `system/locator/table.field/row-id`。推導值另存公式與所有輸入；
查無資料而填入的 0 會阻擋。

跨報比對的基準由伺服器端帳本提供：同一事件、第 N-1 報、已核准且檢核通過的版本。
X1／X2 也使用同一套基準（`report_store.get_approved_cross_report_baseline`），不採用前端送來的 `previousDState`。

- 查無合格基準時記為 `no_approved_baseline` skip，並寫入 `run_alarms`。
- 無法辨識事件名稱時不比對，記為 `no_event_key` skip，避免不同事件互相當基準。
- 缺基準時，畫面顯示「當報來源檢核通過；本報未做跨報比對」。
- 本報的累計快照由 `record_cross_report_baseline()` 在產報當下寫入帳本，供下一報比對，不受 `EOC_RUN_LEDGER` 影響。

跨報數值檢核的三條規則：

| 規則 | 情境 | 後果 |
|---|---|---|
| **NV-B001** | 查無合格的前一報基準 | **P3 標示、不阻擋**，`status=missing_baseline` 並列入 `alerts` |
| **NV-X005** | 上一報該欄位有來源資料，本報是 `no_data_placeholder` | **P2 阻擋**，適用所有欄位。報告上印出的 0 其實是未知，與「確實查到是 0」必須分開 |
| **NV-X006** | 基準的該欄位是 placeholder／unsourced／not_checked | **P3 不可比**、不阻擋。不得把未知的 0 當成已知的 0 計算增減 |

以上規則只在路徑乙生效。

### 6.3 路徑乙不中斷產報

路徑乙遇到 P1/P2 異常時仍會跑完並產出草稿，但：

- 回傳 `requiresHumanConfirmation` 與 `humanConfirmationReasons`（P1/P2 異常明細）
- 首頁顯示紅色警示橫幅，逐條列出代碼、嚴重度與說明
- `EOC_RUN_LEDGER=on` 時，`active_errors`、Format Gate 判決、Agent B 判決與兩種 skip 都寫入 `run_alarms`

### 6.4 其他

- 資料訂正註記沒有前端填寫畫面
- LC001／LC002／LC005 恆 skip（缺基準資料，見 §3）
- 臺／台正規化未預設啟用（見 §2）

---

## 7. 相關檔案

| 檔案 | 內容 |
|---|---|
| `backend/services/format_rules.py` | 第一道：格式規則 |
| `backend/services/logic_checks.py` | 第二道：邏輯自洽 |
| `backend/services/cross_report_checks.py` | 第三道：跨報累計 |
| `backend/services/ai_quality.py` | 第四道：AI 品質三態 |
| `backend/services/gate_verdict.py` | 判決枚舉（含 `NOT_ASSESSED`） |
| `backend/config/agent_rules.yaml` | `format_rules:` ／ `logic_constraints:` 規則資料 |
| `docs/technical/anomaly_taxonomy.md` | 事件碼 E001–E017 |
