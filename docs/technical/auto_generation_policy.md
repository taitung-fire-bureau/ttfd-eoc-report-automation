# 自動生成頻率與終止邏輯政策

> 範圍：應變等級連動頻率、狀態簡報、結報決策斷點
> 程式：`backend/services/report_scheduler.py`
> 測試：`tests/unit/test_report_scheduler.py`

---

## 一、需求對照

| 需求 | 落地處 |
|---|---|
| 規劃系統自動生成與頻率控制邏輯 | §3 應變等級對照表 |
| 自動化頻率依應變中心開設等級連動，並具備狀態簡報功能輔助結報決策 | §3 + §5 狀態簡報 |
| Hard Gate 與第二路徑為主流程一部分（三層架構） | §6 與既有 Gate 的關係 |
| 異常時降級不停產 | §6.2 異常情境下的排程行為 |

---

## 二、設計原則

### 2.1 三條不可妥協的線

1. **產報頻率由應變等級決定**，不由 AI 自行判斷
2. **結報決策始終需要人工確認**（系統只能「建議」不能「自動結報」）
3. **異常時優先降級不停產**（與第二路徑 `degradation.py` 一致）

### 2.2 模組定位

`backend/services/report_scheduler.py` 是**純函式服務模組**：

- 不作為 LangGraph node 嵌入 workflow
- 由外部 scheduler（dashboard cron / OS cron / manual trigger）查詢
- 三個對外 API：
  - `decide_next_schedule(level, last_report_at, now)` — 下次該何時產報？
  - `evaluate_termination(...)` — 是否建議結報？
  - `build_status_brief(...)` — 給承辦人的狀態簡報

### 2.3 為什麼不嵌入 LangGraph

LangGraph workflow 的職責是「**產出單一報告**」，不是「**決定何時觸發**」。把排程邏輯放在 LangGraph 裡會混淆兩種時序（事件層 vs 報告層），且無法在「不需要產報的時段」單獨查詢狀態。

純函式服務則可以：

- 被 dashboard 即時查詢（不會打到 LLM）
- 在 cron 觸發前判斷「現在要不要 start workflow」
- 在 demo / 測試中獨立驗證

---

## 三、應變等級對照表

依消防署慣例：

| 等級 | 字串值 | 預設產報間隔 | 觸發情境（典型）|
|---|---|---|---|
| 一級開設 | `level_1` | **3 小時** | 重大災害（已造成死亡或失聯、3 縣市以上同時受災等）|
| 二級開設 | `level_2` | **6 小時** | 一般災害（小規模災情、預警階段）|
| 已撤除 | `standdown` | **不再產報** | 應變中心已撤除 |

**未指定等級 (`None`)**：採保守預設 6 小時（與二級相同，寧可少報也不浪費 LLM 資源）。

對應實作：

```python
# backend/services/report_scheduler.py
DEFAULT_INTERVAL_HOURS = {
    ResponseLevel.LEVEL_1: 3,
    ResponseLevel.LEVEL_2: 6,
    ResponseLevel.STANDDOWN: None,
}
DEFAULT_INTERVAL_WHEN_UNKNOWN_HOURS = 6
```

對應 state 欄位（`backend/graph/state.py`）：

```python
class EOCState(TypedDict):
    ...
    emergency_response_level: Optional[str]  # "level_1" | "level_2" | "standdown" | None
```

對應 workflow 初始化（`backend/graph/workflow.py`）：

```python
def make_initial_state(
    run_id, trigger_type="manual",
    previous_d_state=None, report_seq=None,
    emergency_response_level=None,
) -> dict: ...
```

---

## 四、產報排程決策

### 4.1 `decide_next_schedule(level, last_report_at, now)`

回傳 `ScheduleDecision`：

| 欄位 | 意義 |
|---|---|
| `should_generate` | 此刻是否該觸發產報 |
| `next_report_at` | 下次預定產報時間（STANDDOWN 時為 None）|
| `interval_hours` | 採用的間隔（STANDDOWN 時為 None）|
| `reason` | 人類可讀說明 |

### 4.2 決策規則

| 情境 | 行為 |
|---|---|
| `level=STANDDOWN` | `should_generate=False`、不再排程 |
| `last_report_at=None`（尚無首報）| `should_generate=True`、立即產出 |
| 一般情況 | `next = last + interval`；`should_generate = (now >= next)` |

### 4.3 範例

```python
# 一級開設、上一報 08:00、現在 11:00 → 觸發
decide_next_schedule("level_1", _t(8,0), now=_t(11,0))
# → ScheduleDecision(should_generate=True, next_report_at=_t(11,0), interval_hours=3, ...)

# 二級開設、上一報 08:00、現在 13:00（5h < 6h）→ 不觸發
decide_next_schedule("level_2", _t(8,0), now=_t(13,0))
# → ScheduleDecision(should_generate=False, next_report_at=_t(14,0), interval_hours=6, ...)

# 已撤除 → 永不觸發
decide_next_schedule("standdown", _t(8,0), now=_t(20,0))
# → ScheduleDecision(should_generate=False, next_report_at=None, interval_hours=None, ...)
```

---

