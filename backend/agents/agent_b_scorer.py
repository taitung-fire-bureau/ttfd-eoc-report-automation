"""
Agent B Scorer（邏輯審核員）
依據：multi_agent_architecture.md v1.1，第八章
BDD：features/agent_b_scorer.feature
TDD：tests/unit/test_agent_b_scorer.py（22 tests ✅）

四維度加權評分：faithfulness(40%) + context_recall(25%) + answer_relevancy(20%) + coherence(15%)
評分工具：Ollama LLM judge（四維度皆是）
通過門檻：overall_weighted_score ≥ 0.85

註：四維度原本前三維用 RAGAS 套件評分，但 RAGAS 0.4.3 API 與本程式碼（依 0.1.x）
不相容、且本地小模型跑 RAGAS pipeline 不穩，故 2026-05-26 改為一致的 Ollama
LLM-judge（每維度一支 prompt，輸出 0~1 分數）。
"""
import logging
import hashlib
import os
import re
import time
from typing import Optional

from backend.config import settings
from backend.graph.state import AgentBScorecard, EOCState
from backend.isa.primitives import (
    build_agent_timeout_error,
    call_gemini_chat,
    call_ollama_chat,
    is_agent_inference_timeout,
    now_taipei,
)
from backend.services.ai_quality import (
    AI_QUALITY_UNAVAILABLE,
    build_unavailable_error,
    classify_ai_quality,
)
from backend.services.gate_verdict import classify_agent_b
from backend.services.scoring_coverage import coverage_manifest, MAX_PROMPT_BYTES, SCORING_VERSION
from backend.services.rules_library import check_forbidden_terms
from backend.services.score_trajectory import (
    TRAJECTORY_REGRESSED,
    append_score_point,
    build_score_point,
    evaluate_trajectory,
)
from backend.services.scoring_rubric import (
    RUBRIC_DRIFTED,
    build_rubric_snapshot,
    compute_rubric_hash,
    evaluate_rubric_consistency,
)

logger = logging.getLogger(__name__)

# ── 權重設定（已確認） ─────────────────────────────────────────
WEIGHTS = {
    "faithfulness":    0.40,
    "context_recall":  0.25,
    "answer_relevancy": 0.20,
    "coherence":       0.15,
}

PASSING_THRESHOLD = 0.85

# ── 單項門檻（Per-dimension Threshold）──────────────────────
# 依據：避免「平均分數的盲點」
# 門檻數值為建議值，待 Golden Sample 實測後校準
PER_DIM_THRESHOLDS = {
    "faithfulness":     0.70,   # 數據準確度（最嚴格，40% 權重）
    "context_recall":   0.65,   # 資料覆蓋完整度
    "answer_relevancy": 0.60,   # 語氣符合度
    "coherence":        0.60,   # 邏輯連貫性
}

# 規則庫違規對 answer_relevancy 的扣分（每命中一個禁用詞）
RULE_VIOLATION_PENALTY = 0.15

# LLM-judge 評估用的固定 question（代表本流程要完成的任務）
_FIXED_QUESTION = "請產製臺東縣 EOC 災害處置報告"

# ── 四維度 LLM-judge prompt ───────────────────────────────────
# 每支 prompt 只要求模型回傳一個 0.0~1.0 的數字，由 _llm_judge 解析。
# 共同結尾（強制只輸出數字），避免本地小模型多話導致解析失敗。
_SCORE_ONLY_SUFFIX = (
    "\n\n只回傳一個 0.0 到 1.0 之間的數字（小數點後兩位），"
    "不要有任何其他文字、標點或說明。1.0 = 最佳，0.0 = 最差。"
)

# faithfulness（數據準確度 / 是否忠於證據）
_FAITHFULNESS_PROMPT = """你是一位政府報告品質審核員。
請評估下列「報告內容」中的每一項陳述是否都能在「證據資料」中找到支持。
若報告出現證據沒有、或與證據矛盾的數據與描述，分數應降低。

證據資料：
{contexts}

報告內容：
{answer}""" + _SCORE_ONLY_SUFFIX

# context_recall（資料覆蓋完整度 / 證據是否都被涵蓋）
_CONTEXT_RECALL_PROMPT = """你是一位政府報告品質審核員。
請評估下列「報告內容」是否涵蓋了「證據資料」中的關鍵資訊。
若證據中的重要事實在報告中被遺漏，分數應降低。

證據資料：
{contexts}

報告內容：
{answer}""" + _SCORE_ONLY_SUFFIX

# answer_relevancy（語氣符合度 / 是否切題且專業）
_ANSWER_RELEVANCY_PROMPT = """你是一位政府報告品質審核員。
任務需求：{question}
請評估下列「報告內容」是否切題回應該任務，且語氣是否符合政府正式公文的專業中性風格。

報告內容：
{answer}""" + _SCORE_ONLY_SUFFIX

