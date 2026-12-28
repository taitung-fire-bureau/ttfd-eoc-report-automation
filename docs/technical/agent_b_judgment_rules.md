# Agent B 草稿品質評分規則

> 程式：`backend/agents/agent_b_scorer.py`

## 一、角色定位

Agent B 對 A5 產出的報告草稿做四個維度的評分，結果供承辦人審核時參考。
**評分通過不等於核可**：報告一律要經 A6 人工簽核，才可能成為正式發布版本。

流程位置：

```
A5（草稿生成）→ 數值來源檢核 → Agent B（評分）→ A6 人工簽核
                                    └─ 未通過且重寫未滿 3 次 → 退回 A5 重寫
```

## 二、四個評分維度

| 維度 | 英文代號 | 權重 | 評估內容 |
|------|---------|------|---------|
| 數據準確度 | `faithfulness` | 40% | 報告中引用的數字是否與原始 Evidence 一致 |
| 資料覆蓋完整度 | `context_recall` | 25% | 原始 Evidence 中的重要資訊是否都被報告涵蓋 |
| 語氣符合度 | `answer_relevancy` | 20% | 報告是否切題、使用正式公文語氣 |
| 邏輯連貫性 | `coherence` | 15% | 報告前後敘述是否一致、數據趨勢是否矛盾 |

權重的考量：

- `faithfulness` 最高：政府公文不容許數據錯誤，一筆錯誤即損害公信力。
- `context_recall` 次之：漏報災情可能影響決策（例如漏報停電或撤離）。
- `answer_relevancy` 居中：語氣不當可調整，但影響報告正式性。
- `coherence` 最低：邏輯問題通常伴隨其他維度的問題，獨立發生的機率較低。

> 權重與門檻都是**建議值**。採用單位應以自己的歷史報告驗證，並經業務主管同意後再定案。

## 三、通過條件

報告必須**同時**滿足以下兩個條件才算通過：

- 條件 A：加權平均分數 ≥ 0.85
- 條件 B：每個維度的分數都 ≥ 各自的單項門檻

| 維度 | 單項門檻 | 設計理由 |
|------|---------|---------|
| `faithfulness` | ≥ 0.70 | 最嚴格：數據準確度是報告核心，低於此值表示有明顯錯誤 |
| `context_recall` | ≥ 0.65 | 次嚴格：避免大幅漏報災情 |
| `answer_relevancy` | ≥ 0.60 | 語氣問題可透過重寫改善 |
| `coherence` | ≥ 0.60 | 邏輯矛盾通常在重寫時一併修正 |

設單項門檻是為了避免平均分數掩蓋單一維度的明顯缺陷。

判斷範例：

```
範例 1：通過
  faithfulness=0.92, context_recall=0.88, answer_relevancy=0.90, coherence=0.87
  加權平均 = 0.92×0.40 + 0.88×0.25 + 0.90×0.20 + 0.87×0.15 = 0.8985
  加權平均 ≥ 0.85，且所有維度都達單項門檻 → 通過

範例 2：兩個條件都不過
  faithfulness=0.60, context_recall=0.95, answer_relevancy=0.95, coherence=0.95
  加權平均 = 0.60×0.40 + 0.95×0.25 + 0.95×0.20 + 0.95×0.15 = 0.8100
  加權平均 < 0.85，且 faithfulness 低於 0.70 → 不通過

範例 3：加權平均過關，但單項不過
  faithfulness=0.68, context_recall=0.99, answer_relevancy=0.95, coherence=0.96
  加權平均 = 0.68×0.40 + 0.99×0.25 + 0.95×0.20 + 0.96×0.15 = 0.8535
  加權平均 ≥ 0.85，但 faithfulness 低於 0.70 → 不通過
```

### 禁用詞扣分

規則庫每命中一個禁用詞，`answer_relevancy` 扣 0.15。這是固定規則的扣分，不是 AI 的判斷，
scorecard 會把 AI 原始分數與扣分額分開記錄。

## 四、路由決策

