# 數值來源檢核規格（草稿業務數值 ↔ Evidence 強制對應）

> 上游：`docs/technical/provenance_spec.md`（Evidence 九欄來源）

---

## 0. 一句話

**草稿裡的每一個業務數值，在進人工審核前都要同時具有報告精確座標與來源
table／row id／field；缺任一座標即禁止發布，人工備註不能覆寫。**

---

## 1. 七種判定狀態

| 狀態 | 意義 | 阻擋 |
|---|---|:-:|
| `sourced` | 同一報告 token 精確對到來源系統／位置／row id／field | — |
| `derived` | 有公式，且每個輸入都具精確來源座標 | — |
| `manual` | 舊資料相容狀態；正式產報不得用它放行 | **E016 / P2** |
| `admin` | 行政數值（日期／時刻／報次／編號／電話／地址／法規門檻） | — |
| `unsourced` | 以上皆非 | **E016 / P2** |
| `no_data_placeholder` | 查無資料時為維持格式產生的 0；不代表 DB 中為 0 | **E016 / P2** |
| `not_checked` | 檢核本身沒跑起來 | **E016 / P2** |

`derived` 用於合計（本表加總）與換算（蒲福風級）等衍生值，須在輸入來源完整時才能標示。
「查無資料所以填 0」只是維持版面的骨架，必須標 `no_data_placeholder` 並阻擋，不能以推導說明放行。

---

## 2. 兩段式：composer 記錄，checker 判定

```
A5 起草
 ├─ compose_markdown_with_values(state)  ← composer 邊寫邊記 TV-nnnn
 │    每筆：{value, chapter, section, line, start, end, table_id,
 │            row_index, column_index, bookmark, source table/row/field, derivation inputs}
 │
 ├─ 開場白後檢核
 │    LLM 開場白的數字不在追溯裡 → 整段丟掉、退回程式版官話 → E017 / P3
 │
 └─ value_source_gate
      擷取草稿正文每個數字 → 行政白名單 → 只以 line:start:end 精確比對 → VP-nnnn
      對不到 → E016 / P2
```

只採信 composer 自己的紀錄無法發現 AI 開場白額外寫入的數字，因此另外擷取最終草稿文字回頭比對。
AI 開場白的數字不列入追溯紀錄，由檢核步驟找出。

### 2.1 全報告可執行欄位對照

定義以 `backend/services/report_value_contract.py:TABLE_CONTRACTS` 為準；下表是承辦閱讀版。
每個位置另記 Markdown 行與 token 起訖、表格 row/column index、DOCX bookmark。