# coherence 評分 prompt（邏輯連貫性）
_COHERENCE_PROMPT = """你是一位政府報告品質審核員。
請評估以下災害處置報告的邏輯連貫性（前後敘述是否一致、數據趨勢是否矛盾）。
只回傳一個 0.0 到 1.0 之間的數字（小數點後兩位），不要有任何其他文字。
1.0 = 完全一致，0.0 = 嚴重矛盾。

報告內容：
{body}
"""

# 維度中文名稱（用於 feedback 說明）
_DIM_NAMES = {
    "faithfulness":    "數據準確度",
    "context_recall":  "資料覆蓋完整度",
    "answer_relevancy": "語氣符合度",
    "coherence":       "邏輯連貫性",
}


def _scoring_contexts(state: EOCState) -> list:
    """評分用 contexts：氣象口徑對齊報告「前5大測站」（DEVLOG-046）。

    報告參.一/參.二只列前 WEATHER_TOP_N 站（其餘N站略），評分若餵全量測站
    （live 實測 94 雨量＋61 風速站）context_recall 會被制度性截斷拉低。故：
    - 非 CWA 證據（災情/Diff）chunk 摘要全保留；
    - CWA 氣象改用 top_rainfall_rows/top_wind_rows 合成摘要行（與報告表格同源同口徑，
      不做站名字串比對）；
    - 附截斷註記，讓 LLM judge 知道「僅列前5」是制度而非遺漏。
    raw_evidence 無氣象 content（回溯/測試路徑）→ 維持原全量行為，零回歸。
    """
    from backend.services.report_composer import (
        WEATHER_TOP_N,
        _split_evidence,
        _station_label,
        top_rainfall_rows,
        top_wind_rows,
    )

    chunks = state.get("evidence_chunks") or []
    raw_rain, raw_wind, _disasters = _split_evidence(state.get("raw_evidence") or [])
    # _split_evidence 按「鍵存在」分類；上游缺值會留鍵塞 None（外部程式審查 5655b64 M1）。
    # 只採計「至少一個有效數值」的列，避免全 None 時錯過 fallback、把 CWA 證據刪光。
    rainfall = [
        c for c in raw_rain
        if any(c.get(k) is not None for k in ("rainfall_1hr", "rainfall_3hr", "rainfall_24hr"))
    ]
    wind = [
        c for c in raw_wind
        if c.get("wind_speed") is not None or c.get("gust_speed") is not None
    ]
    if not rainfall and not wind:
        return [c.get("content_summary", "") for c in chunks]

    contexts = [
        c.get("content_summary", "")
        for c in chunks
        if c.get("source_type") != "CWA_API"
    ]
    # 單類無有效數值（如雨量全 None、風速有料）：保留該類原 CWA chunk 摘要
    # （關鍵字判別，僅退化路徑使用），避免該類證據從 contexts 整批消失。
    if not rainfall or not wind:
        for c in chunks:
            if c.get("source_type") != "CWA_API":
                continue
            summary = c.get("content_summary", "")
            if not rainfall and "雨量" in summary:
                contexts.append(summary)
            elif not wind and ("風速" in summary or "陣風" in summary):
                contexts.append(summary)
    for c in top_rainfall_rows(rainfall):
        parts = [_station_label(c)]
        for key, label in (("rainfall_1hr", "1小時"), ("rainfall_3hr", "3小時"),
                           ("rainfall_24hr", "24小時")):
            if c.get(key) is not None:
                parts.append(f"{label}累積雨量 {c[key]}mm")
        contexts.append("，".join(parts))
    if len(rainfall) > WEATHER_TOP_N:
        contexts.append(
            f"全縣雨量測站共 {len(rainfall)} 站，報告依規定僅列數值最大的前 "
            f"{WEATHER_TOP_N} 站，其餘測站略。"
        )
    for c in top_wind_rows(wind):
        parts = [_station_label(c)]
        if c.get("wind_speed") is not None:
            parts.append(f"平均風速 {c['wind_speed']}m/s")
        if c.get("gust_speed") is not None:
            parts.append(f"陣風 {c['gust_speed']}m/s")
        contexts.append("，".join(parts))
    if len(wind) > WEATHER_TOP_N:
        contexts.append(
            f"全縣風速測站共 {len(wind)} 站，報告依規定僅列陣風最大的前 "
            f"{WEATHER_TOP_N} 站，其餘測站略。"
        )
    return contexts


# ── LangGraph Node ────────────────────────────────────────────

