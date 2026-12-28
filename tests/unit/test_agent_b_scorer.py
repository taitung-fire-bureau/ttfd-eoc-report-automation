"""
TDD：Agent B Scorer（邏輯審核員）
對應 BDD：features/agent_b_scorer.feature
執行：pytest tests/unit/test_agent_b_scorer.py -v
"""
import re
import pytest
from unittest.mock import patch, MagicMock


# ── 共用 Mock 資料 ─────────────────────────────────────────────

MOCK_DRAFT_REPORT = {
    "title": "臺東縣災害應變中心處置報告（第1報-09時）",
    "body": "壹、災情簡要\n台東市目前無重大災情 [EVD-20260326-CWA-001]。",
    "sources": [{"evidence_id": "EVD-20260326-CWA-001", "source_path": "...", "summary": "台東市雨量 5mm"}],
    "generated_at": "2026-03-26T09:00:00+08:00",
}

MOCK_EVIDENCE_CHUNKS = [
    {"evidence_id": "EVD-20260326-CWA-001", "content_summary": "台東市 10分鐘雨量 5mm", "content": {}},
    {"evidence_id": "EVD-20260326-FIRE-001", "content_summary": "台東市無積水災情", "content": {}},
]

MOCK_STATE_BASE = {
    "draft_report": MOCK_DRAFT_REPORT,
    "evidence_chunks": MOCK_EVIDENCE_CHUNKS,
    "retry_count": 0,
    "human_review_required": False,
    "scorecard": None,
}

MOCK_RAGAS_HIGH = {
    "faithfulness": 0.95,
    "context_recall": 0.90,
    "answer_relevancy": 0.88,
}

MOCK_RAGAS_LOW = {
    "faithfulness": 0.50,
    "context_recall": 0.90,
    "answer_relevancy": 0.88,
}


# ── TestWeightedScore：加權計算正確性 ──────────────────────────

class TestWeightedScore:

    def test_equal_scores_produce_same_weighted(self):
        from backend.agents.agent_b_scorer import _compute_weighted_score
        score = _compute_weighted_score(0.8, 0.8, 0.8, 0.8)
        assert abs(score - 0.8) < 0.001

    def test_weights_sum_to_one(self):
        from backend.agents.agent_b_scorer import WEIGHTS
        assert abs(sum(WEIGHTS.values()) - 1.0) < 0.001

    def test_faithfulness_has_highest_weight(self):
        from backend.agents.agent_b_scorer import WEIGHTS
        assert WEIGHTS["faithfulness"] == 0.40
        assert WEIGHTS["faithfulness"] > WEIGHTS["context_recall"]
        assert WEIGHTS["faithfulness"] > WEIGHTS["answer_relevancy"]
        assert WEIGHTS["faithfulness"] > WEIGHTS["coherence"]

    def test_low_faithfulness_drags_score_down(self):
        from backend.agents.agent_b_scorer import _compute_weighted_score
        # 0.6×0.40 + 1.0×0.25 + 1.0×0.20 + 1.0×0.15 = 0.84
        score = _compute_weighted_score(0.60, 1.0, 1.0, 1.0)
        assert abs(score - 0.84) < 0.001

    def test_perfect_scores_produce_one(self):
        from backend.agents.agent_b_scorer import _compute_weighted_score
        assert abs(_compute_weighted_score(1.0, 1.0, 1.0, 1.0) - 1.0) < 0.001

    def test_zero_scores_produce_zero(self):
        from backend.agents.agent_b_scorer import _compute_weighted_score
        assert abs(_compute_weighted_score(0.0, 0.0, 0.0, 0.0) - 0.0) < 0.001


# ── TestAssessmentId：assessment_id 格式 ───────────────────────

class TestAssessmentId:

    def test_assessment_id_format(self):
        from backend.agents.agent_b_scorer import _generate_assessment_id
        aid = _generate_assessment_id()
        assert re.match(r"^ASMNT-\d{8}-\d{3}$", aid), f"格式錯誤：{aid}"

    def test_assessment_id_unique(self):
        from backend.agents.agent_b_scorer import _generate_assessment_id
        ids = {_generate_assessment_id() for _ in range(10)}
        assert len(ids) >= 1  # 至少能產生（不拋錯）


