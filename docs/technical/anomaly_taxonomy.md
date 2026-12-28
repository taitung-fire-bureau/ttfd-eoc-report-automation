# 異常分類與嚴重度對應規範（Anomaly Taxonomy）

> 流程圖：`docs/architecture/exception_handling.md`
> 本文件說明異常碼 → **4 大類分類** + **4 級嚴重度行為** 的對應規則。
> 程式進入點：`backend/isa/primitives.create_error` 內 `ERROR_CLASS_MAP`、`should_trigger_hard_gate`。

---

## 1. 設計要求

| 編號 | 要求 |
|---|---|
| 1 | 異常應分為 **A 來源 / B 資料 / C 流程 / D 輸出** 四大類，方便修復人員快速定位 |
| 2 | severity **P1/P2/P3/P4 各對應不同行為**（P1 禁止生成、P2 需人工確認、P3 標記繼續、P4 僅記錄） |

---

## 2. 4 大類分類定義（A / B / C / D）

| 分類 | 名稱 | 範疇 | 修復人員 | 排查起點 |
|---|---|---|---|---|
| **A** | 來源異常 Source | 上游資料來源（API、看板、爬蟲）取不到、結構變了 | 資料工程 / 維運 | 來源系統健康狀態、Endpoint 變更 |
| **B** | 資料異常 Data | 取得資料本身內容不合理（時間倒置、超物理極限） | 資料工程 / 領域專家 | 該筆 evidence content、sensor 狀態 |
| **C** | 流程異常 Process | Agent 內部執行（推論、計算、外部呼叫）超時或失敗 | 平台 / SRE | Ollama 健康、Agent timeout 設定 |
| **D** | 輸出異常 Output | 生成內容或對外文字違反規則（禁用詞、STT 錯字、格式不符） | NLP / 業務 SME | 規則庫、Format Gate、Agent B 分數 |

**目的**：人工介入時，操作員看到 `class_` 就知道該找誰。

---

## 3. E001–E017 對應表

| 代碼 | 名稱 | class_ | 預設 severity | Hard Gate | 觸發來源 |
|---|---|:-:|:-:|:-:|---|
| E001 | 資料來源連線失敗 | A | P1（雨量）/ P2（次要 API）；**A1 氣象備援命中時降 P3** | ✅ / ✅ / ❌（降 P3 時） | A1, A2 重試 3 次後。A1 若成功切到歷史觀測庫備援，本碼降為 P3 記錄不阻擋，另發 E012 |
| E002 | 欄位格式錯誤 / 結構改變 | A | P2 | ✅ | A1, A2, A3（evidence_id / sha256 格式驗證） |
| E003 | 時間排序異常 obs > col | B | P2 | ✅ | A1, A2, A3 |
| E004 | Agent 推論逾時 | C | P3 | ❌ | A5 / Agent B（> 60 秒）|
| E005 | 物理極限違反 / Sliding Window 斜率 | B | P1 | ✅ | A1, A3 |
| E006 | 規則庫違規 | D | P2（禁用詞）/ P3（STT 錯字） | ✅ / ❌ | A3 `_check_rules_violations` |
| **E007** | **Schema Drift** | A | P2（critical path 缺漏）/ P3（optional 缺漏） | ✅ / ❌ | A1, A2 — `backend/services/schema_drift.detect_schema_drift` 在 fetch 後比對期望 schema |
| **E008** | **雙來源數值衝突（source_conflict）** | B | P2（需人工確認；撤離/收容/傷亡/受災戶等高敏感主題 `requires_human_review=True`） | ❌（記錄＋A6 攤開，不中斷產報——正文已兩數並陳） | `board_export._dual_source` / `_make_conflict`（結構表 vs 承辦自由文字）；落帳 `run_alarms(alarm_type='source_conflict')`，detail 存雙值+系統建議+理由 JSON |

