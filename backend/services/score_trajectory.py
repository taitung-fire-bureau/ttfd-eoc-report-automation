"""
Score Trajectory — Agent B 評分軌跡 + 回歸偵測（DEVLOG-006）

問題：A5 草稿被 Agent B 退回後會重寫再評分，原本流程**只留最後一張 scorecard**——
看不出「每一輪到底有沒有越改越好」。正常的重試應該分數遞增（收斂）；但若某一輪的
重寫反而把分數改低（regression / 回歸），代表自動重試迴圈在**往回走**，再多重試
通常也救不回來，這正是該停下來交給人看的訊號。

做法（靈感來自 ARS 的 iterative-refinement 觀測；接續 DEVLOG-001 diff highlight：
diff 顯示「改了什麼」，本功能回答「改得更好還是更差」）：
1. 每一次評分（有實際 overall 分數時）把 {輪次, retry_count, 分數, 時間} 追加進
   一條 append-only 的分數軌跡（score trajectory）。
2. 比對「最新一輪」vs「先前最佳輪次」：
   - 最新 >= 先前最佳（容差內） → NO_REGRESSION（沒有退步）
   - 最新 < 先前最佳（超過容差） → REGRESSED（退步了，重寫把更好的草稿改差）
   - 不足兩筆無法比較        → INSUFFICIENT（第一輪，無從判斷）
3. 把軌跡 + 狀態蓋進 scorecard（加法式，可稽核 / 供 KPI 看重試是否真的收斂）。

本模組為純函式：不碰時間（recorded_at 由呼叫端傳入）、不碰檔案、不反向 import
backend/agents（與 handoff_integrity.py / gate_verdict.py / scoring_rubric.py 同樣
維持 services 不依賴 agents 的方向）。fail-safe 的 routing 決定留在 Agent B node。
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

# 軌跡狀態（三態，對齊 scoring_rubric / handoff_integrity 的語義風格）
TRAJECTORY_NO_REGRESSION = "NO_REGRESSION"  # 最新分數 >= 先前最佳（容差內），沒有退步
TRAJECTORY_REGRESSED = "REGRESSED"          # 最新分數 < 先前最佳（超過容差），重寫退步
TRAJECTORY_INSUFFICIENT = "INSUFFICIENT"    # 不足兩筆，無法判斷（通常是第一輪）

# 浮點容差：避免 RAGAS / LLM 評分的微小抖動被當成退步。
# 0.01 = 1 個百分點，小於此視為「持平」，不算回歸。
REGRESSION_EPSILON = 0.01


def build_score_point(
    overall: float,
    retry_count: int,
    recorded_at: str,
    verdict: Optional[str] = None,
) -> Dict[str, Any]:
    """把單一輪次的評分結果壓成一個軌跡點（可序列化）。

    - `overall` round 到小數 4 位，與 scorecard 的 overall_weighted_score 一致。
    - `retry_count` 為「此次評分時」的退回次數（評分當下的計數，非評分後 +1 的結果）。
    - `verdict` 為可選的判決枚舉（PASS / FAIL …），純記錄用，不影響回歸判斷。
    """
    return {
        "retry_count": int(retry_count),
        "score": round(float(overall), 4),
        "recorded_at": recorded_at,
        "verdict": verdict,
    }


def append_score_point(
    trajectory: Optional[Sequence[Mapping[str, Any]]],
    point: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    """把新軌跡點接到既有軌跡尾端，回傳**新的** list（append-only，不就地改原物件）。

    每個點補上 1-based 的 `round` 序號（= 在軌跡中的位置），方便閱讀與稽核。
    """
    existing = [dict(p) for p in (trajectory or [])]
    new_point = dict(point)
    new_point["round"] = len(existing) + 1
    existing.append(new_point)
    return existing


def evaluate_trajectory(
    trajectory: Sequence[Mapping[str, Any]],
    epsilon: float = REGRESSION_EPSILON,
) -> Dict[str, Any]:
    """比對最新一輪 vs 先前最佳輪次，回報回歸狀態與關鍵差值。

    回歸定義：最新分數 < 「先前所有輪次的最高分」− epsilon。
    用「先前最佳」而非「前一輪」，是為了抓「曾經有更好的草稿、卻被重寫改差」這個
    最有意義的情境（系統把更好的版本丟掉了）。delta_from_previous 另附作參考。
    """
    points = list(trajectory or [])
    if len(points) < 2:
        latest = points[-1]["score"] if points else None
        return {
            "status": TRAJECTORY_INSUFFICIENT,
            "latest_score": latest,
            "best_score": latest,
            "best_round": points[-1].get("round") if points else None,
            "previous_score": None,
            "delta_from_best": None,
            "delta_from_previous": None,
            "point_count": len(points),
            "scores": [p["score"] for p in points],
        }

    latest_score = float(points[-1]["score"])
    prior = points[:-1]
    best_prior = max(prior, key=lambda p: p["score"])
    best_prior_score = float(best_prior["score"])
    previous_score = float(prior[-1]["score"])

    delta_from_best = round(latest_score - best_prior_score, 4)
    delta_from_previous = round(latest_score - previous_score, 4)
    regressed = latest_score < best_prior_score - epsilon

    return {
        "status": TRAJECTORY_REGRESSED if regressed else TRAJECTORY_NO_REGRESSION,
        "latest_score": round(latest_score, 4),
        "best_score": round(best_prior_score, 4),
        "best_round": best_prior.get("round"),
        "previous_score": round(previous_score, 4),
        "delta_from_best": delta_from_best,
        "delta_from_previous": delta_from_previous,
        "point_count": len(points),
        "scores": [p["score"] for p in points],
    }
