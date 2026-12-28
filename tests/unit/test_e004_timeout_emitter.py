"""
E004（Agent 推論逾時）emitter 測試。

背景：E004 長期只在 ERROR_CLASS_MAP / settings.AGENT_TIMEOUT_SEC 有定義，
但 codebase 無實際發送點（保留碼）。本批測試驗證新接線：
A5 / Agent B 的 LLM 推論「成功但耗時 ≥ AGENT_TIMEOUT_SEC」時，
標記一筆 E004（C 類 / P3 標記繼續）進 active_errors，且不阻擋流程。
"""
from backend.config import settings
from backend.isa import primitives
from backend.isa.primitives import (
    build_agent_timeout_error,
    is_agent_inference_timeout,
)


# ── 工具層 ────────────────────────────────────────────────

def test_build_agent_timeout_error_is_e004_p3_class_c():
    err = build_agent_timeout_error("Agent B", 72.5)
    assert err["code"] == "E004"
    assert err["severity"] == "P3"      # 標記繼續，不阻擋
    assert err["class_"] == "C"         # C 類流程異常
    assert err["resolved"] is False
    assert "72.5" in err["description"]


def test_is_agent_inference_timeout_threshold(monkeypatch):
    monkeypatch.setattr(settings, "AGENT_TIMEOUT_SEC", 60)
    assert is_agent_inference_timeout(60.0) is True    # 等於閾值即算
    assert is_agent_inference_timeout(60.1) is True
    assert is_agent_inference_timeout(59.9) is False


def test_e004_not_trigger_hard_gate():
    """E004 為 P3，絕不可拉 Hard Gate（安全閘門只認 P1/P2）。"""
    err = build_agent_timeout_error("A5", 99.0)
    assert primitives.should_trigger_hard_gate([err]) is False


# ── Agent B 接線 ──────────────────────────────────────────

def _min_agent_b_state():
    return {
        "draft_report": {"body": "臺東縣 EOC 災害處置報告內容，雨量與風速正常。"},
        "evidence_chunks": [{"content_summary": "臺東市 10 分鐘雨量 5mm"}],
        "retry_count": 0,
    }


def test_agent_b_emits_e004_when_inference_slow(monkeypatch):
    from backend.agents import agent_b_scorer

    # LLM 一律回 0.9（四維度都高分 → 通過 0.85 門檻），避免外部相依
    monkeypatch.setattr(agent_b_scorer, "call_ollama_chat", lambda *a, **k: "0.9")
    # 閾值設 -1：任何耗時都視為逾時 → 必觸發 E004
    monkeypatch.setattr(settings, "AGENT_TIMEOUT_SEC", -1)

    result = agent_b_scorer.agent_b_scorer(_min_agent_b_state())

    e004 = [e for e in result.get("active_errors", []) if e["code"] == "E004"]
    assert len(e004) == 1
    assert e004[0]["severity"] == "P3"
    # 不影響原本判定：四維度 0.9 → 應通過、不需人工
    assert result["human_review_required"] is False


def test_agent_b_no_e004_when_fast(monkeypatch):
    from backend.agents import agent_b_scorer

    monkeypatch.setattr(agent_b_scorer, "call_ollama_chat", lambda *a, **k: "0.9")
    # 閾值設超大：實測耗時遠小於閾值 → 不應有 E004
    monkeypatch.setattr(settings, "AGENT_TIMEOUT_SEC", 10 ** 9)

    result = agent_b_scorer.agent_b_scorer(_min_agent_b_state())

    assert [e for e in result.get("active_errors", []) if e["code"] == "E004"] == []


def test_agent_b_no_e004_when_llm_fails(monkeypatch):
    """LLM 直接失敗（回 None）走 human_review 降級，不偽報 E004（那是更強的處置）。"""
    from backend.agents import agent_b_scorer

    monkeypatch.setattr(agent_b_scorer, "call_ollama_chat", lambda *a, **k: None)
    monkeypatch.setattr(settings, "AGENT_TIMEOUT_SEC", -1)

    result = agent_b_scorer.agent_b_scorer(_min_agent_b_state())

    assert result["human_review_required"] is True
    assert [e for e in result.get("active_errors", []) if e["code"] == "E004"] == []


# ── A5 接線 ───────────────────────────────────────────────

def test_a5_emits_e004_when_opening_slow(monkeypatch):
    from backend.agents import a5_drafting_specialist as a5

    # 避免真的呼叫 LLM / 重組報告：開場白與本文都以 stub 取代
    # DEVLOG-051 起 _generate_narrative 回傳 (narrative, opening_source) tuple
    monkeypatch.setattr(a5, "_generate_narrative", lambda *a, **k: ("本次災害事件開場白。", "llm"))
    monkeypatch.setattr(a5, "compose_markdown", lambda *a, **k: "## 壹、災情簡要\n內容。")
    monkeypatch.setattr(settings, "AGENT_TIMEOUT_SEC", -1)

    state = {"run_id": "RUN-E004", "raw_evidence": [], "evidence_chunks": [], "retry_count": 0}
    result = a5.a5_drafting_specialist(state)

    assert result.get("draft_report") is not None      # 草稿仍 deterministic 產出
    e004 = [e for e in result.get("active_errors", []) if e["code"] == "E004"]
    assert len(e004) == 1
    assert e004[0]["class_"] == "C" and e004[0]["severity"] == "P3"