def agent_b_scorer(state: EOCState) -> dict:
    """
    Agent B 邏輯審核員：對 A5 草稿進行四維度加權評分。
    回傳：scorecard、retry_count、human_review_required
    """
    draft = state.get("draft_report")
    retry_count = state.get("retry_count") or 0

    # ── DEVLOG-004: 評分前先凍結 rubric（反諂媚）─────────────────
    # 把當前評分標準壓成指紋；第一次評分時凍結進 state，之後每輪比對是否漂移。
    rubric_snapshot = build_rubric_snapshot(
        WEIGHTS, PASSING_THRESHOLD, PER_DIM_THRESHOLDS, RULE_VIOLATION_PENALTY
    )
    rubric_snapshot["evaluation_scope"] = SCORING_VERSION
    current_rubric_hash = compute_rubric_hash(rubric_snapshot)
    frozen_rubric_hash = state.get("frozen_rubric_hash") or current_rubric_hash
    rubric_consistency = evaluate_rubric_consistency(frozen_rubric_hash, current_rubric_hash)
    rubric_stamp = {
        "rubric_snapshot": rubric_snapshot,
        "rubric_hash": current_rubric_hash,
        "frozen_rubric_hash": frozen_rubric_hash,
        "rubric_consistency": rubric_consistency,
    }
    rubric_drifted = rubric_consistency == RUBRIC_DRIFTED

    # draft_report 為 None → 直接進人工介入
    if not draft:
        logger.warning("[AgentB] draft_report 為 None，直接觸發人工介入")
        return {
            "scorecard": None,
            "human_review_required": True,
            "retry_count": retry_count,
            "frozen_rubric_hash": frozen_rubric_hash,
        }

    # E004：量測本 Agent 的 LLM 推論耗時（成功但 ≥ AGENT_TIMEOUT_SEC → 標記 P3，不阻擋）
    _t0 = time.monotonic()

    # DEVLOG-052：重置本輪 judge 使用紀錄（四維度呼叫過程中累積，最後蓋進 scorecard）
    _reset_judge_usage()
    _judge_usage["coverage"] = coverage_manifest(draft.get("body", ""))

    # 執行證據相關三維度評分（LLM-judge）。contexts 口徑對齊報告「前5大測站」
    # （DEVLOG-046）：報告雨量/風速只列前5，評分餵全量測站會制度性拉低 context_recall。
    ragas_scores = _score_evidence_dims(
        question=_FIXED_QUESTION,
        answer=draft.get("body", ""),
        contexts=_scoring_contexts(state),
    )

    # 評分失敗（LLM 不可用 / 回應無法解析）→ 產「未評分卡」並進人工介入。
    # DEVLOG-060：**不再回 scorecard=None**——那會讓 classify_agent_b 判 FAIL，
    # 等於「AI 連不上」冒充「品質不合格」。
    if ragas_scores is None:
        logger.error("[AgentB] 三維度評分失敗（AI 不可用），改出未評分卡並轉人工")
        return _unavailable_result(
            state, draft, retry_count, frozen_rubric_hash,
            detail=_judge_usage.get("incomplete_reason") or "三維度 LLM-judge 無回應或無法解析",
        )

    # coherence 自訂評分（Ollama LLM judge）
    coherence_score = _evaluate_coherence(draft.get("body", ""))
    if coherence_score is None:
        logger.error("[AgentB] coherence 評分失敗（AI 不可用），改出未評分卡並轉人工")
        return _unavailable_result(
            state, draft, retry_count, frozen_rubric_hash,
            detail=_judge_usage.get("incomplete_reason") or "coherence LLM-judge 無回應或無法解析",
        )

    # E004：四維度 LLM-judge 全部完成，結算推論耗時；逾時則掛 P3 標記（不改變 pass/fail 判定）
    _elapsed = time.monotonic() - _t0
    _slow_errors = (
        [build_agent_timeout_error("Agent B", _elapsed)]
        if is_agent_inference_timeout(_elapsed)
        else []
    )
    if _slow_errors:
        logger.warning("[AgentB] 推論耗時 %.1fs ≥ 閾值，標記 E004（P3 不阻擋）", _elapsed)

    # 規則庫違規檢查（語氣合規 = answer_relevancy 維度的硬性扣分）
    rule_violations = check_forbidden_terms(draft.get("body", ""))
    adjusted_answer_relevancy = max(
        0.0,
        ragas_scores["answer_relevancy"] - RULE_VIOLATION_PENALTY * len(rule_violations),
    )
    # DEVLOG-060：確定性規則（禁用詞）扣分後，**保留 LLM 原值**。
    # 階段 4 之前只留下混血後的數字，規則庫的貢獻被溶進 AI 分數裡看不出來，
    # 等於「AI 評分冒充固定規則結果」的另一半。
    rule_violation_penalty = round(
        ragas_scores["answer_relevancy"] - adjusted_answer_relevancy, 4
    )
    if rule_violations:
        logger.warning(
            "[AgentB] 命中 %d 個禁用詞，answer_relevancy 由 %.3f 扣為 %.3f",
            len(rule_violations),
            ragas_scores["answer_relevancy"],
            adjusted_answer_relevancy,
        )

    # DEVLOG-060：確定性規則與 AI 分數的分離帳——兩者都要能單獨看見
    raw_scores = {
        "answer_relevancy_llm": ragas_scores["answer_relevancy"],
        "rule_violation_penalty": rule_violation_penalty,
        "ai_quality_status": classify_ai_quality(
            scored=True, fallback_used=bool(_judge_usage.get("fallback_used")),
        ),
    }

    # 計算加權分數
    all_scores = {
        "faithfulness":    ragas_scores["faithfulness"],
        "context_recall":  ragas_scores["context_recall"],
        "answer_relevancy": adjusted_answer_relevancy,
        "coherence":       coherence_score,
    }
    overall = _compute_weighted_score(
        all_scores["faithfulness"],
        all_scores["context_recall"],
        all_scores["answer_relevancy"],
        all_scores["coherence"],
    )

    # 單項門檻檢查（避免平均過關但單項極低）
    dim_failures = _check_per_dim_thresholds(all_scores)
    passing = overall >= PASSING_THRESHOLD and len(dim_failures) == 0

    # ── DEVLOG-006: 記錄分數軌跡 + 回歸偵測 ─────────────────────
    # 把這一輪的 overall 接進 append-only 軌跡，比對「最新 vs 先前最佳」判斷有無退步。
    prior_trajectory = state.get("score_trajectory") or []
    score_point = build_score_point(
        overall=overall,
        retry_count=retry_count,
        recorded_at=now_taipei().isoformat(),
        verdict=("PASS" if passing else "FAIL"),
    )
    score_trajectory = append_score_point(prior_trajectory, score_point)
    trajectory_summary = evaluate_trajectory(score_trajectory)
    trajectory_stamp = {
        "score_trajectory": score_trajectory,
        "trajectory_summary": trajectory_summary,
    }
    regressed = trajectory_summary["status"] == TRAJECTORY_REGRESSED

    # DEVLOG-004: rubric 指紋漂移 = 標準在評分週期內被改動（事後調標準）。
    # 反諂媚 fail-safe：絕不在「被改過的尺」下自動放行，一律升級人工裁決。
    if rubric_drifted:
        scorecard = _build_scorecard(all_scores, overall, redo_flag=False, dim_failures=dim_failures, rule_violations=rule_violations, rubric_stamp=rubric_stamp, trajectory_stamp=trajectory_stamp, raw_scores=raw_scores)
        logger.error(
            "[AgentB] 偵測到 rubric 指紋漂移（凍結=%s / 當前=%s）：評分標準遭事後改動，"
            "強制人工介入，不以新標準自動放行",
            frozen_rubric_hash[:12],
            current_rubric_hash[:12],
        )
        return {
            "scorecard": scorecard,
            "human_review_required": True,
            "retry_count": retry_count,
            "frozen_rubric_hash": frozen_rubric_hash,
            "score_trajectory": score_trajectory,
            **({"active_errors": _slow_errors} if _slow_errors else {}),
        }

    # DEVLOG-006: 失敗 + 分數退步（重寫反而比先前最佳輪次更差）= 自動重試迴圈在往回走。
    # 回歸 fail-safe：再多重試通常救不回來，停止燒重試次數，直接升級人工裁決。
    if not passing and regressed:
        scorecard = _build_scorecard(all_scores, overall, redo_flag=False, dim_failures=dim_failures, rule_violations=rule_violations, rubric_stamp=rubric_stamp, trajectory_stamp=trajectory_stamp, raw_scores=raw_scores)
        logger.warning(
            "[AgentB] 偵測到分數回歸（最新 %.3f < 先前最佳 %.3f，第 %s 輪）：重試正在發散，"
            "升級人工介入而非繼續自動重寫",
            trajectory_summary["latest_score"],
            trajectory_summary["best_score"],
            trajectory_summary["best_round"],
        )
        return {
            "scorecard": scorecard,
            "human_review_required": True,
            "retry_count": retry_count,
            "frozen_rubric_hash": frozen_rubric_hash,
            "score_trajectory": score_trajectory,
            **({"active_errors": _slow_errors} if _slow_errors else {}),
        }

    # retry_count ≥ 3：不再退回，強制人工介入
    if not passing and retry_count >= 3:
        scorecard = _build_scorecard(all_scores, overall, redo_flag=False, dim_failures=dim_failures, rule_violations=rule_violations, rubric_stamp=rubric_stamp, trajectory_stamp=trajectory_stamp, raw_scores=raw_scores)
        logger.warning(f"[AgentB] 第 {retry_count} 次評分仍不足（{overall:.3f}），進人工介入")
        return {
            "scorecard": scorecard,
            "human_review_required": True,
            "retry_count": retry_count,
            "frozen_rubric_hash": frozen_rubric_hash,
            "score_trajectory": score_trajectory,
            **({"active_errors": _slow_errors} if _slow_errors else {}),
        }

    # 分數不足 且 retry_count < 3：退回重寫
    if not passing:
        new_retry = retry_count + 1
        scorecard = _build_scorecard(all_scores, overall, redo_flag=True, dim_failures=dim_failures, rule_violations=rule_violations, rubric_stamp=rubric_stamp, trajectory_stamp=trajectory_stamp, raw_scores=raw_scores)
        fail_reason = f"加權平均 {overall:.3f}"
        if dim_failures:
            fail_reason += f"，且 {', '.join(dim_failures.keys())} 低於單項門檻"
        logger.info(f"[AgentB] 評分不足（{fail_reason}），退回重寫（第 {new_retry} 次）")
        return {
            "scorecard": scorecard,
            "human_review_required": False,
            "retry_count": new_retry,
            "frozen_rubric_hash": frozen_rubric_hash,
            "score_trajectory": score_trajectory,
            **({"active_errors": _slow_errors} if _slow_errors else {}),
        }

    # 通過
    scorecard = _build_scorecard(all_scores, overall, redo_flag=False, dim_failures=dim_failures, rule_violations=rule_violations, rubric_stamp=rubric_stamp, trajectory_stamp=trajectory_stamp, raw_scores=raw_scores)
    logger.info(f"[AgentB] 評分通過（{overall:.3f}），所有維度通過單項門檻")
    return {
        "scorecard": scorecard,
        "human_review_required": False,
        "retry_count": retry_count,
        "frozen_rubric_hash": frozen_rubric_hash,
        "score_trajectory": score_trajectory,
        "active_errors": _slow_errors,
    }