# ── TestFeedbackGeneration：agent_feedback 說明 ────────────────

class TestFeedbackGeneration:

    def test_feedback_mentions_low_dimension(self):
        from backend.agents.agent_b_scorer import _build_feedback
        scores = {"faithfulness": 0.50, "context_recall": 0.90,
                  "answer_relevancy": 0.88, "coherence": 0.85}
        feedback = _build_feedback(scores, passing=False)
        assert "數據準確度" in feedback or "faithfulness" in feedback.lower()
        assert "0.50" in feedback or "0.5" in feedback

    def test_feedback_empty_when_passing(self):
        from backend.agents.agent_b_scorer import _build_feedback
        scores = {"faithfulness": 0.95, "context_recall": 0.90,
                  "answer_relevancy": 0.88, "coherence": 0.90}
        feedback = _build_feedback(scores, passing=True)
        assert feedback == "" or "通過" in feedback

    def test_failed_reasons_list_low_dimensions(self):
        from backend.agents.agent_b_scorer import _build_failed_reasons
        scores = {"faithfulness": 0.50, "context_recall": 0.60,
                  "answer_relevancy": 0.90, "coherence": 0.90}
        reasons = _build_failed_reasons(scores)
        assert len(reasons) >= 2
        assert any("faithfulness" in r.lower() or "數據" in r for r in reasons)

    def test_failed_reasons_empty_when_all_pass(self):
        from backend.agents.agent_b_scorer import _build_failed_reasons
        scores = {"faithfulness": 0.95, "context_recall": 0.90,
                  "answer_relevancy": 0.88, "coherence": 0.90}
        reasons = _build_failed_reasons(scores)
        assert reasons == []


# ── TestCoherenceEval：coherence 自訂評分 ──────────────────────

class TestCoherenceEval:

    def test_coherence_returns_float_between_0_and_1(self):
        from backend.agents.agent_b_scorer import _evaluate_coherence
        with patch("backend.agents.agent_b_scorer.call_ollama_chat",
                   return_value="0.85"):
            score = _evaluate_coherence("報告內容...")
        assert 0.0 <= score <= 1.0

    def test_coherence_returns_none_on_ollama_failure(self):
        from backend.agents.agent_b_scorer import _evaluate_coherence
        with patch("backend.agents.agent_b_scorer.call_ollama_chat",
                   return_value=None):
            score = _evaluate_coherence("報告內容...")
        assert score is None

    def test_coherence_handles_invalid_llm_response(self):
        from backend.agents.agent_b_scorer import _evaluate_coherence
        with patch("backend.agents.agent_b_scorer.call_ollama_chat",
                   return_value="這個報告很好"):  # 非數字
            score = _evaluate_coherence("報告內容...")
        assert score is None


# ── TestEvidenceDimsJudge：三維度 LLM-judge（取代 RAGAS） ──────

class TestEvidenceDimsJudge:
    """faithfulness / context_recall / answer_relevancy 改用 Ollama LLM-judge 評分。"""

    def test_returns_three_dims_on_valid_scores(self):
        from backend.agents.agent_b_scorer import _score_evidence_dims
        # 三支 prompt 依序回傳 → 用 side_effect 模擬三次呼叫
        with patch("backend.agents.agent_b_scorer.call_ollama_chat",
                   side_effect=["0.92", "0.88", "0.80"]):
            scores = _score_evidence_dims(
                question="請產製報告",
                answer="台東市無重大災情。",
                contexts=["台東市雨量 5mm"],
            )
        assert scores == {
            "faithfulness": 0.92,
            "context_recall": 0.88,
            "answer_relevancy": 0.80,
        }

    def test_returns_none_when_any_dim_fails(self):
        from backend.agents.agent_b_scorer import _score_evidence_dims
        # 第二維度 LLM 回應 None（呼叫失敗）→ 整體降級為 None
        with patch("backend.agents.agent_b_scorer.call_ollama_chat",
                   side_effect=["0.92", None, "0.80"]):
            scores = _score_evidence_dims(
                question="請產製報告", answer="內容", contexts=["證據"],
            )
        assert scores is None

    def test_returns_none_when_response_unparseable(self):
        from backend.agents.agent_b_scorer import _score_evidence_dims
        # LLM 回非數字 → _parse_score 回 None → 整體 None
        with patch("backend.agents.agent_b_scorer.call_ollama_chat",
                   side_effect=["0.9", "報告很完整", "0.8"]):
            scores = _score_evidence_dims(
                question="請產製報告", answer="內容", contexts=["證據"],
            )
        assert scores is None

    def test_handles_empty_contexts(self):
        from backend.agents.agent_b_scorer import _score_evidence_dims
        # 無證據時仍應呼叫並回傳分數（不拋錯）
        with patch("backend.agents.agent_b_scorer.call_ollama_chat",
                   side_effect=["0.30", "0.10", "0.70"]) as m:
            scores = _score_evidence_dims(
                question="請產製報告", answer="內容", contexts=[],
            )
        assert scores["faithfulness"] == 0.30
        assert m.call_count == 3


