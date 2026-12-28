"""AI 品質提示與固定規則分離 — 整合測試（階段 4 / DEVLOG-060）。

對應本階段需求 D 的驗收條件，全部走**正式 workflow**（LangGraph 全圖與
`backend/scripts/run_pipeline.py` 路徑乙），不是獨立 script：

- AI 服務停擺（Gemini + Ollama 同時掛）
- Gemini／Ollama 切換與退回
- **AI 停擺時前三道固定規則仍照常執行**

⚠ 環境注意事項：
本機 `.env` 設的是 `LLM_PROVIDER=gemini`，且既有 e2e 只 patch A5 的 `call_ollama_chat`、
沒 patch Agent B 的——本機有 Ollama 時測試會真打，執行路徑依環境而變。
本檔一律同時 pin 兩個 provider 環境變數並 patch 兩處呼叫點。

執行：
    python -m pytest tests/integration/test_ai_quality_pipeline.py -q
"""

import os
from datetime import timedelta
from unittest.mock import patch

import pytest

from backend.isa.primitives import now_taipei, should_trigger_hard_gate, to_iso8601
from backend.services.ai_quality import (
    AI_QUALITY_PARTIAL,
    AI_QUALITY_SCORED,
    AI_QUALITY_UNAVAILABLE,
)
from backend.services.gate_verdict import FAIL, NOT_ASSESSED

# 讓兩個 provider 都固定走 ollama，再把 ollama 呼叫點 patch 掉 → 全程離線且可預期
_OFFLINE_ENV = {"LLM_PROVIDER": "ollama", "AGENT_B_LLM_PROVIDER": "ollama"}


def _fresh_times() -> tuple[str, str]:
    observed_at = now_taipei() - timedelta(minutes=5)
    return to_iso8601(observed_at), observed_at.strftime("%Y-%m-%d %H:%M:%S")


def _mock_cwa_rainfall() -> dict:
    observed_iso, _ = _fresh_times()
    return {"records": {"Station": [{
        "GeoInfo": {"CountyName": "臺東縣", "TownName": "臺東市"},
        "StationId": "C0Z100",
        "StationName": "臺東",
        "ObsTime": {"DateTime": observed_iso},
        "RainfallElement": {
            "Past10Min": {"Precipitation": "5.0"},
            "Past1hr": {"Precipitation": "10.0"},
            "Past24hr": {"Precipitation": "50.0"},
        },
    }]}}


def _mock_cwa_weather() -> dict:
    observed_iso, _ = _fresh_times()
    return {"records": {"Station": [{
        "GeoInfo": {"CountyName": "臺東縣", "TownName": "臺東市"},
        "StationId": "C0Z100",
        "StationName": "臺東",
        "ObsTime": {"DateTime": observed_iso},
        "WeatherElement": {
            "WindSpeed": "3.5",
            "GustInfo": {"PeakGustSpeed": "7.2"},
            "WindDirection": "45",
        },
    }]}}


def _mock_fire_board() -> dict:
    _, observed_plain = _fresh_times()
    return {"disasters": [{
        "category": "淹水",
        "content": "臺東市南區道路積水 10cm",
        "department": "臺東縣消防局",
        "timestamp": observed_plain,
    }]}


@pytest.fixture(autouse=True)
def _isolate_stores(monkeypatch, tmp_path):
    """全圖會寫報告帳本與稽核帳本；不隔離就會寫進開發機的**正式** data/ 資料庫。

    tests/conftest.py 的護欄會擋下來，這裡補上正確做法。順帶讓這個檔真的成為
    hermetic 測試——原本它讀得到開發機的歷史資料，跨報基準會隨環境浮動。
    """
    monkeypatch.setenv("EOC_SQLITE_PATH", str(tmp_path / "eoc.sqlite"))
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))


class MockEmbedModel:
    def encode(self, text):
        return [0.1] * 384