# ── 證據相關三維度評分（Ollama LLM-judge）─────────────────────

def _score_evidence_dims(question: str, answer: str, contexts: list) -> Optional[dict]:
    """
    用 Ollama LLM-judge 評估三個與證據相關的維度：
    faithfulness（忠於證據）、context_recall（覆蓋完整）、answer_relevancy（切題語氣）。

    取代原本的 RAGAS 套件（見模組 docstring）。
    回傳 dict 或 None（任一維度的 LLM 呼叫失敗 / 回應無法解析時，整體降級進人工）。
    """
    answer_text = answer or ""  # Full report, never silently score only its prefix.
    context_block = "\n".join(f"- {c}" for c in contexts if c) or "（無可用證據）"

    faithfulness = _llm_judge(
        _FAITHFULNESS_PROMPT.format(contexts=context_block, answer=answer_text)
    )
    context_recall = _llm_judge(
        _CONTEXT_RECALL_PROMPT.format(contexts=context_block, answer=answer_text)
    )
    answer_relevancy = _llm_judge(
        _ANSWER_RELEVANCY_PROMPT.format(question=question, answer=answer_text)
    )

    if None in (faithfulness, context_recall, answer_relevancy):
        logger.error(
            "[AgentB] 三維度評分有缺值（faithfulness=%s / context_recall=%s / answer_relevancy=%s）",
            faithfulness, context_recall, answer_relevancy,
        )
        return None

    return {
        "faithfulness":     faithfulness,
        "context_recall":   context_recall,
        "answer_relevancy": answer_relevancy,
    }


