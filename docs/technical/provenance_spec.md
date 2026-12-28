# 資料來源描述與匯出規格

## 1. 適用範圍

本規格定義階段 1 的 Evidence 來源描述、流程傳遞、DOCX 旁掛匯出、帳本摘要與舊資料相容策略。
數值級 `value_provenance`、草稿數值檢核與 E011 不在本階段範圍。

## 2. SourceDescriptor 九欄

| 欄位 | 型別 | 說明 |
|---|---|---|
| `source_system` | enum | `CWA_API`、`TTFD_BOARD_DB`、`TTFD_BOARD_TSV`、`TTFD_BOARD_WEB`、`EMIC_A3`、`WEATHER_STORE`、`MANUAL`、`DIFF_LOG` |
| `source_mode` | enum | `primary`、`fallback`、`manual` |
| `source_locator` | string | 原始 API、資料表、檔案或人工輸入介面 |
| `source_field` | string | 原始欄位名稱 |
| `source_record_id` | string | 原始列、測站或通報的識別碼 |
| `observation_time` | datetime | 資料觀測或通報時間 |
| `fetched_at` | datetime | 系統實際取得時間 |
| `fallback_reason` | string/null | 備援原因；`source_mode=fallback` 時必須為非空字串 |
| `workflow_run_id` | string | 本次 workflow run；預設空字串以相容舊呼叫端 |

`to_dict()` 會輸出固定九欄，並把兩個 datetime 轉為 ISO 8601。`from_dict()` 與其對稱，
會把 ISO 字串還原為 datetime；輸入不是物件、欄位不完整或驗證失敗時記 warning 並回 `None`，
不讓壞來源資料阻斷舊報次。

## 3. 傳遞方式

1. A1、A2 與 dashboard payload 把九欄描述寫進 `EvidenceMetadata.source`。
2. A4 `evidence_chunks` 原樣保留 `source`；舊 evidence 沒有此鍵時 chunk 可帶 `None`，下游均以可選欄位處理。
3. A5 的 `draft_report.sources[]` 維持既有 `evidence_id/source_path/summary`，另加可選的 `source`。
4. composer 的 `_split_evidence()` 以內部 `_evidence_source` 鍵保留來源，不渲染該鍵。
5. `compose_markdown_with_sources()` 回傳 `(markdown, sources)`；原 `compose_markdown()` 仍只回字串，
   保持所有舊呼叫端相容。`sources` 為有效且去重後的九欄描述。

來源永遠不寫入 Markdown 正文，`clean_evidence_codes()` 行為不變，因此報告可見文字不受影響。

## 4. 生產 dashboard `_source`

`dashboard/pages/api/data.js` 在雨量、風速與災情項目新增 `_source`：

- 雨量／風速：`label` 分別為 `[CWA API] rainfall`／`[CWA API] wind`，`obsTime` 取 CWA
  `Station.ObsTime.DateTime`，`fetchedAt` 取本次實際抓取時間，`endpoint` 不含 API 金鑰。
- 災情：每筆依 DB、TSV 快照或網頁爬蟲標示；DB 為 primary，TSV／web 標成 fallback，並帶實際橋接或來源端點。
- `DataSchemas` 明列 `_source`，避免 Zod 驗證成功後把新增欄位剝除。

## 5. DOCX 與 JSON 匯出

`render_markdown_to_docx(md, out_path, template_path=None, *, workflow_run_id=None, sources=None)`：

- `doc.core_properties.comments` 寫入 `workflow_run_id`、`sources_digest`、`source_count`。
- digest 為來源陣列 canonical JSON（UTF-8、鍵排序、緊湊分隔）經既有 `compute_sha256()` 計算。
- `<out_path>.sources.json` 寫入完整九欄來源清單。
- 寫檔前只對 `fallback_reason` 執行 `redact_text(..., PrivacyLevel.L2_INTERNAL)`。
- 文件屬性與旁掛檔不參與正文、表格、樣式或編號渲染。

`board_replay_generate`、`board_query`、`golden_pipeline_report` 與 dashboard `/api/report-docx`
均傳入可取得的 workflow run id 與 sources。

## 6. Audit ledger

採方案 (a)：把來源摘要寫入 `run_steps.payload`，不新增 `evidence_sources` 表。摘要包含來源筆數、
各 `source_system`／`source_mode` 計數與完整來源清單 digest。理由是現有 schema 已能承載流程 metadata，
可避免舊 SQLite schema 遷移與查詢回歸；完整九欄仍由 `.sources.json` 負責。

只有 `EOC_RUN_LEDGER=on` 時才寫。LangGraph runtime、dashboard `run_pipeline` 與 board replay
均沿用既有旗標；帳本失效仍採 warning 後繼續產報。

## 7. 舊資料相容

- `EvidenceRecord.source`、chunk source、citation source、`report_sources` 皆可缺省。
- 舊 session JSON 與 checkpoint 不含 source 時不需 migration，匯出為空來源陣列。
- checkpoint 內已有九欄來源時，SQLite 序列化／恢復保持欄名與字串一致。
- 壞來源由 `SourceDescriptor.from_dict()` 降級略過，不影響 A3、A4、Format Gate、A5、composer 或匯出。