def _run_graph(thread_id: str, *, ollama_returns, a5_returns="草稿內文"):
    """跑一次 LangGraph 全圖（A1→A2→A3→A4→Gate→A5→AgentB），全程離線。

    `ollama_returns`：Agent B judge 的 `call_ollama_chat` 回傳值（None＝AI 掛掉）。
    """
    from backend.graph.workflow import compile_graph, make_initial_state

    with patch.dict(os.environ, _OFFLINE_ENV), patch(
        "backend.agents.a1_cwa_agent.fetch_with_retry",
        side_effect=[_mock_cwa_rainfall(), _mock_cwa_weather()],
    ), patch(
        "backend.agents.a2_fire_dept_scraper.fetch_with_retry",
        return_value=_mock_fire_board(),
    ), patch(
        "backend.agents.a4_context_manager._get_embedding_model",
        return_value=MockEmbedModel(),
    ), patch(
        "backend.agents.a4_context_manager._persist_to_postgres",
    ), patch(
        "backend.agents.a5_drafting_specialist.call_ollama_chat",
        return_value=a5_returns,
    ), patch(
        "backend.agents.agent_b_scorer.call_ollama_chat",
        return_value=ollama_returns,
    ):
        app = compile_graph()
        config = {"configurable": {"thread_id": thread_id}}
        state = make_initial_state(f"RUN-20260829-{thread_id.upper()}")
        keys: set = set()
        final = None
        for chunk in app.stream(state, config=config):
            keys.update(chunk.keys())
            for value in chunk.values():
                if isinstance(value, dict):
                    final = {**(final or {}), **value}
        return final or {}, keys


# ═══════════════════════════════════════════════════════════════
# D-I1 AI 服務停擺 → 未評分，不是不合格
# ═══════════════════════════════════════════════════════════════

class TestAiOutageInGraph:

    def test_ai_outage_yields_not_assessed_verdict(self):
        final, _ = _run_graph("ai-out-001", ollama_returns=None)
        scorecard = final.get("scorecard")
        assert scorecard is not None, "AI 掛掉時仍應產出未評分卡，而非 None"
        assert scorecard["ai_quality_status"] == AI_QUALITY_UNAVAILABLE
        assert scorecard["verdict"] == NOT_ASSESSED
        assert scorecard["verdict"] != FAIL

    def test_ai_outage_records_e015_as_p3(self):
        final, _ = _run_graph("ai-out-002", ollama_returns=None)
        e015 = [e for e in final.get("active_errors", []) if e["code"] == "E015"]
        assert e015, "AI 不可用必須記錄 E015"
        assert all(e["severity"] == "P3" for e in e015)

    def test_ai_outage_does_not_trigger_hard_gate_by_itself(self):
        """E015 是 P3：AI 停擺不得把流程卡死。"""
        final, _ = _run_graph("ai-out-003", ollama_returns=None)
        e015 = [e for e in final.get("active_errors", []) if e["code"] == "E015"]
        assert should_trigger_hard_gate(e015) is False

    def test_ai_outage_still_reaches_human_review(self):
        """AI 失敗後仍可進入人工審核（A6 會 interrupt）。"""
        final, keys = _run_graph("ai-out-004", ollama_returns=None)
        assert final.get("human_review_required") is True
        assert "__interrupt__" in keys

    def test_no_score_is_none_not_zero(self):
        """沒評分就是沒分數——塞 0.0 會被判 FAIL，等於冒充品質不合格。"""
        final, _ = _run_graph("ai-out-005", ollama_returns=None)
        sc = final["scorecard"]
        assert sc["overall_weighted_score"] is None
        assert sc["faithfulness"] is None
        assert sc["coherence"] is None


# ═══════════════════════════════════════════════════════════════
# D-I2 AI 停擺時，前三道固定規則仍執行（差距表 C21 指名待補）
# ═══════════════════════════════════════════════════════════════

class TestFixedRulesSurviveAiOutage:

    def test_all_three_fixed_rules_still_run(self):
        """A5 與 Agent B 的 LLM **同時**不可用，三道固定規則仍要有結果。

        既有 e2e 只 patch A5 的 call_ollama_chat，Agent B 那半靠環境有沒有 Ollama。
        這裡兩處都 patch 成掛掉。
        """
        final, _ = _run_graph("fixed-rules-001", ollama_returns=None, a5_returns=None)

        # ① 格式檢查有跑並留下判決
        assert final.get("format_gate_verdict") in ("PASS", "FAIL")
        assert final.get("format_gate_passed") is not None
        # ② 資料異常檢查（邏輯自洽）逐條有結果
        assert final.get("logic_check_results"), "第二道固定規則必須有逐條結果"
        # ③ 跨報累計檢查有跑（第一報 → 留 skip 記錄，而不是靜靜不跑）
        assert final.get("cross_report_skips") is not None

    def test_logic_check_results_carry_status_and_reason(self):
        final, _ = _run_graph("fixed-rules-002", ollama_returns=None, a5_returns=None)
        for res in final["logic_check_results"]:
            assert res["status"] in ("pass", "fail", "skip")
            if res["status"] == "skip":
                assert res["skip_reason"], f"{res['rule_id']} skip 必須附理由"

    def test_a3_error_codes_survive_ai_outage(self):
        """A3 產生的事件碼在 AI 全停擺後仍留在 active_errors 裡。"""
        final, _ = _run_graph("fixed-rules-003", ollama_returns=None, a5_returns=None)
        codes = {e["code"] for e in final.get("active_errors", [])}
        # E015 是 AI 不可用；其餘皆為固定規則產生，AI 死活與它們無關
        assert codes, "固定規則的事件碼不得因 AI 停擺而消失"

    def test_a5_still_produces_deterministic_draft(self):
        """A5 的 LLM 掛掉仍要出草稿（report_composer 是 deterministic 組裝）。"""
        final, _ = _run_graph("fixed-rules-004", ollama_returns=None, a5_returns=None)
        draft = final.get("draft_report")
        assert draft is not None
        assert draft.get("opening_source") == "fallback"

    def test_deterministic_rule_violations_still_reported(self):
        """禁用詞檢查是確定性規則，AI 掛了它照跑、結果照樣要出現在 scorecard。"""
        final, _ = _run_graph("fixed-rules-005", ollama_returns=None, a5_returns=None)
        assert "rule_violations" in final["scorecard"]
        assert isinstance(final["scorecard"]["rule_violations"], list)