# DEVLOG-052: 本輪評分實際使用的 judge（供 scorecard 蓋章，分數可按判官分組不誤比）。
# 每輪評分開始時由 agent_b_scorer 節點重置；fallback_used＝四維度中任一次 Gemini 失敗退 Ollama。
_judge_usage: dict = {"provider": None, "model": None, "fallback_used": False}

_JUDGE_SYSTEM_PROMPT = "你是一位嚴謹的政府報告審核員，只回傳一個 0 到 1 的數字。"

# Keep the judge independent from drafting/QA model selection. These match the
# controlled settings of benchmark_overall_judge (its default keep_alive is 5m;
# 0 there is only the --no-cache experiment).
# keep_alive: one scoring round is 4 back-to-back calls to the same model and
# num_ctx. '0' reloaded the model before every call. Keeping it loaded does not
# starve the drafting model: when A5 or chapter review needs the VRAM, Ollama
# evicts the idle judge.
OLLAMA_JUDGE_OPTIONS = {
    'context_window': 65536, 'thinking': False, 'temperature': 0,
    'max_tokens': 32, 'seed': 101, 'reject_truncated': True, 'keep_alive': '5m',
}


def _reset_judge_usage() -> None:
    _judge_usage.clear()
    _judge_usage.update(provider=None, model=None, fallback_used=False)


def _coverage_stamp():
    calls = _judge_usage.get("calls", [])
    return {**_judge_usage.get("coverage", {}), "calls": list(calls),
            "status": "completed" if len(calls) == 4 and all(c.get("score") is not None for c in calls) else "incomplete",
            "reason": _judge_usage.get("incomplete_reason")}


