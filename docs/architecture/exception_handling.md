# 異常代碼與 Hard Gate 流程

> **分類與行為對應**：`docs/technical/anomaly_taxonomy.md`（4 大類 × 4 級嚴重度）

---

## 異常代碼一覽

| 代碼 | 嚴重等級 | 分類 | 觸發條件 | Hard Gate |
|------|---------|------|---------|-----------|
| E001 | P1 | A類來源異常 | 資料來源連線失敗（重試 3 次後）| ✅ 觸發 |
| E002 | P2 | A類來源異常 | 欄位格式錯誤 / 網頁結構改變 | ✅ 觸發 |
| E003 | P2 | B類資料異常 | `observation_time > collection_time` | ✅ 觸發 |
| E004 | P3 | C類流程異常 | Agent 逾時（> 60 秒）| ❌ 僅記錄 |
| E005 | P1 | B類資料異常 | 數值偏離物理極限（雨量 > 300mm/10min）| ✅ 觸發 |
| E006 | P2 / P3 | D類輸出異常 | 規則庫違規：P2 禁用詞 / P3 STT 錯字 | ✅（P2）/ ❌（P3） |
| E009 | P2 | B類資料異常 | 跨報累計欄位倒退（本報累計 < 上一報，X1）| ✅ 觸發 |
| E010 | P2 | B類資料異常 | 跨報觀測時間倒流（本報 max obs < 上一報，X2）| ✅ 觸發 |
| E011 | P2 | A類來源異常 | 來源降級：主來源與備援皆不可用（含氣象過期備援）| ✅ 觸發（氣象）/ ❌（出動人車保留全 0 骨架）|
| E012 | P3 | A類來源異常 | 來源降級：已自動切換備援（CWA → 氣象排程歷史觀測庫）| ❌ 僅記錄 |

> 其他代碼（E007、E008、E013～E017）見 `docs/technical/anomaly_taxonomy.md` 第 3 節。
> E009／E010 由 A3 發出（`backend/services/cross_report_checks.py`）；
> E011／E012 的氣象部分由 A1 發出（`backend/agents/a1_cwa_agent.py` → `backend/services/weather_fallback.py`）。

**規則**：P1/P2 → `hard_gate_triggered = True`，阻擋 A4 以後的流程
**規則**：P3/P4 → 加入 `active_errors` 記錄，流程繼續（報告加警語）
**完整 severity 行為對應**：見 `docs/technical/anomaly_taxonomy.md` 第 4 節

---

## Hard Gate 流程圖

```mermaid
flowchart LR
    A3["A3 異常審核員"] -->|偵測到異常| ERR

    subgraph ERR ["異常代碼觸發（5 類）"]
        E1["E001 - API 連線失敗"]
        E2["E002 - 網頁結構改變"]
        E3["E003 - 時間邏輯錯誤"]
        E4["E004 - AI 推論超時"]
        E5["E005 - 數值超出物理極限"]
    end

    ERR --> SEV{"判斷\nSeverity 等級"}

    SEV -->|"P1/P2"| INT["interrupt()\n⏸ 流程暫停\n狀態持久化存檔"]
    SEV -->|"P3 標記後繼續"| MARK["⚠️ 報告加警語\n流程不阻擋"]
    SEV -->|"P4 僅記錄"| LOGONLY["📝 Log 存檔\n不影響流程"]

    INT --> UI["A6 審核介面\n顯示異常詳情＋解鎖選項"]
    UI -->|"✅ 操作員確認排除"| UNLOCK["解鎖繼續"]
    UI -->|"⚠️ 無法排除"| MANUAL["啟動手動備援 SOP"]

    UNLOCK --> A4["A4 彙整上下文"]
    MANUAL --> SOP["離線 Word 模板\n衛星傳真發布"]
```

---

## Agent B 退場機制

```mermaid
flowchart LR
    AGENTB["Agent B\n四維度評分"] --> SCORE{"加權總分"}

    SCORE -->|"≥ 0.85\n且單項門檻全過"| PASS["✅ 通過\n→ A6 人工簽核"]
    SCORE -->|"< 0.85\nretry < 3"| REDO["退回 A5 重寫\nretry_count + 1"]
    SCORE -->|"< 0.85\nretry ≥ 3"| HUMAN["human_review_required = True\n→ A6 人工介入"]

    REDO --> AGENTB
```

---

## 備援 SOP（Hard Gate 無法解鎖時）

1. 操作員在 A6 審核介面點選「無法排除」
2. 系統觸發備援 SOP 通知
3. 操作員使用離線 Word 模板手動撰寫報告
4. 透過衛星傳真對外發布
5. 事後補登 `active_errors` 處置結果