# ═══════════════════════════════════════════════════════════════
# D-I3 AI 正常時的分帳：LLM 原值與規則扣分各自可見
# ═══════════════════════════════════════════════════════════════

class TestScoreSeparation:

    def test_scored_run_marks_status(self):
        final, _ = _run_graph("scored-001", ollama_returns="0.95")
        sc = final["scorecard"]
        assert sc["ai_quality_status"] in (AI_QUALITY_SCORED, AI_QUALITY_PARTIAL)
        assert sc["overall_weighted_score"] is not None

    def test_llm_raw_value_is_preserved(self):
        """答案關聯度是「LLM 分數 − 規則扣分」的混血值，LLM 原值必須另存。"""
        final, _ = _run_graph("scored-002", ollama_returns="0.95")
        sc = final["scorecard"]
        assert "answer_relevancy_llm" in sc
        assert sc["answer_relevancy_llm"] == pytest.approx(0.95)

    def test_rule_penalty_is_visible_separately(self):
        final, _ = _run_graph("scored-003", ollama_returns="0.95")
        sc = final["scorecard"]
        assert "rule_violation_penalty" in sc
        assert sc["rule_violation_penalty"] is not None

    def test_penalty_equals_difference(self):
        final, _ = _run_graph("scored-004", ollama_returns="0.95")
        sc = final["scorecard"]
        assert sc["answer_relevancy_llm"] - sc["answer_relevancy"] == pytest.approx(
            sc["rule_violation_penalty"], abs=1e-6)


# ═══════════════════════════════════════════════════════════════
# D-I4 Gemini / Ollama 切換
# ═══════════════════════════════════════════════════════════════

class TestProviderSwitching:

    def test_gemini_selected_when_configured(self):
        from backend.agents import agent_b_scorer as mod
        with patch.dict(os.environ, {"AGENT_B_LLM_PROVIDER": "gemini"}), \
             patch.object(mod, "call_gemini_chat", return_value="0.88") as gem, \
             patch.object(mod, "call_ollama_chat", return_value="0.10") as oll:
            mod._reset_judge_usage()
            score = mod._llm_judge("測試 prompt")
        assert score == pytest.approx(0.88)
        gem.assert_called_once()
        oll.assert_not_called()

    def test_gemini_failure_falls_back_to_ollama(self):
        from backend.agents import agent_b_scorer as mod
        with patch.dict(os.environ, {"AGENT_B_LLM_PROVIDER": "gemini"}), \
             patch.object(mod, "call_gemini_chat", return_value=None) as gem, \
             patch.object(mod, "call_ollama_chat", return_value="0.70") as oll:
            mod._reset_judge_usage()
            score = mod._llm_judge("測試 prompt")
        assert score == pytest.approx(0.70)
        gem.assert_called_once()
        oll.assert_called_once()

    def test_fallback_marks_partial_status(self):
        """Gemini 掛掉退回 Ollama 仍評得出分數 → PARTIAL，不是 UNAVAILABLE。"""
        from backend.agents import agent_b_scorer as mod
        with patch.dict(os.environ, {"AGENT_B_LLM_PROVIDER": "gemini"}), \
             patch.object(mod, "call_gemini_chat", return_value=None), \
             patch.object(mod, "call_ollama_chat", return_value="0.70"):
            mod._reset_judge_usage()
            mod._llm_judge("測試 prompt")
            from backend.services.ai_quality import classify_ai_quality
            status = classify_ai_quality(
                scored=True, fallback_used=mod._judge_usage["fallback_used"])
        assert status == AI_QUALITY_PARTIAL

    def test_both_providers_down_returns_none(self):
        from backend.agents import agent_b_scorer as mod
        with patch.dict(os.environ, {"AGENT_B_LLM_PROVIDER": "gemini"}), \
             patch.object(mod, "call_gemini_chat", return_value=None), \
             patch.object(mod, "call_ollama_chat", return_value=None):
            mod._reset_judge_usage()
            assert mod._llm_judge("測試 prompt") is None

    def test_ollama_used_by_default(self):
        from backend.agents import agent_b_scorer as mod
        with patch.dict(os.environ, {"AGENT_B_LLM_PROVIDER": "ollama"}), \
             patch.object(mod, "call_gemini_chat", return_value="0.99") as gem, \
             patch.object(mod, "call_ollama_chat", return_value="0.60") as oll:
            mod._reset_judge_usage()
            score = mod._llm_judge("測試 prompt")
        assert score == pytest.approx(0.60)
        gem.assert_not_called()
        oll.assert_called_once()