| 評分結果 | 下一步 |
|---|---|
| 通過 | 進入 A6 人工簽核 |
| 不通過，且已重寫次數 < 3 | 退回 A5 重寫，並附上改善指引 |
| 不通過，且已重寫次數 ≥ 3 | 不再重寫，進入 A6 並標示需人工介入 |
| 不通過，且分數比先前最佳的一輪更低 | 停止重寫，進入 A6 並標示需人工介入 |
| 評分期間發現評分標準與本次流程開始時不同 | 不以新標準放行，進入 A6 並標示需人工介入 |
| AI 無法使用 | 產生「未評分」的 scorecard（`verdict=NOT_ASSESSED`），進入 A6 |

上表是 `backend/graph/workflow.py` 的規則。首頁產報路徑（`backend/scripts/run_pipeline.py`）的自動重寫由
`backend/services/bounded_rewrite.py` 處理：最多重寫 2 次；數值檢核不允許發布，或仍有未排除的 P1／P2 異常時不重寫，
須先訂正來源。

### 改善指引

退回 A5 時，`agent_feedback` 依序列出：

- 命中的禁用詞與原因
- 未達單項門檻的維度，附分數與門檻
- 其他低於 0.75 的維度，提醒確認內容有對應的原始資料

## 五、評分工具

四個維度各呼叫一次語言模型，要求只回傳 0 到 1 之間的單一數字。

| 設定 | 環境變數 | 說明 |
|---|---|---|
| 供應商 | `AGENT_B_LLM_PROVIDER` | 預設 `ollama`（本地模型），可設為 `gemini` |
| 本地模型 | `AGENT_B_OLLAMA_MODEL` | 未設時使用 `OLLAMA_MODEL` |

- 設為 `gemini` 但呼叫失敗時，自動改用本地 Ollama；兩者都失敗才視為 AI 無法使用。
- 評分的供應商與 A5 產文的 `LLM_PROVIDER` 分開設定，避免更換產文模型時連帶換掉評分標準。
- 評分使用完整報告正文，不截斷。正文與證據超過單次容量時，本次視為未完成評分，不以部分內容給分。
- 回傳內容不是單一數字時視為無效，不從說明文字中擷取數字。

## 六、Scorecard 輸出格式

```python
{
    "faithfulness":           0.92,
    "context_recall":         0.88,
    "answer_relevancy":       0.90,    # 扣除禁用詞後的分數，門檻判定用這個
    "answer_relevancy_llm":   0.90,    # AI 原始分數
    "rule_violation_penalty": 0.0,     # 禁用詞扣分額
    "coherence":              0.87,
    "overall_weighted_score": 0.8985,
    "passing_threshold":      0.85,
    "per_dim_thresholds":     {"faithfulness": 0.70, ...},
    "per_dim_failures":       {},      # 空 = 單項門檻全數通過
    "rule_violations":        [],      # 命中的禁用詞
    "redo_flag":              False,
    "failed_reasons":         [],
    "agent_feedback":         "...",
    "verdict":                "PASS",
}
```

另記錄評分標準指紋、歷次分數，以及實際使用的供應商與模型。完整欄位以程式為準。

AI 無法使用時，分數為 `None`，不以 0 代替；禁用詞檢查照常執行。

## 七、程式碼對應位置

| 參數 | 檔案 | 名稱 |
|------|---------|---------|
| 權重 | `backend/agents/agent_b_scorer.py` | `WEIGHTS` |
| 總分門檻 | 同上 | `PASSING_THRESHOLD` |
| 單項門檻 | 同上 | `PER_DIM_THRESHOLDS` |
| 禁用詞扣分 | 同上 | `RULE_VIOLATION_PENALTY` |
| 評分後的路由 | `backend/graph/workflow.py` | `route_after_agent_b` |

調整權重或門檻時，請同步更新本文件並執行測試。

## 八、整個產報流程的門檻

0.85 只是 Agent B 的加權總分門檻。產報流程的其他節點各有自己的門檻，彼此獨立。