def _llm_judge(prompt: str) -> Optional[float]:
    """
    共用 LLM-judge：丟一支「只回傳 0~1 數字」的 prompt，解析出分數。
    回傳 0.0~1.0 或 None（呼叫失敗 / 無法解析）。

    DEVLOG-052 供應商分流：讀 AGENT_B_LLM_PROVIDER（預設 ollama＝行為與原本相同）。
    **刻意不讀 LLM_PROVIDER**（比照 QA_LLM_PROVIDER 前例，backend/services/qa/llm.py）：
    避免 A5 產文換供應商時，評分的尺被連動偷換。
    gemini 失敗（三金鑰額度盡/斷網）→ 自動退回本地 Ollama 續評，不因雲端問題開天窗；
    兩者皆失敗才回 None（維持既有「降級進人工介入」語意）。
    """
    audit = {"prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
             "prompt_characters": len(prompt), "prompt_bytes": len(prompt.encode("utf-8")), "score": None}
    dimensions = ["faithfulness", "context_recall", "answer_relevancy", "coherence"]
    call_index = len(_judge_usage.get("calls", []))
    audit["dimension"] = dimensions[call_index] if call_index < len(dimensions) else "additional"
    _judge_usage.setdefault("calls", []).append(audit)
    if audit["prompt_bytes"] > MAX_PROMPT_BYTES:
        _judge_usage["incomplete_reason"] = "完整報告與證據超過單次評分容量；未截斷正文，本次未完成 AI 評分"
        audit["status"] = "capacity_exceeded"
        return None
    provider = os.getenv("AGENT_B_LLM_PROVIDER", "ollama").lower()
    response = None
    if provider == "gemini":
        gemini_model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
        response = call_gemini_chat(
            system_prompt=_JUDGE_SYSTEM_PROMPT,
            user_prompt=prompt,
            model=gemini_model,
        )
        if response:
            _judge_usage.update(provider="gemini", model=gemini_model)
            audit.update(provider="gemini", model=gemini_model)
        else:
            logger.warning("[AgentB] Gemini judge 不可用（額度/網路），本題退回本地 Ollama 評分")
            _judge_usage["fallback_used"] = True
    if not response:
        judge_model = os.getenv('AGENT_B_OLLAMA_MODEL', '').strip() or settings.OLLAMA_MODEL
        response = call_ollama_chat(
            system_prompt=_JUDGE_SYSTEM_PROMPT,
            user_prompt=prompt,
            model=judge_model,
            base_url=settings.OLLAMA_BASE_URL,
            timeout=settings.OLLAMA_TIMEOUT,
            **OLLAMA_JUDGE_OPTIONS,
        )
        audit['execution_config'] = dict(OLLAMA_JUDGE_OPTIONS)
        if response and _judge_usage["provider"] != "gemini":
            _judge_usage.update(provider="ollama", model=judge_model)
        if response:
            audit.update(provider="ollama", model=judge_model)
    if not response:
        audit["status"] = "unavailable"
        return None
    score = _parse_score(response.strip())
    audit.update(score=score,
                 status="scored" if score is not None else "invalid_response")
    return score


# ── Coherence 自訂評分 ────────────────────────────────────────

def _evaluate_coherence(body: str) -> Optional[float]:
    """
    使用 Ollama LLM judge 評估報告邏輯連貫性。
    回傳 0.0~1.0 或 None（失敗時）。
    """
    return _llm_judge(_COHERENCE_PROMPT.format(body=body or ""))


# Harmless wrappers around one lone scalar: markdown emphasis/code, quotes, a
# "分數：" label, a trailing full stop. They carry no second number, so they
# cannot be mistaken for reasoning. "0.9\n理由…" and "第1項…0.3" stay rejected.
_SCORE_DECORATION_RE = re.compile(r"[*`\"'「」『』]")
_SCORE_LABEL_RE = re.compile(r"^(?:分數|評分|score)\s*[:：]\s*", re.I)


def _parse_score(text: str) -> Optional[float]:
    """Only accept the requested scalar, never a number inside reasoning text."""
    cleaned = _SCORE_DECORATION_RE.sub("", text).strip()
    cleaned = _SCORE_LABEL_RE.sub("", cleaned).rstrip("。.").strip()
    match = re.fullmatch(r"(0(?:\.\d+)?|1(?:\.0+)?)", cleaned)
    if match:
        val = float(match.group())
        if 0.0 <= val <= 1.0:
            return val
    return None


# ── 加權計算 ──────────────────────────────────────────────────

def _compute_weighted_score(
    faithfulness: float,
    context_recall: float,
    answer_relevancy: float,
    coherence: float,
) -> float:
    return (
        faithfulness    * WEIGHTS["faithfulness"] +
        context_recall  * WEIGHTS["context_recall"] +
        answer_relevancy * WEIGHTS["answer_relevancy"] +
        coherence       * WEIGHTS["coherence"]
    )


# ── 單項門檻檢查 ──────────────────────────────────────────────

def _check_per_dim_thresholds(scores: dict) -> dict:
    """
    檢查各維度是否通過單項門檻。
    回傳未通過的維度字典 {dim: (score, threshold)}，空 dict 表示全部通過。
    依據：某單一關鍵項目分數極低但平均過關，會有風險
    """
    failures = {}
    for dim, score in scores.items():
        threshold = PER_DIM_THRESHOLDS.get(dim)
        if threshold is not None and score < threshold:
            failures[dim] = (score, threshold)
    return failures