| 處置報告確切位置 | 報告欄位 | 看板來源 |
|---|---|---|
| 參／一／雨量表 | 雨量(毫米) | `rain#id.quantity`，或即時 CWA observation row 的 `rainfall_24hr/3hr/1hr` |
| 參／二／風速表 | 平均風力、陣風級數 | `wind#id.level` 或 CWA `wind_speed/gust_speed`，以 `beaufort_level()` 換算並記輸入 |
| 參／三／河川水位表 | 警戒值、最高水位 | `river#id.low/height`；列鍵＝河川名稱＋測站名稱 |
| 參／四／地區淹水表 | 淹水、已退、退水中、備註數字 | `floodview#id.over/recovered/recovering/remark`；列鍵＝區域 |
| 參／五／水利設施表 | 影響戶數、已修復、待修復、說明數字 | `water#id.affect/repaired/forrepaire/remark`；列鍵＝單位 |
| 肆／一／應變中心表 | 成立數 | `citycenter#id.level1_city/level2_city/level3_city`；未開設為 16 鄉鎮扣除已開設的推導值 |
| 肆／三／土石流表 | 數量 | `stoneyellow#id.number` 或 `stonered#id.number`；列鍵＝顏色＋鄉鎮＋村里 |
| 肆／四／登山聯繫表 | 六類件次／人數 | `mountcontact#id.adviseout_* / advisein_* / contactouted_* / contactouting_* / contactlocal_* / contactno_*` |
| 肆／五／漁工安置段落 | 船數、人數 | `fisherman#id.total`；統計時間 `dotime` 為行政欄位 |
| 伍／一／撤離表 | 預計、實際、累計撤離 | `evacuation#id.predict/real/total`；列鍵＝鄉鎮＋村里 |
| 伍／一／撤離表 | 地點、時間、收容處所、備註內數字 | `evacuation#id.point/dotime/house/remark` 的同一 row 與文字 offset |
| 伍／二／收容表 | 男、女、合計 | `shelter#id.accept_m/accept_w/accept_total`；列鍵＝鄉鎮＋收容場所 |
| 陸／一／傷亡表 | 死亡、失蹤、受傷、備註內數字 | `casualties#id.death/missing/injured/remark`；列鍵＝鄉鎮 |
| 陸／二／維生管線「電力」列 | 影響、完成、待修復、備註 | `electricity#id.affect/repaired/forrepaire/remark` |
| 陸／二／維生管線「自來水／電信」列 | 固定 0 骨架 | `no_data_placeholder`；目前沒有對應結構列，禁止當作 DB 為 0 |
| 陸／三／交通災情表 | 內容中的每個數字 | `eventdetail#id.content` 與原文字 offset；列鍵＝類別＋來源單位 |
| 柒／逐鄉鎮出動表 | 受困、搶救、送水與八類人車 | `rescue#id` 對應 `trap/victims/water/fire*/rescue*/police*/folk*/army*/other`；海巡人／車由 `other` 分別解析並記衍生規則 |
| 柒／合計列 | 19 欄合計 | 同表 16 鄉鎮列加總並保存全部輸入；看板缺漏時的 0 為 placeholder |
| 壹章七項摘要 | 句中業務數字 | 由伍／陸／柒等結構欄位推導並保存輸入；自由文字則連到 `eventdetail#id.content` |
| 貳章案件／重要訊息 | 內容中的每個數字 | 對應該筆 `eventdetail#id.content` 與文字 offset；案件流水號為行政值 |

捌章沒有業務數值。標題報次、日期、時間、章節序號、電話、地址與法規門檻走行政規則，
但行政白名單只涵蓋命中的 token 區間，不會赦免同一行其他業務值。

---

## 3. 行政數值白名單

規則在 `backend/config/agent_rules.yaml:value_provenance.admin_allowlist`，
讀不到時逐鍵回退 `backend/services/value_provenance._DEFAULT_RULES`。

| 類別 | 例 |
|---|---|
| `roc_date` / `iso_date` / `calendar_month_day` | `113/10/2`、`2026-08-29`、`10月2日` |
| `clock_time` | `15：00`、`13時30分` |
| `report_sequence` | `第21報`、`-15時` |
| `heading_enumerator` / `table_row_index` | `（1）`、`| 1 |` |
| `phone` / `address` | `（089）000000`、`範例路1鄰2號` |
| `page_attachment` | `附件2`、`第3頁` |
| `truncation_note` | `僅列前5大測站，其餘3站略` |
| `regulatory_threshold` | `24小時累積雨量達200毫米以上` |

⚠ **加白名單等於讓一個數字繞過檢核。** 新增前必須確認它真的不是業務數值。

比對方式：以「行」為單位跑白名單，數字的字元區間**落在命中區間內**才放行——
不是整行放行，避免一個日期把同一行的傷亡人數一起赦免。

---

## 4. 資料訂正，不做報告端 override

正式路徑不接受「把這個數字標成正確」的人工補值。合法訂正必須先寫回災情看板來源列，
並由來源系統保存 `table / row id / field / old value / new value / reason / actor / recorded_at`；
之後重新產報，取得新的不可變來源快照。舊 `manualValueEntries` 僅供讀取歷史資料，
只要草稿使用精確座標契約就不參與放行。

---