### 8.1 流程圖

```mermaid
flowchart TB
  START([新報觸發]) --> A1[A1 氣象資料採集]
  START --> A2[A2 災情看板採集]
  A1 --> A3[A3 異常審核]
  A2 --> A3
  A3 --> A3G{有未排除的<br/>P1/P2 異常?}
  A3G -->|是| HG[Hard Gate<br/>人工確認]
  A3G -->|否| A4[A4 差異與降級處理]
  HG -->|核准| A4
  HG -->|拒絕| END_REJ([結束])
  A4 --> FG{Format Gate<br/>格式與禁用詞}
  FG -->|不通過| HG
  FG -->|通過| A5[A5 草稿]
  A5 --> VS[數值來源檢核]
  VS --> AB{Agent B 評分<br/>總分與單項門檻}
  AB -->|不過，重寫未滿 3 次| A5
  AB -->|通過，或需人工介入| A6[A6 人工簽核]
  A6 --> END_OK([結束])
```

此圖是 `backend/graph/workflow.py` 的完整流程。各操作入口實際執行的範圍見
[`20260830_pipeline_paths_map.md`](./20260830_pipeline_paths_map.md)。

### 8.2 門檻清單

**固定規則**

| 模組 | 條件 | 數值 | 結果 |
|---|---|---|---|
| A3 | 雨量上升速率 | > 50 mm/hr | E005（P1），觸發 Hard Gate |
| A3 | 有未排除的 P1 或 P2 異常 | — | 觸發 Hard Gate |
| Format Gate | 阻擋類格式規則或禁用詞命中 | — | 觸發 Hard Gate |
| 降級處理 | 關鍵欄位缺漏，且報次 > 3 | — | 記入降級報告的 `reject_reasons` |
| 降級處理 | 關鍵欄位缺漏，且報次 ≤ 3 | — | 視為早期報，只記入 `field_notes` |

**評分門檻**

| 模組 | 條件 | 數值 |
|---|---|---|
| Agent B | 加權總分 | ≥ 0.85 |
| Agent B | 各維度單項 | 0.70／0.65／0.60／0.60 |
| Agent B | 重寫次數上限 | 3 |

**排程與結報建議**（只提供建議，不影響單一報告的產製）

| 條件 | 數值 | 程式常數（`backend/services/report_scheduler.py`） |
|---|---|---|
| 一級／二級開設的產報間隔 | 3 小時／6 小時 | `DEFAULT_INTERVAL_HOURS` |
| 無新增差異 | ≥ 12 小時 | `NO_CHANGE_HOURS_FOR_TERMINATION` |
| 雨量下行 | ≥ 6 小時 | `RAINFALL_DECLINE_HOURS` |
| 撤離人數下降 | ≥ 50% | `EVACUATION_DECLINE_RATIO` |
| 建議結報的信心值 | ≥ 0.5 | 詳見 [`auto_generation_policy.md`](./auto_generation_policy.md) |

### 8.3 各類門檻不可互換

| 性質 | 範例 | 說明 |
|---|---|---|
| 絕對量 | 雨量 50 mm/hr、重寫 3 次 | 物理或營運常數，與評分無關 |
| 比率 | 總分 0.85、單項 0.70 | 適用 0.0–1.0 的評分 |
| 信號加總 | 結報信心值 0.5 | 需要兩個以上獨立證據 |
| 二元 | 禁用詞是否命中 | 沒有連續性 |

三層把關彼此獨立：固定規則、單項門檻、加權總分。任何一層未通過，不會因為另一層分數高而放行。

## 九、相關文件

- 異常代碼與嚴重度：[`anomaly_taxonomy.md`](./anomaly_taxonomy.md)
- 固定規則與 AI 提示的分工：[`fixed_rules_vs_ai_hints.md`](./fixed_rules_vs_ai_hints.md)
- 人工核可與發布條件：[`20260830_human_approval_and_audit_chain.md`](./20260830_human_approval_and_audit_chain.md)