| **E009** | **跨報累計欄位倒退（X1）** | B | P2 | ✅ | A3 — `backend/services/cross_report_checks.check_cumulative_regression`：本報累計快照與**帳本裡已核准的前一報**的 `cumulative` 比對，嚴格 `<` 即命中。查無合格基準時記 `no_approved_baseline` skip。累計撤離倒退為確定矛盾；死亡/受傷/失蹤/傷亡合計標「待複核」。案件數不是累計欄位，不檢查 |
| **E010** | **跨報觀測時間倒流（X2）** | B | P2 | ✅ | A3 — `cross_report_checks.check_report_time_regression`：本報最晚觀測時間早於**帳本裡已核准的前一報**的 `report_observation_time` 即命中；支援 ISO、民國與西元格式，無法解析時 skip |
| **E011** | **來源降級：主來源與備援皆不可用（source_degradation）** | A | P2 | ❌（不中斷產報——保留全 0 骨架並輸出承辦補填警示，不造假來源） | `pipeline_board_enrich._apply_equipment_dispatch_fallback` 在看板缺漏/無效/逾時/失效且 EMIC 亦無有效資料時寫 `state.source_degradations`；`run_pipeline._record_source_alarms_if_enabled` → `run_alarms(alarm_type='source_degradation')`，detail 存 item/trigger/status/warning JSON。**氣象**：`a1_cwa_agent._collect_dataset` 在 CWA 失敗且備援**過期**（`status=fallback_stale`）或**無備援**（`status=no_source_available`）時同樣寫 `source_degradations`；⚠ 氣象這兩種情境**會**觸發 Hard Gate（E001 維持 P1/P2），與出動人車的不中斷語意不同 |
| **E012** | **來源降級：已自動切換備援（source_fallback）** | A | P3 | ❌（記錄不阻擋——備援命中代表報告仍可正常產出） | `a1_cwa_agent._collect_dataset` 在 CWA 即時失敗、且歷史觀測庫備援在新鮮度門檻內時，寫 `state.source_degradations`（`status=fallback_used`）；`report_store._extract_alarms` → `run_alarms(alarm_type='source_fallback')`，detail 存 item/trigger/status/source_system/observation_time/age_minutes JSON。與 E011 分碼的理由：「切到備援報告照出」與「主備皆失效只能轉人工」是兩種營運事件，同碼會讓稽核無法直接計數自動切換次數 |

| **E013** | **邏輯自洽違規（logic_constraints）** | B | 依 LC 條目（LC001/LC002/LC005＝P1；LC003/LC004/LC006/LC007/LC010＝P2；LC008＝P3），YAML 可調 | P1/P2 ✅ / P3 ❌ | A3 — `backend/services/logic_checks.run_logic_checks`：非法負值（LC006）、雨量時距矛盾（LC003）、合計≠分項（LC007）、累計<實際（LC010）、關鍵欄位缺漏（LC008）、開設級別跳階（LC004）。規則定義在 `agent_rules.yaml:logic_constraints`。缺基準資料的 LC001/LC002/LC005 一律 `skip` 並記理由 |
| **E014** | **已知範本／單位用語錯誤（R-TEMPLATE-TYPO）** | D | P3 | ❌（標記不擋——屬承辦人長年沿用的既有文字，擋下會讓產報停擺） | A3 — `logic_checks._check_template_terms`（LC009）：詞表與 Format Gate 共用 `format_rules` 的 `units`／`template_phrases` |
| **E015** | **AI 品質提示不可用（ai_quality）** | C | P3 | ❌（**絕不阻擋**——AI 無法使用時流程仍可進行，固定規則照常執行） | Agent B — `backend/services/ai_quality.build_unavailable_error`：judge LLM（Gemini＋Ollama）全掛時發出。scorecard 改出「未評分卡」（`ai_quality_status=AI_QUALITY_UNAVAILABLE`、`overall_weighted_score=None`、`verdict=NOT_ASSESSED`），落 `run_alarms(alarm_type='ai_quality_unavailable')`，**與 `agent_b_fail`(P2) 分開記**——「AI 連不上」與「品質不合格」是兩種不同情況 |