## 5. 回查路徑

| 位置 | 內容 |
|---|---|
| `state["value_provenance"]` | 逐筆 `VP-nnnn`，含全部候選來源 `matches` |
| `<out>.docx.values.json` | 每筆帶 Markdown token、表格列欄、DOCX bookmark 與 DB table/row id/field |
| DOCX `core_properties.comments` | `value_provenance_digest`、`value_count`、`unsourced_value_count` |
| 帳本 `report_values` 表 | 可用 `provenance_id` / `status` 查詢；CLI `report_history.py --values <run_id>` |
| 帳本 `run_alarms` | `unsourced_value`（查出問題）與 `value_provenance_not_checked`（根本沒查）**分開記** |

⚠ DOCX 屬性欄有 **255 字元上限**。超長時 digest 會被截短，完整值以旁掛 JSON 與帳本為準。

數值帳本、來源快照與檢核結果在正式 `run_pipeline` **無條件寫入**；寫入失敗為 P1 並禁止發布。
一般流程 step/alarm 帳本仍可沿用 `EOC_RUN_LEDGER` 設定。

---

## 6. 阻擋語意

| 位置 | 行為 |
|---|---|
| **路徑乙**（`run_pipeline`） | 草稿可供檢視，但 P1/P2 時 `publicationAllowed=false`；A6 核准按鈕停用 |
| **A6 API** | session 與 DB ledger 雙重檢查；P1/P2 回 409，備註不能 override |
| **人工修改** | 舊座標與快照立即失效；必須回來源訂正並重產，不接受直接核准修改版 |

數值檢核**不使用** `requires_override_reason`：P1/P2 是直接禁止發布，不存在填理由後放行。
該欄只保留給既有 Agent B 品質判決；AI 判 PASS 也不能覆蓋數值檢核。

---

## 7. 已知限制

1. 沒有 DB row id 的歷史資料在回放時會被阻擋；不得自動補成有來源。
2. `workflow_runtime` 的審核流程圖不含本檢核，實際執行本檢核的是首頁產報路徑。
   見 `fixed_rules_vs_ai_hints.md` §6.1。
3. 自由文字中的數字只有在 eventdetail row/field 可精確連結時才通過；摘要數值必須保存
   結構化輸入來源。單純 `{origin: state}` 不算來源。
4. 相同數值沒有豁免：死亡 3 與收容 3 各自使用不同 token 與 DB 座標，其中一筆缺座標
   就只擋那一筆。
5. 本系統對看板 DB 是讀取端，只能指出應訂正的 table／row id／field 並要求重產；
   `old value / new value / reason / actor / recorded_at` 必須由看板寫入端保存。

---

## 8. 相關檔案

| 檔案 | 內容 |
|---|---|
| `backend/services/report_value_contract.py` | 報告表格／列／欄 ↔ 看板 table／row id／field 的可執行契約 |
| `backend/services/value_provenance.py` | 擷取、白名單、精確位置比對、舊資料相容、fail-safe |
| `backend/services/numeric_validation.py` | 當報、表內公式、精確 N-1 跨報檢核與 P1/P2 發布判定 |
| `backend/agents/value_source_gate.py` | 節點本體 |
| `backend/services/report_composer.py` | `ValueTrace` ／ `compose_markdown_with_values()` |
| `backend/agents/a5_drafting_specialist.py` | 開場白數字後檢核 |
| `backend/services/report_renderer.py` | `.values.json` 旁掛 ＋ 屬性長度守門 |
| `backend/services/db.py` | `report_values` 表 |
| `backend/services/report_store.py` | `record_values` ／ `get_values` ／ alarm 分支 |
| `dashboard/pages/api/hitl/review.js` | P1/P2 發布阻擋；備註與修改版不得覆寫數值檢核 |
| `backend/config/agent_rules.yaml` | `value_provenance:` 白名單 |
| `docs/technical/anomaly_taxonomy.md` | E016／E017 |