# ── AI 不可用時的「未評分卡」（DEVLOG-060）────────────────────────

def _build_unavailable_scorecard(
    draft: dict,
    rule_violations: list,
    detail: str,
) -> AgentBScorecard:
    """AI judge 全掛時的 scorecard：明確標示「沒評分」，不是「評了不及格」。

    關鍵設計：
    - `overall_weighted_score = None` —— 沒有分數就是沒有分數，不塞 0.0 假裝評過。
    - `ai_quality_status = AI_QUALITY_UNAVAILABLE` → `classify_agent_b` 回 NOT_ASSESSED。
    - **`rule_violations` 照常填**：禁用詞檢查是確定性規則（rules_library），
      不依賴 AI，AI 掛了它照跑，結果也照樣要呈現給承辦人。
    """
    scorecard: AgentBScorecard = {
        "assessment_id":          _generate_assessment_id(),
        "faithfulness":           None,
        "context_recall":         None,
        "answer_relevancy":       None,
        "coherence":              None,
        "overall_weighted_score": None,
        "passing_threshold":      PASSING_THRESHOLD,
        "per_dim_thresholds":     PER_DIM_THRESHOLDS,
        "per_dim_failures":       {},
        "rule_violations":        list(rule_violations or []),
        "redo_flag":              False,
        "failed_reasons":         [],
        "agent_feedback": (
            f"AI 品質提示未執行（{detail}）。"
            "前三道固定檢查（格式驗證、資料異常、跨報累計）不依賴 AI，已照常完成；"
            "本報請由承辦人以固定檢查結果與報告內容進行人工審核。"
            + (
                f"（確定性規則另命中 {len(rule_violations)} 個禁用詞，見 rule_violations）"
                if rule_violations else ""
            )
        ),
        "ai_quality_status":      AI_QUALITY_UNAVAILABLE,
        "ai_quality_detail":      detail,
        "answer_relevancy_llm":   None,
        "rule_violation_penalty": None,
    }
    if _judge_usage["provider"]:
        scorecard["judge_provider"] = _judge_usage["provider"]
        scorecard["judge_model"] = _judge_usage["model"]
        scorecard["judge_fallback_used"] = _judge_usage["fallback_used"]
    scorecard["scoring_coverage"] = _coverage_stamp()
    scorecard["verdict"] = classify_agent_b(scorecard)
    return scorecard


def _unavailable_result(
    state: dict,
    draft: dict,
    retry_count: int,
    frozen_rubric_hash: str,
    detail: str,
) -> dict:
    """AI judge 不可用時的節點回傳值。

    仍然 `human_review_required=True`（走 A6），並掛一筆 **E015（P3）**——
    P3 不觸發 Hard Gate，所以 AI 停擺不會把流程卡死，只會留下可稽核的標記。
    """
    # 確定性規則不受 AI 死活影響，照跑
    rule_violations = check_forbidden_terms((draft or {}).get("body", ""))
    scorecard = _build_unavailable_scorecard(draft, rule_violations, detail)
    return {
        "scorecard": scorecard,
        "human_review_required": True,
        "retry_count": retry_count,
        "frozen_rubric_hash": frozen_rubric_hash,
        "active_errors": [build_unavailable_error(detail)],
    }


# ── Scorecard 建立 ────────────────────────────────────────────