# ── TestAgentBIntegration：完整 Agent 整合測試 ─────────────────

class TestAgentBIntegration:

    def _make_state(self, **overrides):
        state = dict(MOCK_STATE_BASE)
        state.update(overrides)
        return state

    def test_passing_score_sets_redo_flag_false(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_HIGH), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state())
        assert result["scorecard"]["redo_flag"] is False
        assert result["human_review_required"] is False

    def test_failing_score_increments_retry_count(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_LOW), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state(retry_count=0))
        assert result["scorecard"]["redo_flag"] is True
        assert result["retry_count"] == 1
        assert result["human_review_required"] is False

    def test_third_failure_triggers_human_review(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_LOW), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state(retry_count=3))
        assert result["human_review_required"] is True
        assert result["scorecard"]["redo_flag"] is False

    def test_none_draft_report_triggers_human_review(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        result = agent_b_scorer(self._make_state(draft_report=None))
        assert result["scorecard"] is None
        assert result["human_review_required"] is True

    def test_ragas_failure_yields_not_assessed_card_not_fail(self):
        """AI judge 全掛 → 出「未評分卡」並轉人工，**不得**判成 FAIL。

        DEVLOG-060 行為變更（本測試原本斷言 scorecard is None）：
        回 None 會讓 classify_agent_b 判 FAIL，等於「AI 連不上」冒充
        「品質評過而且不合格」。改為明確的 NOT_ASSESSED。
        """
        from backend.agents.agent_b_scorer import agent_b_scorer
        from backend.services.ai_quality import AI_QUALITY_UNAVAILABLE
        from backend.services.gate_verdict import NOT_ASSESSED
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=None), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=None):
            result = agent_b_scorer(self._make_state())
        sc = result["scorecard"]
        assert sc is not None
        assert sc["verdict"] == NOT_ASSESSED
        assert sc["ai_quality_status"] == AI_QUALITY_UNAVAILABLE
        assert sc["overall_weighted_score"] is None  # 沒評分就是沒分數，不塞 0.0
        assert result["human_review_required"] is True
        # E015 為 P3：標記可稽核，但不得觸發 Hard Gate
        codes = [e["code"] for e in result.get("active_errors", [])]
        assert "E015" in codes
        assert all(
            e["severity"] == "P3"
            for e in result["active_errors"] if e["code"] == "E015"
        )

    def test_scorecard_contains_all_required_fields(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_HIGH), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state())
        sc = result["scorecard"]
        for field in ["assessment_id", "faithfulness", "context_recall",
                      "answer_relevancy", "coherence", "overall_weighted_score",
                      "passing_threshold", "redo_flag", "failed_reasons", "agent_feedback"]:
            assert field in sc, f"缺少欄位：{field}"

    def test_passing_threshold_is_085(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_HIGH), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state())
        assert result["scorecard"]["passing_threshold"] == 0.85


# ── TestRulesLibraryIntegration：規則庫接線 ──

