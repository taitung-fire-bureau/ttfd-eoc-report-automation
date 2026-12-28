"""
Scoring Rubric Freeze — Agent B 反諂媚 / 評分標準凍結（DEVLOG-004）

問題（sycophancy / 諂媚）：評分者若能「邊看草稿、邊調整標準」，就會在不知不覺中放水
——尤其多輪重寫後，為了讓草稿過關而悄悄降低門檻。對政府可稽核系統，
「用什麼尺量的」必須和「量出幾分」一樣可追溯，而且**整個評分週期內那把尺不能變**。

做法（靈感來自 ARS 的 frozen rubric / commit-before-grading；
與本專案 DEVLOG-002 的 evidence 指紋同源）：
1. 把 Agent B 的評分標準（權重 + 通過門檻 + 單項門檻 + 規則扣分）壓成一份
   「rubric 快照」(rubric snapshot) + SHA-256 指紋 (rubric_hash)。
2. 第一次評分時把指紋凍結進 state（frozen_rubric_hash）。
3. 之後每一輪重評，比對「當前 rubric 指紋」vs「凍結指紋」：
   - 相同   → CONSISTENT（標準沒被動過）
   - 不同   → DRIFTED（標準在評分週期中被改了 = 事後調標準）
   - 沒凍結 → UNVERIFIED（本功能上線前的舊流程，無從判斷）
4. 每張 scorecard 都蓋上 rubric 快照 + 指紋 + 一致性狀態（加法式，可稽核）。

本模組為純函式：不改 LangGraph routing、不呼叫外部服務、不反向 import backend/agents
（與 handoff_integrity.py / gate_verdict.py 同樣維持 services 不依賴 agents 的方向）。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Mapping, Optional

# rubric 一致性狀態（對齊 handoff_integrity 的三態語義）
RUBRIC_CONSISTENT = "CONSISTENT"    # 當前 rubric 指紋 == 凍結指紋（標準沒被動過）
RUBRIC_DRIFTED = "DRIFTED"          # 當前 rubric 指紋 != 凍結指紋（標準被事後改動）
RUBRIC_UNVERIFIED = "UNVERIFIED"    # 沒有凍結指紋可比對（上線前的舊流程）


def build_rubric_snapshot(
    weights: Mapping[str, float],
    passing_threshold: float,
    per_dim_thresholds: Mapping[str, float],
    rule_violation_penalty: float,
) -> Dict[str, Any]:
    """把當下的評分標準壓成可序列化、可雜湊的 canonical 快照。

    - 浮點數一律 round 到小數 6 位，避免「0.1+0.2」這類表示誤差讓同一套標準
      算出不同指紋。
    - dict 以 key 排序，確保「內容相同、順序不同」得到相同快照（指紋穩定）。
    """
    return {
        "weights": {k: round(float(v), 6) for k, v in sorted(weights.items())},
        "passing_threshold": round(float(passing_threshold), 6),
        "per_dim_thresholds": {
            k: round(float(v), 6) for k, v in sorted(per_dim_thresholds.items())
        },
        "rule_violation_penalty": round(float(rule_violation_penalty), 6),
    }


def compute_rubric_hash(snapshot: Mapping[str, Any]) -> str:
    """對 rubric 快照取 SHA-256 指紋（十六進位）。

    用 sort_keys 的 canonical JSON，確保序列化結果與 dict 插入順序無關。
    """
    canonical = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def evaluate_rubric_consistency(
    frozen_hash: Optional[str],
    current_hash: str,
) -> str:
    """比對凍結指紋 vs 當前指紋，回報一致性狀態。

    - frozen_hash 為空（未凍結）→ UNVERIFIED
    - 兩者相同 → CONSISTENT
    - 兩者不同 → DRIFTED（標準在評分週期內被改動）
    """
    if not frozen_hash:
        return RUBRIC_UNVERIFIED
    return RUBRIC_CONSISTENT if frozen_hash == current_hash else RUBRIC_DRIFTED