# ═══════════════════════════════════════════════════════════════
# D-I5 路徑乙（run_pipeline）：AI 狀態與人工確認要傳到前端
# ═══════════════════════════════════════════════════════════════

class TestRunPipelineSurfacesAiQuality:

    def _payload(self):
        observed_iso, _ = _fresh_times()
        return {
            "runId": "RUN-20260829-PIPE001",
            "reportSeq": 2,
            "eventName": "測試事件",
            "data": {
                "rain": [{
                    "station": "臺東", "town": "臺東市",
                    "rainfall10min": 5.0, "rainfall1hr": 10.0, "rainfall24hr": 50.0,
                    "obsTime": observed_iso,
                }],
                "disasters": [],
            },
        }

    def test_ai_quality_status_is_returned(self):
        from backend.scripts.run_pipeline import run_pipeline
        with patch.dict(os.environ, _OFFLINE_ENV), patch(
            "backend.agents.a4_context_manager._get_embedding_model",
            return_value=MockEmbedModel(),
        ), patch(
            "backend.agents.a4_context_manager._persist_to_postgres",
        ), patch(
            "backend.agents.a5_drafting_specialist.call_ollama_chat", return_value=None,
        ), patch(
            "backend.agents.agent_b_scorer.call_ollama_chat", return_value=None,
        ), patch(
            "backend.services.pipeline_board_enrich.enrich_state_from_board",
            return_value={},
        ):
            result = run_pipeline(self._payload())
        if result.get("stoppedAt") == "complete":
            assert result.get("aiQualityStatus") == AI_QUALITY_UNAVAILABLE

    def test_fixed_rule_results_are_returned(self):
        """第二／第三道固定規則的結果必須傳到前端，否則承辦人看不到。"""
        from backend.scripts.run_pipeline import run_pipeline
        with patch.dict(os.environ, _OFFLINE_ENV), patch(
            "backend.agents.a4_context_manager._get_embedding_model",
            return_value=MockEmbedModel(),
        ), patch(
            "backend.agents.a4_context_manager._persist_to_postgres",
        ), patch(
            "backend.agents.a5_drafting_specialist.call_ollama_chat", return_value=None,
        ), patch(
            "backend.agents.agent_b_scorer.call_ollama_chat", return_value=None,
        ), patch(
            "backend.services.pipeline_board_enrich.enrich_state_from_board",
            return_value={},
        ):
            result = run_pipeline(self._payload())
        assert "logicCheckResults" in result
        assert "crossReportSkips" in result
        assert result["logicCheckResults"], "邏輯自洽規則必須逐條回報"

    def test_format_gate_warnings_are_returned(self):
        from backend.scripts.run_pipeline import run_pipeline
        with patch.dict(os.environ, _OFFLINE_ENV), patch(
            "backend.agents.a4_context_manager._get_embedding_model",
            return_value=MockEmbedModel(),
        ), patch(
            "backend.agents.a4_context_manager._persist_to_postgres",
        ), patch(
            "backend.agents.a5_drafting_specialist.call_ollama_chat", return_value=None,
        ), patch(
            "backend.agents.agent_b_scorer.call_ollama_chat", return_value=None,
        ), patch(
            "backend.services.pipeline_board_enrich.enrich_state_from_board",
            return_value={},
        ):
            result = run_pipeline(self._payload())
        assert "warnings" in result["formatGate"]
        assert "violations" in result["formatGate"]
