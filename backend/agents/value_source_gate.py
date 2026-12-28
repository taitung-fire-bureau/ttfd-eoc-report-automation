"""數值來源檢核關卡（第五道檢查）— 階段 5 / DEVLOG-061。

位置：**A5 草稿完成之後、進入人工審核之前**。

為什麼在這裡：前四道檢查（Format Gate、A3 資料異常、A3 跨報累計、Agent B 品質提示）
都在「還沒有草稿」或「只看草稿文字品質」的階段。唯獨「草稿裡的每個數字說不說得出
從哪裡來」這件事，必須等草稿真的組出來才驗得了——而且必須趕在承辦人簽名之前。

它跟前面四道的關係：

    ① Format Gate   → 每筆證據的格式對不對
    ② A3 資料異常   → 拿到的資料合不合理
    ③ A3 跨報累計   → 跟上一報對不對得起來
    ④ Agent B       → 草稿讀起來品質如何（唯一靠 AI 的一道）
    ⑤ 本關卡        → **草稿 token 是否精確連到指定來源 row/field**

與 ④ 的分工要講清楚：Agent B 是 AI，它「覺得」數據準不準；本關卡是寫死的規則，
它以報告行／字元或表格列欄比對來源 table／row id／field，**不使用全報同值集合**。
AI 掛掉時 ④ 會回「未評分」，⑤ 照跑不誤。

阻擋語意（依 2026-08-29 裁示）：
    E016 為 **P2**。草稿可以產生供承辦檢視，但正式 `run_pipeline` 另由
    `numeric_validation` 設 `publicationAllowed=false`；A6 UI、API 與 ledger 都拒絕核准，
    人工備註不能 override。合法訂正必須先回來源資料再重新產報。
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from backend.isa.primitives import should_trigger_hard_gate
from backend.services.value_provenance import run_value_source_check

logger = logging.getLogger(__name__)

NODE_NAME = "value_source_gate"


def value_source_gate(state: Dict[str, Any]) -> Dict[str, Any]:
    """LangGraph 節點：檢核草稿數值來源。

    Returns:
        只回**新增**的 `active_errors`（reducer 會 append，不可回全量），
        外加 `value_provenance` / `value_provenance_summary`，以及重新計算的
        `hard_gate_triggered`。

    本節點不呼叫 LLM、不做 I/O，也不會因為檢核失敗而拋例外——
    `run_value_source_check` 內部已做 fail-safe，最壞情況回 `not_checked` ＋ E016。
    """
    result = run_value_source_check(state)
    errors = result["errors"]
    summary = result["summary"]

    if result.get("manual_rejected"):
        # 人工補值缺欄位不是靜靜忽略——記下來，那些數值稍後就會以「無來源」現形。
        logger.warning(
            "[value_source_gate] %d 筆人工補值因必要欄位缺漏被退回（缺 %s）",
            len(result["manual_rejected"]),
            "、".join(sorted({
                field
                for item in result["manual_rejected"]
                for field in (item.get("missing") or [])
            })) or "未知",
        )

    all_errors = list(state.get("active_errors") or []) + errors
    hard_gate = should_trigger_hard_gate(all_errors)

    logger.info(
        "[value_source_gate] 檢核 %d 個數值：對得到來源 %d、換算/加總 %d、人工補入 %d、"
        "行政數值 %d、**無來源 %d**（status=%s）",
        summary.get("total", 0),
        summary.get("counts", {}).get("sourced", 0),
        summary.get("counts", {}).get("derived", 0),
        summary.get("counts", {}).get("manual", 0),
        summary.get("counts", {}).get("admin", 0),
        summary.get("unsourced_count", 0),
        summary.get("status"),
    )

    update: Dict[str, Any] = {
        "value_provenance": result["records"],
        "value_provenance_summary": summary,
        "hard_gate_triggered": hard_gate,
    }
    if errors:
        update["active_errors"] = errors
    return update