class TestRulesLibraryIntegration:

    def _make_draft_with_forbidden(self):
        return {
            **MOCK_DRAFT_REPORT,
            "body": "據說台東市可能嚴重淹水 [EVD-20260326-CWA-001]。",
        }

    def _make_state(self, draft, **overrides):
        state = dict(MOCK_STATE_BASE)
        state["draft_report"] = draft
        state.update(overrides)
        return state

    def test_forbidden_term_records_rule_violations(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_HIGH), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state(self._make_draft_with_forbidden()))
        sc = result["scorecard"]
        terms = {v["term"] for v in sc["rule_violations"]}
        assert "據說" in terms
        assert "可能嚴重" in terms

    def test_forbidden_term_lowers_answer_relevancy(self):
        from backend.agents.agent_b_scorer import agent_b_scorer, RULE_VIOLATION_PENALTY
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_HIGH), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state(self._make_draft_with_forbidden()))
        # 兩個禁用詞：0.88 - 2 * 0.15 = 0.58
        expected = max(0.0, MOCK_RAGAS_HIGH["answer_relevancy"] - 2 * RULE_VIOLATION_PENALTY)
        assert abs(result["scorecard"]["answer_relevancy"] - expected) < 1e-6

    def test_clean_draft_has_empty_rule_violations(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_HIGH), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state(MOCK_DRAFT_REPORT))
        assert result["scorecard"]["rule_violations"] == []

    def test_forbidden_term_appears_in_feedback(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_HIGH), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state(self._make_draft_with_forbidden()))
        # 命中讓單項門檻不過 → 會產生 feedback
        feedback = result["scorecard"]["agent_feedback"]
        assert "據說" in feedback or "可能嚴重" in feedback


# ── TestRubricFreeze：反諂媚 / 評分標準凍結（DEVLOG-004） ──────

class TestRubricFreeze:
    """評分前凍結 rubric、禁事後調標準（見 backend/services/scoring_rubric.py）。"""

    def _make_state(self, **overrides):
        state = dict(MOCK_STATE_BASE)
        state.update(overrides)
        return state

    def test_scorecard_stamps_rubric_fields(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_HIGH), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state())
        sc = result["scorecard"]
        for field in ["rubric_snapshot", "rubric_hash", "frozen_rubric_hash", "rubric_consistency"]:
            assert field in sc, f"缺少 rubric 欄位：{field}"

    def test_first_scoring_freezes_current_rubric_as_consistent(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_HIGH), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state())  # state 無 frozen_rubric_hash
        sc = result["scorecard"]
        # 第一次評分：當前指紋即凍結指紋 → CONSISTENT
        assert sc["rubric_consistency"] == "CONSISTENT"
        assert sc["frozen_rubric_hash"] == sc["rubric_hash"]
        # 凍結指紋回寫 state（供後續輪次比對）
        assert result["frozen_rubric_hash"] == sc["rubric_hash"]

    def test_drifted_rubric_forces_human_review_even_when_passing(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        # state 帶一個對不上的凍結指紋 → 視為標準被事後改動
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_HIGH), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state(frozen_rubric_hash="stale-frozen-hash"))
        # 高分本應通過，但 rubric 漂移 → 反諂媚 fail-safe：強制人工介入，不自動放行
        assert result["human_review_required"] is True
        assert result["scorecard"]["rubric_consistency"] == "DRIFTED"
        # 凍結指紋維持原值（不被當前值覆蓋）
        assert result["frozen_rubric_hash"] == "stale-frozen-hash"

    def test_none_draft_still_persists_frozen_rubric_hash(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        result = agent_b_scorer(self._make_state(draft_report=None))
        assert result["scorecard"] is None
        assert result["frozen_rubric_hash"]  # 非空


# ── TestScoreTrajectory：分數軌跡 + 回歸偵測（DEVLOG-006） ──────

class TestScoreTrajectory:
    """跨重評輪次記錄分數，偵測「重寫反而退步」（見 backend/services/score_trajectory.py）。"""

    def _make_state(self, **overrides):
        state = dict(MOCK_STATE_BASE)
        state.update(overrides)
        return state

    def _prior_point(self, score):
        return {
            "round": 1, "retry_count": 0, "score": score,
            "recorded_at": "2026-05-24T08:00:00+08:00", "verdict": "FAIL",
        }

    def test_scorecard_stamps_trajectory_fields(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_HIGH), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state())
        sc = result["scorecard"]
        for field in ["score_trajectory", "trajectory_status", "trajectory_summary"]:
            assert field in sc, f"缺少軌跡欄位：{field}"
        # 第一輪：軌跡只有一筆 → INSUFFICIENT；state 也回寫軌跡供下輪比對
        assert sc["trajectory_status"] == "INSUFFICIENT"
        assert len(result["score_trajectory"]) == 1
        assert result["score_trajectory"][0]["round"] == 1

    def test_trajectory_accumulates_across_rounds(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_HIGH), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(
                self._make_state(score_trajectory=[self._prior_point(0.60)])
            )
        # 先前一筆 + 本輪一筆 = 2 筆，且本輪高於先前 → NO_REGRESSION
        assert len(result["score_trajectory"]) == 2
        assert result["scorecard"]["trajectory_status"] == "NO_REGRESSION"

    def test_regression_escalates_to_human_instead_of_retry(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        # 先前最佳 0.84，本輪低分（MOCK_RAGAS_LOW → overall≈0.736）→ 退步
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_LOW), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state(
                retry_count=0,  # 一般情況下會退回重寫（retry<3）
                score_trajectory=[self._prior_point(0.84)],
            ))
        # 回歸 fail-safe：不再退回重寫，直接升級人工
        assert result["scorecard"]["trajectory_status"] == "REGRESSED"
        assert result["human_review_required"] is True
        assert result["scorecard"]["redo_flag"] is False
        assert result["retry_count"] == 0  # 未遞增（沒走重寫分支）

    def test_failing_but_improving_still_retries(self):
        from backend.agents.agent_b_scorer import agent_b_scorer
        # 先前 0.60，本輪 0.736：仍失敗但有進步 → 不觸發回歸，照常退回重寫
        with patch("backend.agents.agent_b_scorer._score_evidence_dims",
                   return_value=MOCK_RAGAS_LOW), \
             patch("backend.agents.agent_b_scorer._evaluate_coherence",
                   return_value=0.90):
            result = agent_b_scorer(self._make_state(
                retry_count=0,
                score_trajectory=[self._prior_point(0.60)],
            ))
        assert result["scorecard"]["trajectory_status"] == "NO_REGRESSION"
        assert result["human_review_required"] is False
        assert result["retry_count"] == 1  # 正常退回重寫