| **E016** | **草稿業務數值缺少精確來源座標（value_provenance）** | B | P2 | ✅；路徑乙可產草稿供檢視，但 `publicationAllowed=false`，A6 UI/API/ledger 均拒絕核准 | value_source_gate — `backend/services/value_provenance.run_value_source_check`：行政白名單後，只以 report `line/start/end`（表格另有 row/column）命中 source `system/locator/table.field/row-id`；同值集合與 `{origin:state}` 不算來源。`no_data_placeholder` 與 `not_checked` 同樣阻擋；人工備註不能 override，須回來源訂正後重產。 |
| **E017** | **AI 開場白複述無來源數字** | D | P3 | ❌（**已自動修復**——該段開場白已丟棄並退回程式版官話，報告內容不受影響；保留代碼供稽核統計發生次數） | A5 — `value_provenance.check_narrative_numbers`：全系統只有 A5 開場白與 Agent B judge 會呼叫 LLM，而只有開場白會進正文。**檢核不過就退回程式版本**，不修補 AI 的句子 |

**程式錨點**：`backend/isa/primitives.py:ERROR_CLASS_MAP` 為唯一真實映射來源。
**五道檢核的權責邊界**：見 `docs/technical/fixed_rules_vs_ai_hints.md`（四道固定規則不依賴 AI，一道為 AI 品質提示）。
**E007 schema 註冊表**：`backend/services/schema_drift.SCHEMA_REGISTRY` —
目前內建 `CWA_Rainfall_O-A0002-001`、`CWA_Weather_O-A0001-001`、`TTFD_Fire_Board` 三組。

---

## 4. severity P1–P4 對應行為

| 等級 | 行為 | 程式實作 | 操作員可見性 |
|:-:|---|---|---|
| **P1** | **禁止生成**：流程必須暫停，無法只靠人工確認解鎖；通常需要備援 SOP（離線 Word + 衛星傳真） | `should_trigger_hard_gate=True` + 期望操作員在 A6 選「無法排除」進入手動 SOP | 紅色高亮、預設展開 |
| **P2** | **需人工確認**：流程暫停，但操作員在 A6 確認資料/狀況後可解鎖繼續 | `should_trigger_hard_gate=True` + 操作員在 A6 解鎖 | 橙色高亮 |
| **P3** | **標記繼續**：不阻擋流程，但在生成的報告章節加警語（「本欄資料來源延遲，請以後續更新為準」） | 不觸發 hard gate，加入 `active_errors`，A5 prompt 帶入提示 | 黃色標籤、可摺疊 |
| **P4** | **僅記錄**：不影響流程也不出現在報告內，純供事後稽核分析 | 不觸發 hard gate，僅入 `active_errors` log | 不在 A6 預設展開，隱藏在「全部異常」分頁 |

P1 與 P2 目前走相同的中斷與人工解鎖流程（`should_trigger_hard_gate` 的條件為 `severity in ("P1","P2") and not resolved`）。
首頁產報路徑不中斷流程，改以 `publicationAllowed=false` 禁止核准與發布。

---

## 5. 跨類別觸發範例

實際 raw_evidence 一筆可能同時觸發多類異常，這是設計允許的：

```python
# 一筆有問題的 evidence
{
  "evidence_id": "ID-FORMAT-BAD",      # E002 / A 類 / P2
  "observation_time": "2026-05-14T15:00:00+08:00",
  "collection_time": "2026-05-14T10:00:00+08:00",   # E003 / B 類 / P2（時間倒置）
  "content": {"rainfall_10min": 350},   # E005 / B 類 / P1（超物理極限）
}
```

A3 會逐筆呼叫 `_audit_single_evidence`，回傳 3 個 ActiveError，分別帶 class_=A、B、B。Hard Gate 一次觸發，但操作員看 class_ 就能分頭請維運（A）和領域 SME（B）排查。

---

## 6. 與其他文件職責切分

| 文件 | 職責 |
|---|---|
| **本檔** | E 碼 ↔ 4 大類 ↔ severity 行為**對應規則**（rule of correspondence） |
| `docs/architecture/exception_handling.md` | Hard Gate **流程圖**與備援 SOP 步驟 |
| `backend/isa/primitives.py` | 程式唯一真實映射（`ERROR_CLASS_MAP`） |
| `backend/graph/state.py` | `ActiveError` TypedDict 結構 |

**修改原則**：

- 新增 E 碼必須**同時**改 `ERROR_CLASS_MAP`、本檔表 3、`exception_handling.md` 三處
- severity 行為變更（如 P2 真正分流出獨立行為）必須改本檔表 4 並補測試
