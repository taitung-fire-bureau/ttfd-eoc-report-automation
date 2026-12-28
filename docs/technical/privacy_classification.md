# 隱私分級與 Privacy Agent

> 設計要求：對內、對外雙版本，並自動去識別化；Level 1 為最低機密、可公開
> Gate 序列：見 `docs/architecture/pipeline_flow.md` §3
> 程式入口：`backend/services/privacy_classifier.py`、`backend/services/privacy_orchestrator.py`

---

## 1. 三級定義

| 等級 | 名稱 | 內容 | 對外可見性 |
|---|---|---|---|
| **L1_PUBLIC** | 公開 | 受影響鄉鎮、災情類型、總人數區間、應變等級、開設時間 | ✅ 對外可發 |
| **L2_INTERNAL** | 內部 | 編組調度、跨單位協調、reviewer email、user_id、鄰別、詳細工作站 metrics | ❌ 限內部 |
| **L3_SENSITIVE** | 機密 | 身分證號、健保號、車牌、家屬聯絡、傷亡姓名與年齡、具體門牌 | ❌ 不得在任何版本出現 |

整段文字之「整體等級」= 最敏感 span 之等級。

---

## 2. 支援的 PII 種類

| PIIKind | 等級 | Regex anchor | Placeholder |
|---|---|---|---|
| `national_id` | L3 | `[A-Z][12]\d{8}` | `○○○○○○○○○○` |
| `phone`（行動） | L3 | `09\d{2}-\d{3}-\d{3}` | `○○○○-○○○-○○○` |
| `phone`（市話） | L3 | `0[2-8]-\d{3,4}-\d{4}` | `○○-○○○○○○○` |
| `license_plate` | L3 | `[A-Z]{3}-\d{4}` 等 3 變體 | `○○○-○○○○` |
| `health_id` | L3 | `\d{12}`（保守） | `○○○○○○○○○○○○` |
| `casualty_detail` | L3 | 姓名（含○ 遮罩字）+ `\d+ 歲` | `○○○（○歲）` |
| `name_full` | L3 | 中文斷詞的人名詞性 + 姓氏過濾 + 已遮罩姓名比對 | `○○○` |
| `address_detail` | L3 | 「XX 路/街/巷 NN 號」 | `○○路○號` |
| `address_detail`（鄰別） | L2 | `\d+ 鄰` | `第○鄰` |
| `user_id`（email） | L2 | 標準 email | `○○○@○○○.○○` |
| `user_id`（handle） | L2 | `@\w+` | `@○○○` |

---

## 3. 核心 API

### 3.1 偵測

```python
from backend.services.privacy_classifier import detect_pii_spans, build_classification_report

spans = detect_pii_spans(text)
# 回傳依位置排序的 list[PIISpan]，重疊範圍已去重

report = build_classification_report(text)
# 回傳 ClassificationReport(overall_level, spans, counts_by_kind, counts_by_level)
```

### 3.2 屏蔽

```python
from backend.services.privacy_classifier import redact_text, PrivacyLevel

external = redact_text(text, PrivacyLevel.L1_PUBLIC)
# 所有 level > L1 之 spans 替換為 placeholder
```

### 3.3 整段分類

```python
from backend.services.privacy_classifier import classify_overall_level

level = classify_overall_level(text)
# 回傳整段最高敏感等級（無 PII 時為 L1_PUBLIC）
```

---

## 4. A6 整合

A6 `apply_human_decision` 內部已呼叫 `apply_privacy_to_decision`：

| Decision | Privacy 行為 |
|---|---|
| `approved` | ✅ 觸發：以 draft.body 為 internal，產出 external + classification |
| `changes_requested` | ❌ 跳過：待訂正重產，不產生 final |
| `rejected` | ❌ 跳過：未過審的草稿不該寫成 final |
| `pending` / 未知 | ❌ 跳過 |

審核人員不需另外操作，state 會自動帶入 `final_report_internal`、`final_report_external` 與 `privacy_classification`。

---

## 5. 與輸出合規規格 SPEC-E 對應

| SPEC-E | 本實作對應 |
|---|---|
| E.1 Level 1 對外可發 | `redact_text(text, L1_PUBLIC)` 之輸出 |
| E.2 Level 2 禁止對外 | external 版**永遠**降至 L1 — 不保留 L2 |
| E.3 Level 3 不得在任何版本出現 | external 一定剝除；internal 保留是為了內部稽核 |
| E.4 對外版去除 PII | regex 覆蓋 身分證 / 電話 / 車牌 / 健保 / 詳細地址 / 傷亡 |
| E.5 對外版可保留 | 鄉鎮、災情類型、總人數區間、應變等級 — regex 不命中 |
| E.6 對外發布前 reviewer 簽核 | `approved` 才產出 final — 已綁定 A6 簽核流程 |

---

## 6. 已知限制

| 限制 | 影響 |
|---|---|
| 不處理影像 | 截圖或照片中的車牌、人臉不會遮蔽 |
| 對外版固定為 L1 | 不支援自訂目標等級 |
| 未安裝 jieba 時姓名偵測退化 | 只能辨識已遮罩的姓名，未遮罩的姓名可能漏抓；部署時請依 `requirements.txt` 完整安裝 |
| 「職稱＋姓名」斷詞失敗時可能漏遮 | 例如「指揮官歐陽華」若未斷出人名就不會遮蔽；為避免誤遮一般文字，不採更寬鬆的比對 |
| 跨句指代採固定規則 | `backend/services/coreference.py` 以距離與代名詞清單判斷，結果供內部稽核使用 |

自動遮蔽不能取代人工檢查，對外發布前仍應由審核人員確認。

---

## 7. 相關測試

- `tests/unit/test_privacy_classifier.py`
- `tests/unit/test_privacy_orchestrator.py`