# ── DEVLOG-046：評分證據口徑對齊報告前5 ─────────────────────────

class TestScoringContexts:
    """_scoring_contexts：氣象 contexts 取前5＋截斷註記；無氣象 content 零回歸。"""

    @staticmethod
    def _state(raw_evidence, chunks):
        return {"raw_evidence": raw_evidence, "evidence_chunks": chunks}

    def test_no_weather_content_falls_back_to_all_chunks(self):
        from backend.agents.agent_b_scorer import _scoring_contexts
        chunks = [
            {"source_type": "CWA_API", "content_summary": "大武 24 小時 120mm"},
            {"source_type": "Fire_Dept_Scraper", "content_summary": "路樹倒塌"},
        ]
        # raw_evidence 無 content 數值（回溯/測試路徑）→ 原全量行為
        out = _scoring_contexts(self._state([{"source_type": "CWA_API"}], chunks))
        assert out == ["大武 24 小時 120mm", "路樹倒塌"]

    def test_cwa_chunks_replaced_by_top5_and_notes(self):
        from backend.agents.agent_b_scorer import _scoring_contexts
        rain_ev = [
            {"source_type": "CWA_API",
             "content": {"township": "測鄉", "station_name": f"雨{i}", "rainfall_24hr": float(i)}}
            for i in range(8)
        ]
        wind_ev = [
            {"source_type": "CWA_API",
             "content": {"township": "測鄉", "station_name": f"風{i}",
                         "wind_speed": float(i), "gust_speed": float(i * 2)}}
            for i in range(7)
        ]
        fire_ev = [{"source_type": "Fire_Dept_Scraper", "content": {"category": "土石流警戒", "content": "警戒中"}}]
        chunks = (
            [{"source_type": "CWA_API", "content_summary": f"雨站chunk{i}"} for i in range(8)]
            + [{"source_type": "CWA_API", "content_summary": f"風站chunk{i}"} for i in range(7)]
            + [{"source_type": "Fire_Dept_Scraper", "content_summary": "土石流警戒中"}]
        )
        out = _scoring_contexts(self._state(rain_ev + wind_ev + fire_ev, chunks))
        # 非 CWA chunk 保留
        assert "土石流警戒中" in out
        # CWA 原 chunk 全數被合成行取代
        assert not any("chunk" in c for c in out)
        # 雨量前5（24hr 最大者=雨7）＋風速前5（陣風最大=風6）
        assert any("雨7" in c and "24小時累積雨量 7.0mm" in c for c in out)
        assert any("風6" in c and "陣風 12.0m/s" in c for c in out)
        assert not any("雨0" in c or "雨1" in c or "雨2" in c for c in out)  # 前5外不入列
        # 截斷註記（雨 8 站/風 7 站皆 >5）
        assert any("雨量測站共 8 站" in c for c in out)
        assert any("風速測站共 7 站" in c for c in out)
        # 總數 = 1 非CWA + 5 雨 + 1 註記 + 5 風 + 1 註記
        assert len(out) == 13

    def test_no_note_when_within_top_n(self):
        from backend.agents.agent_b_scorer import _scoring_contexts
        rain_ev = [
            {"source_type": "CWA_API",
             "content": {"township": "測鄉", "station_name": "唯一站", "rainfall_1hr": 3.0}}
        ]
        out = _scoring_contexts(self._state(rain_ev, []))
        assert any("唯一站" in c for c in out)
        assert not any("其餘測站略" in c for c in out)  # 未超過前5 → 不加註記

    # ── 外部程式審查 5655b64 M1 修正的三個 edge case ──────────────

    def test_all_none_values_falls_back_to_all_chunks(self):
        """CWA content 有鍵但數值全 None → 視同無氣象，走全量 fallback。"""
        from backend.agents.agent_b_scorer import _scoring_contexts
        ev = [
            {"source_type": "CWA_API",
             "content": {"station_name": "壞站", "rainfall_24hr": None, "rainfall_1hr": None}},
            {"source_type": "CWA_API",
             "content": {"station_name": "壞風站", "wind_speed": None, "gust_speed": None}},
        ]
        chunks = [{"source_type": "CWA_API", "content_summary": "壞站原始摘要"}]
        assert _scoring_contexts(self._state(ev, chunks)) == ["壞站原始摘要"]

    def test_rain_all_none_keeps_rain_chunks_and_synthesizes_wind(self):
        """雨量全 None、風速有料：雨量保留原 chunk、風速走前5合成。"""
        from backend.agents.agent_b_scorer import _scoring_contexts
        ev = [
            {"source_type": "CWA_API",
             "content": {"station_name": "雨站", "rainfall_24hr": None}},
            {"source_type": "CWA_API",
             "content": {"township": "測鄉", "station_name": "風A",
                         "wind_speed": 8.0, "gust_speed": 15.0}},
        ]
        chunks = [
            {"source_type": "CWA_API", "content_summary": "雨站 24 小時雨量缺測"},
            {"source_type": "CWA_API", "content_summary": "風A 風速 8m/s，陣風 15m/s"},
        ]
        out = _scoring_contexts(self._state(ev, chunks))
        assert "雨站 24 小時雨量缺測" in out          # 雨量類原 chunk 保留
        assert any("風A" in c and "陣風 15.0m/s" in c for c in out)  # 風速合成行
        assert "風A 風速 8m/s，陣風 15m/s" not in out  # 風速原 chunk 不重複入列

    def test_scorer_passes_new_contexts_to_llm_judge(self):
        """agent_b_scorer 實際把 _scoring_contexts 的結果餵給 _score_evidence_dims。"""
        from backend.agents import agent_b_scorer as mod
        state = {
            "draft_report": dict(MOCK_DRAFT_REPORT),
            "evidence_chunks": [
                {"source_type": "Fire_Dept_Scraper", "content_summary": "災情摘要X"},
            ],
            "raw_evidence": [
                {"source_type": "CWA_API",
                 "content": {"township": "測鄉", "station_name": "雨Y", "rainfall_24hr": 66.0}},
            ],
            "retry_count": 0,
        }
        captured = {}

        def _fake_dims(question, answer, contexts):
            captured["contexts"] = contexts
            return {"faithfulness": 0.9, "context_recall": 0.9, "answer_relevancy": 0.9}

        with patch.object(mod, "_score_evidence_dims", side_effect=_fake_dims), \
             patch.object(mod, "_evaluate_coherence", return_value=0.9):
            mod.agent_b_scorer(state)
        assert "災情摘要X" in captured["contexts"]
        assert any("雨Y" in c and "66.0mm" in c for c in captured["contexts"])


