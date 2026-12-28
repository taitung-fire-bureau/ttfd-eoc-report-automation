# 臺東縣 EOC 系統架構索引

> 架構文件以本資料夾為準。

---

## 快速索引

| 文件 | 說明 |
|------|------|
| [pipeline_flow.md](pipeline_flow.md) | Pipeline 主流程圖、Gate 序列、degradation 子流程、橫切關注 |
| [module_dependency.md](module_dependency.md) | 模組分層、依賴規則、服務模組關係、Dashboard 分層 |
| [agent_specs.md](agent_specs.md) | Agent／Gate 職責、輸入輸出、評分維度、Privacy 分級 |
| [state_design.md](state_design.md) | EOCState 欄位定義與 Reducer |
| [exception_handling.md](exception_handling.md) | 異常代碼與 Hard Gate 流程 |
| [agent_b_judgment_rules.md](../technical/agent_b_judgment_rules.md) | Agent B 評分機制 |

---

## 對應程式碼位置

```
backend/
├── scripts/        ← CLI 入口（workflow_start / resume / status / backtest / demo）
├── graph/          ← LangGraph 組裝（workflow + state + checkpointer + runtime_hard_gate）
├── agents/         ← LangGraph 節點（A1-A6 + Agent B + Format Gate）
├── services/       ← 服務層
│   └── privacy/    ← 個資偵測與遮蔽（types/regexes/ner/detector/redact）
├── models/         ← Pydantic schema（evidence + report）
├── isa/            ← 原子積木（primitives）
├── utils/          ← 通用工具（time_utils / hash_utils）
└── config/         ← settings.py + agent_rules.yaml + shared_constants.json
```

跨語言共用：`backend/config/shared_constants.json`（Python 與 JS 兩端共讀：SLA / STATUS_RULES / FIX_ACTION_TYPES）

詳見 [module_dependency.md](module_dependency.md)。

---

## 重要橫切資產（不屬單一 agent，但全局使用）

| 資產 | 用途 |
|---|---|
| `services/ticket_store` | 異常 ticket 修復流程與自動建單 |
| `services/notifier` | email SMTP 與 Slack webhook 通知 |
| `services/report_scheduler` | 應變等級 → 產報頻率與結報建議 |
| `services/rate_limiter` | token bucket（保護 TTFD 端點） |
| `services/schema_drift` | 上游 JSON 結構變動偵測（E007） |
| `services/rules_library` | 禁用詞與 STT 修正規則 |
| `services/degradation` | FIELD_TIERS 分級與欄位降級 |
| `dashboard/lib/kpiAggregator` | 觀測指標（自動放行、FP／FN、MTTR、逾期等） |
| `dashboard/components/ui/` | 共用元件（KpiCard / DataTable / Badge 等） |
| `config/shared_constants.json` | 跨語言常數（SLA / status flow / action types） |