def _build_scorecard(scores: dict, overall: float, redo_flag: bool, dim_failures: dict | None = None, rule_violations: list | None = None, rubric_stamp: dict | None = None, trajectory_stamp: dict | None = None, raw_scores: dict | None = None) -> AgentBScorecard:
    passing = overall >= PASSING_THRESHOLD and (not dim_failures)
    scorecard: AgentBScorecard = {
        "assessment_id":         _generate_assessment_id(),
        "faithfulness":          scores["faithfulness"],
        "context_recall":        scores["context_recall"],
        "answer_relevancy":      scores["answer_relevancy"],
        "coherence":             scores["coherence"],
        "overall_weighted_score": round(overall, 4),
        "passing_threshold":     PASSING_THRESHOLD,
        "per_dim_thresholds":    PER_DIM_THRESHOLDS,
        "per_dim_failures":      {k: {"score": v[0], "threshold": v[1]} for k, v in (dim_failures or {}).items()},
        "rule_violations":       list(rule_violations or []),
        "redo_flag":             redo_flag,
        "failed_reasons":        _build_failed_reasons(scores, dim_failures, rule_violations),
        "agent_feedback":        _build_feedback(scores, passing=passing, dim_failures=dim_failures, rule_violations=rule_violations),
    }
    # DEVLOG-004: 蓋上凍結的評分標準快照 + 指紋 + 一致性狀態（反諂媚，可稽核「用什麼尺量的」）
    if rubric_stamp:
        scorecard["rubric_snapshot"]    = rubric_stamp["rubric_snapshot"]
        scorecard["rubric_hash"]        = rubric_stamp["rubric_hash"]
        scorecard["frozen_rubric_hash"] = rubric_stamp["frozen_rubric_hash"]
        scorecard["rubric_consistency"] = rubric_stamp["rubric_consistency"]
    # DEVLOG-006: 蓋上分數軌跡 + 回歸狀態（加法式，供 KPI 看重試是否收斂 / 稽核）
    if trajectory_stamp:
        summary = trajectory_stamp["trajectory_summary"]
        scorecard["score_trajectory"]  = trajectory_stamp["score_trajectory"]
        scorecard["trajectory_status"] = summary["status"]
        scorecard["trajectory_summary"] = summary
    # DEVLOG-052: 蓋上本輪實際使用的 judge（供應商/模型/是否曾 fallback）——
    # 換判官分數分布會位移，歷史 KPI/軌跡須可按判官分組，不同判官的分數不誤比
    if _judge_usage["provider"]:
        scorecard["judge_provider"] = _judge_usage["provider"]
        scorecard["judge_model"] = _judge_usage["model"]
        scorecard["judge_fallback_used"] = _judge_usage["fallback_used"]
    # DEVLOG-060: AI 分數與確定性規則扣分分帳——answer_relevancy 是混血值，
    # 這裡把 LLM 原值與規則庫扣分各自留存，稽核時看得出哪一半是誰造成的。
    if raw_scores:
        scorecard["answer_relevancy_llm"] = raw_scores.get("answer_relevancy_llm")
        scorecard["rule_violation_penalty"] = raw_scores.get("rule_violation_penalty")
        scorecard["ai_quality_status"] = raw_scores.get("ai_quality_status")
    # DEVLOG-003: 蓋上統一判決枚舉（PASS / PASS_WITH_CONDITIONS / FAIL / NOT_ASSESSED），
    # 供 KPI / 稽核 / A6 override 判斷
    scorecard["scoring_coverage"] = _coverage_stamp()
    if scorecard["scoring_coverage"]["status"] == "completed":
        count = scorecard["scoring_coverage"].get("body_characters", 0)
        scorecard["agent_feedback"] += f"\n評分範圍：完整正文 {count:,} 字（含表格），四項評分皆已完成；尚非逐章獨立分數。"
    scorecard["verdict"] = classify_agent_b(scorecard)
    return scorecard


def _generate_assessment_id() -> str:
    """產生 ASMNT-YYYYMMDD-NNN 格式的評分 ID（序號取自作業系統的密碼學安全亂數）。"""
    import secrets
    date_str = now_taipei().strftime("%Y%m%d")
    seq = secrets.randbelow(999) + 1  # 1–999
    return f"ASMNT-{date_str}-{seq:03d}"


def _build_failed_reasons(scores: dict, dim_failures: dict | None = None, rule_violations: list | None = None) -> list:
    """列出未通過單項門檻或偏低的維度作為扣分原因"""
    reasons = []
    # 優先列出未通過單項門檻的維度
    if dim_failures:
        for dim, (score, threshold) in dim_failures.items():
            name = _DIM_NAMES.get(dim, dim)
            reasons.append(f"{name}（{dim}）未達單項門檻：{score:.2f} < {threshold:.2f}")
    # 規則庫違規
    for hit in (rule_violations or []):
        reasons.append(f"規則庫禁用詞命中「{hit['term']}」：{hit['reason']}")
    # 再列出其他偏低的維度
    for dim, score in scores.items():
        if dim not in (dim_failures or {}) and score < 0.7:
            name = _DIM_NAMES.get(dim, dim)
            reasons.append(f"{name}（{dim}）偏低：{score:.2f}")
    return reasons


def _build_feedback(scores: dict, passing: bool, dim_failures: dict | None = None, rule_violations: list | None = None) -> str:
    """產生給 A5 重寫時的說明"""
    if passing:
        return ""
    lines = []
    # 規則庫違規（最優先，因為是硬性合規問題）
    for hit in (rule_violations or []):
        lines.append(f"- 規則庫禁用詞「{hit['term']}」：{hit['reason']}，請改寫")
    # 針對未通過單項門檻的維度給出明確指引
    if dim_failures:
        for dim, (score, threshold) in dim_failures.items():
            name = _DIM_NAMES.get(dim, dim)
            lines.append(f"- {name}（{score:.2f}，門檻 {threshold:.2f}）：此維度未達單項門檻，請重點改善")
    # 其他偏低維度
    for dim, score in scores.items():
        if dim not in (dim_failures or {}) and score < 0.75:
            name = _DIM_NAMES.get(dim, dim)
            lines.append(f"- {name}（{score:.2f}）：請確認報告中相關內容有對應原始資料")
    if not lines:
        return "整體評分未達標，請重新檢視報告與原始資料的對應關係。"
    return "以下維度需改善：\n" + "\n".join(lines)