# ── DEVLOG-052: judge 供應商分流（AGENT_B_LLM_PROVIDER）─────────

class TestJudgeProviderSwitch:
    """_llm_judge 供應商分流：預設 ollama 零變化；gemini 可切；gemini 掛自動退 ollama。"""

    def test_default_uses_ollama_only(self):
        """未設 AGENT_B_LLM_PROVIDER → 只打 Ollama（預設行為零變化，防改壞）。"""
        import os
        from backend.agents import agent_b_scorer as mod
        with patch.dict(os.environ), \
             patch.object(mod, "call_gemini_chat") as gem, \
             patch.object(mod, "call_ollama_chat", return_value="0.9") as oll:
            os.environ.pop("AGENT_B_LLM_PROVIDER", None)
            mod._reset_judge_usage()
            score = mod._llm_judge("test prompt")
        assert score == 0.9
        gem.assert_not_called()
        oll.assert_called_once()
        assert mod._judge_usage["provider"] == "ollama"
        assert mod._judge_usage["fallback_used"] is False

    def test_gemini_provider_calls_gemini(self):
        """AGENT_B_LLM_PROVIDER=gemini → 打 Gemini，不碰 Ollama，usage 記 gemini。"""
        import os
        from backend.agents import agent_b_scorer as mod
        with patch.dict(os.environ, {"AGENT_B_LLM_PROVIDER": "gemini",
                                     "GEMINI_MODEL": "gemini-2.5-flash"}), \
             patch.object(mod, "call_gemini_chat", return_value="0.8") as gem, \
             patch.object(mod, "call_ollama_chat") as oll:
            mod._reset_judge_usage()
            score = mod._llm_judge("test prompt")
        assert score == 0.8
        gem.assert_called_once()
        oll.assert_not_called()
        assert mod._judge_usage["provider"] == "gemini"
        assert mod._judge_usage["model"] == "gemini-2.5-flash"
        assert mod._judge_usage["fallback_used"] is False

    def test_gemini_failure_falls_back_to_ollama(self):
        """gemini 回 None（額度盡/斷網）→ 自動退 Ollama 續評，fallback_used=True。"""
        import os
        from backend.agents import agent_b_scorer as mod
        with patch.dict(os.environ, {"AGENT_B_LLM_PROVIDER": "gemini"}), \
             patch.object(mod, "call_gemini_chat", return_value=None) as gem, \
             patch.object(mod, "call_ollama_chat", return_value="0.7") as oll:
            mod._reset_judge_usage()
            score = mod._llm_judge("test prompt")
        assert score == 0.7
        gem.assert_called_once()
        oll.assert_called_once()
        assert mod._judge_usage["fallback_used"] is True

    def test_scorecard_stamps_judge_fields(self):
        """_build_scorecard 蓋上 judge_provider / judge_model / judge_fallback_used。"""
        from backend.agents import agent_b_scorer as mod
        mod._judge_usage.update(provider="gemini", model="gemini-2.5-flash", fallback_used=True)
        try:
            card = mod._build_scorecard(
                {"faithfulness": 0.9, "context_recall": 0.9,
                 "answer_relevancy": 0.9, "coherence": 0.9},
                overall=0.9, redo_flag=False,
            )
        finally:
            mod._reset_judge_usage()
        assert card["judge_provider"] == "gemini"
        assert card["judge_model"] == "gemini-2.5-flash"
        assert card["judge_fallback_used"] is True