## 五、結報建議與狀態簡報

### 5.1 結報的「**建議**」而非「**自動執行**」

設計要求：「**人工決策斷點**」 — 系統可以建議但不能自動結報。

理由：
- 結報是對外正式宣告，影響公文流程與後續權責
- 模型誤判結報的代價遠高於誤判不結報（影響應變判斷）
- 人工在最後一報加入「策進事項」與「致謝」段落是慣例，AI 不應越線

實作：

```python
@dataclass
class TerminationSignal:
    should_terminate: bool
    confidence: float
    triggers: list[str]
    requires_human_confirm: bool = True   # ← 永遠 True
```

### 5.2 信號加總邏輯

`evaluate_termination` 依下列信號加總 confidence（0.0–1.0）：

| 信號 | 觸發條件 | confidence 貢獻 |
|---|---|---|
| 應變等級已撤除 | `level=STANDDOWN` | **直接 1.0**（最強信號，覆蓋其他）|
| 連續無 diff_log 新項 | `hours_since_last_diff >= 12` | +0.25 |
| 雨量峰值已過下行 | `rainfall_decline_hours >= 6` | +0.25 |
| 撤離 occupancy 顯著下降 | `(peak - current) / peak >= 0.5` | +0.25 |
| 最近一報 diff_log 為空 | `diff_log_recent_count == 0`（且已有其他主信號）| +0.10（弱）|

`confidence >= 0.5` → `should_terminate=True`

**門檻設計理由**：
- 單一信號 0.25 不足以建議結報（避免誤觸）
- 兩個主信號（0.50）即可觸發 — 因為兩條獨立證據已具足夠說服力
- 弱信號（+0.10）只在已有主信號時才疊加，避免「沒人提供完整資料就建議結報」

### 5.3 狀態簡報 `build_status_brief(...)`

整合 `decide_next_schedule` + `evaluate_termination` 的結論，給承辦人 dashboard 顯示用：

| 情境 | `suggested_action` 字串 |
|---|---|
| `level=STANDDOWN` | 已撤除，停止產報 |
| `last_report_at=None` | 等待首報 |
| `termination_signal.should_terminate=True` | 建議考慮結報（含警語「需人工確認」）|
| 排程到時 | 繼續自動產報 |
| 距上次未滿間隔 | 尚未到下次產報時間 |

回傳 `StatusBrief` 含 `response_level`、`last_report_at`、`next_report_at`、`elapsed_minutes_since_last`、`suggested_action`、`rationale`（建議的理由清單）。

### 5.4 範例 — 結報建議

```python
from datetime import datetime, timedelta, timezone
TZ = timezone(timedelta(hours=8))

# 二級開設、上一報 6h 前
signal = evaluate_termination(
    level="level_2",
    diff_log_recent_count=0,
    hours_since_last_diff=14.0,        # 連續 14h 無 diff
    rainfall_decline_hours=8.0,         # 雨量下行 8h
    evacuation_peak=1000,
    evacuation_current=400,             # 已下降 60%
)
# → TerminationSignal(should_terminate=True, confidence=1.0,
#                     triggers=[3 條主信號 + 1 條弱信號],
#                     requires_human_confirm=True)

brief = build_status_brief("level_2", last_report_at=..., termination_signal=signal, now=...)
# → suggested_action="建議考慮結報"
#   rationale=[排程說明, "結報信號 confidence=1.0：...", "⚠️ 結報需人工確認"]
```

---

## 六、與既有 Gate / 第二路徑的關係

### 6.1 與 Hard Gate（A3 異常審核）的職責切分

| 模組 | 職責 |
|---|---|
| **Hard Gate** | 「**當下這份報告**該不該繼續走 pipeline？」 — 單報層 |
| **report_scheduler** | 「**現在**該不該觸發新報告？」「**整體事件**該不該結報？」 — 事件層 |

兩者**不可互相覆蓋**。Hard Gate 觸發人工介入不會讓 scheduler 停止排程；scheduler 建議結報不會讓 Hard Gate 自動放行。

### 6.2 異常情境下的排程行為

| 情境 | scheduler 行為 |
|---|---|
| 前一報 Hard Gate 觸發、A6 尚未結案 | **照常排程**（每 3hr / 6hr 仍會建議產報，但 dashboard 應提醒「上一報尚在 A6 review」）|
| 前一報 degradation 啟用、`fallback_used=true` | 照常排程（降級不影響頻率）|
| A1/A2 採集完全失敗、無 evidence | scheduler 不會檢測這層 — 由 workflow_runtime 啟動時的 evidence 檢查擋下 |

---

## 七、使用方式

- 本模組只供 dashboard 或外部排程查詢，**不會自動觸發 workflow**。
- 實際產報由外部排程或人工啟動。
- dashboard 可顯示 `status_brief.suggested_action`，供承辦人參考。

---

## 八、不在範圍

- **自動結報**：任何「結報」動作都需人工審核
- **跨災種特化排程**：目前的間隔以颱風、水災為準；地震、火災可能需要不同間隔
- **跨事件並行排程**：假設同時只有 1 個應變等級
- **產報失敗的重試**：由 workflow_runtime / LangGraph 處理
