"""
TDD：A5 Drafting Specialist
對應 BDD：features/a5_drafting_specialist.feature
執行：pytest tests/unit/test_a5_drafting_specialist.py -v

2026-05-27 重構：A5 改為 deterministic（report_composer 組裝），LLM 僅 best-effort 產生
「壹、災情簡要」開場白。因此：
- 草稿一律可產出（Ollama 失敗也不再回 None）
- 正文不含 [EVD-xxx]、不附「參考來源」
- sources 改由 evidence_chunks 組裝（不再掃描正文）
"""
import os
from datetime import datetime
from unittest.mock import patch, MagicMock

# ── 測試 ISA 積木：call_ollama_chat ────────────────────────────

class TestCallOllamaChat:
    """測試 primitives.call_ollama_chat"""

    def test_success_returns_content_string(self):
        from backend.isa.primitives import call_ollama_chat
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"message": {"content": "這是報告草稿內容"}}
        mock_resp.raise_for_status = MagicMock()
        with patch("requests.post", return_value=mock_resp):
            result = call_ollama_chat("system", "user")
        assert result == "這是報告草稿內容"

    def test_connection_error_returns_none(self):
        from backend.isa.primitives import call_ollama_chat
        with patch("requests.post", side_effect=Exception("connection refused")):
            result = call_ollama_chat("system", "user")
        assert result is None

    def test_http_error_returns_none(self):
        import requests
        from backend.isa.primitives import call_ollama_chat
        mock_resp = MagicMock()
        mock_resp.raise_for_status.side_effect = requests.exceptions.HTTPError("500")
        with patch("requests.post", return_value=mock_resp):
            result = call_ollama_chat("system", "user")
        assert result is None

    def test_passes_model_to_payload(self):
        from backend.isa.primitives import call_ollama_chat
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"message": {"content": "ok"}}
        mock_resp.raise_for_status = MagicMock()
        with patch("requests.post", return_value=mock_resp) as mock_post:
            call_ollama_chat("sys", "usr", model="mistral")
        payload = mock_post.call_args[1]["json"]
        assert payload["model"] == "mistral"

    def test_passes_system_and_user_messages(self):
        from backend.isa.primitives import call_ollama_chat
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"message": {"content": "ok"}}
        mock_resp.raise_for_status = MagicMock()
        with patch("requests.post", return_value=mock_resp) as mock_post:
            call_ollama_chat("我是系統", "請生成報告")
        messages = mock_post.call_args[1]["json"]["messages"]
        assert messages[0] == {"role": "system", "content": "我是系統"}
        assert messages[1] == {"role": "user", "content": "請生成報告"}

    def test_stream_false_in_payload(self):
        from backend.isa.primitives import call_ollama_chat
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"message": {"content": "ok"}}
        mock_resp.raise_for_status = MagicMock()
        with patch("requests.post", return_value=mock_resp) as mock_post:
            call_ollama_chat("sys", "usr")
        assert mock_post.call_args[1]["json"]["stream"] is False


# ── 測試輔助函式 ────────────────────────────────────────────────

class TestSourcesFromChunks:
    """_sources_from_chunks：從 evidence_chunks 組裝 sources（不掃描正文）。"""

    def test_returns_list_with_required_keys(self):
        from backend.agents.a5_drafting_specialist import _sources_from_chunks
        chunks = [{"evidence_id": "EVD-20260325-CWA-001", "source_path": "url",
                   "content_summary": "雨量"}]
        result = _sources_from_chunks(chunks)
        assert isinstance(result, list)
        assert result[0]["evidence_id"] == "EVD-20260325-CWA-001"
        assert "source_path" in result[0]
        assert "summary" in result[0]

    def test_empty_returns_empty(self):
        from backend.agents.a5_drafting_specialist import _sources_from_chunks
        assert _sources_from_chunks([]) == []

    def test_skips_chunk_without_id(self):
        from backend.agents.a5_drafting_specialist import _sources_from_chunks
        result = _sources_from_chunks([{"source_path": "url"}])
        assert result == []


class TestBuildReportTitle:
    """測試 _build_report_title：從 run_id 生成報告標題"""

    def test_title_contains_required_text(self):
        from backend.agents.a5_drafting_specialist import _build_report_title
        title = _build_report_title("RUN-20260325090000-ABC123")
        assert "臺東縣災害應變中心處置報告" in title

    def test_title_is_string(self):
        from backend.agents.a5_drafting_specialist import _build_report_title
        assert isinstance(_build_report_title("RUN-20260325090000-ABC123"), str)

    def test_title_with_empty_run_id(self):
        from backend.agents.a5_drafting_specialist import _build_report_title
        title = _build_report_title("")
        assert isinstance(title, str) and len(title) > 0


# ── 整合測試（mock Ollama）────────────────────────────────────

# 災情簡要開場白（被 patch 的 LLM 回傳值；含 EVD 以驗證會被清除）
MOCK_LLM_RESPONSE = "因應颱風侵襲，本縣已成立應變中心 [EVD-20260325-FIRE-001]。"

MOCK_STATE = {
    "run_id": "RUN-20260325090000-ABC123",
    "report_seq": 1,
    "trigger_type": "manual",
    "raw_evidence": [
        {
            "source_type": "CWA_API",
            "content": {
                "station_name": "卑南測站", "township": "臺東市",
                "rainfall_1hr": 8.2, "rainfall_3hr": 42.5, "rainfall_24hr": 226.0,
            },
        },
        {
            "source_type": "CWA_API",
            "content": {
                "station_name": "蘭嶼測站", "township": "蘭嶼鄉",
                "wind_speed": 12.5, "gust_speed": 18.6, "wind_direction": 270,
            },
        },
        {
            "source_type": "Fire_Dept_Scraper",
            "content": {
                "category": "停電", "department": "臺電臺東區處",
                "content": "強風導致電線桿倒塌，影響約 1,240 戶停電 [EVD-20260325-FIRE-002]",
            },
        },
    ],
    "d_state_vector": {
        "rainfall": {"臺東市": 226.0},
        "wind_speed": {"蘭嶼": 12.5},
        "timestamp": "2026-03-25T09:00:00+08:00",
    },
    "diff_log": [],
    "evidence_chunks": [
        {
            "evidence_id": "EVD-20260325-CWA-001",
            "source_path": "https://opendata.cwa.gov.tw/...",
            "content_summary": "臺東市卑南測站 24小時 226mm",
            "vector": [0.1] * 384,
        }
    ],
    "active_errors": [],
    "hard_gate_triggered": False,
}


def _run(state=None, ollama_return=MOCK_LLM_RESPONSE):
    from backend.agents.a5_drafting_specialist import a5_drafting_specialist
    # 強制走 Ollama 路徑：若本機設 LLM_PROVIDER=gemini，開場白會改打「未被 mock」的
    # call_gemini_chat → 真打網路、可能逾時觸發 E004，讓測試結果依賴環境。固定 ollama
    # 使被 mock 的 call_ollama_chat 必然命中，測試離線、不依賴 provider 設定（E004 不誤觸）。
    with patch.dict(os.environ, {"LLM_PROVIDER": "ollama"}), \
         patch("backend.agents.a5_drafting_specialist.call_ollama_chat",
               return_value=ollama_return):
        return a5_drafting_specialist(state or MOCK_STATE)


class TestA5Integration:
    """A5 整合測試（全部使用 mock，不依賴真實 Ollama）"""

    def test_successful_run_returns_draft_report_dict(self):
        draft = _run()["draft_report"]
        assert draft is not None
        for k in ("title", "body", "sources", "generated_at"):
            assert k in draft

    def test_title_contains_report_header(self):
        assert "臺東縣災害應變中心處置報告" in _run()["draft_report"]["title"]

    def test_body_composed_with_all_sections(self):
        # 範本A 改 Word 自動編號後，序號(壹/貳…)不再寫進 body，改以章節標題文字驗證
        body = _run()["draft_report"]["body"]
        for title in ["災情簡要", "重點處置作為", "災害基本資料", "應變作為",
                      "撤離及收容情形", "災情統計", "出動救災", "支援縣市應變處理情形"]:
            assert f"## {title}" in body

    def test_body_has_no_evidence_codes(self):
        assert "[EVD" not in _run()["draft_report"]["body"]

    def test_body_has_no_reference_section(self):
        assert "參考來源" not in _run()["draft_report"]["body"]

    def test_wind_is_beaufort_not_mps(self):
        body = _run()["draft_report"]["body"]
        assert "平均風6級、陣風8級" in body
        assert "m/s" not in body
        assert "WIND-" not in body

    def test_rainfall_classification_present(self):
        # 臺東市 24h 226mm → 豪雨
        assert "豪雨" in _run()["draft_report"]["body"]

    def test_sources_from_evidence_chunks(self):
        source_ids = [s["evidence_id"] for s in _run()["draft_report"]["sources"]]
        assert "EVD-20260325-CWA-001" in source_ids

    def test_generated_at_is_valid_iso8601(self):
        generated_at = _run()["draft_report"]["generated_at"]
        assert datetime.fromisoformat(generated_at) is not None

    def test_ollama_failure_still_produces_deterministic_draft(self):
        """Ollama 失敗時不再回 None；改用 deterministic 官話，草稿仍產出。"""
        draft = _run(ollama_return=None)["draft_report"]
        assert draft is not None
        assert "## 災情簡要" in draft["body"]

    # ── DEVLOG-051: 開場白來源旗標（前端降級提示依據）──────────

    def test_opening_source_llm_on_success(self):
        """LLM 潤飾成功 → opening_source = 'llm'。"""
        assert _run()["draft_report"]["opening_source"] == "llm"

    def test_opening_source_fallback_on_llm_failure(self):
        """有災情事件但 LLM 掛/額度用盡 → 'fallback'（前端要顯示降級提示）。"""
        assert _run(ollama_return=None)["draft_report"]["opening_source"] == "fallback"

    def test_opening_source_no_events_without_disasters(self):
        """無災情事件（純氣象）→ 'no_events'，官話為正常路徑、不算降級。"""
        state = {
            **MOCK_STATE,
            "raw_evidence": [ev for ev in MOCK_STATE["raw_evidence"]
                             if ev.get("source_type") == "CWA_API"],
        }
        assert _run(state)["draft_report"]["opening_source"] == "no_events"

    def test_does_not_modify_active_errors(self):
        assert "active_errors" not in _run()

    def test_does_not_modify_hard_gate_triggered(self):
        assert "hard_gate_triggered" not in _run()

    def test_empty_evidence_chunks_returns_empty_sources(self):
        state = {**MOCK_STATE, "evidence_chunks": []}
        assert _run(state)["draft_report"]["sources"] == []

    def test_empty_d_state_vector_does_not_raise(self):
        state = {**MOCK_STATE, "d_state_vector": {}}
        assert "draft_report" in _run(state)

    def test_with_diff_log_data(self):
        state = {
            **MOCK_STATE,
            "diff_log": [{"original_text": "雨量 3.0mm", "modified_text": "雨量 5.0mm"}],
        }
        assert _run(state)["draft_report"] is not None


# ── Pydantic 驗證測試 ──────────────────────────────────────────

class TestPydanticValidation:
    def test_draft_report_is_dict_with_correct_structure(self):
        draft = _run()["draft_report"]
        assert isinstance(draft, dict)
        assert all(k in draft for k in ("title", "body", "sources", "generated_at"))

    def test_sources_items_are_dicts_with_required_keys(self):
        for src in _run()["draft_report"]["sources"]:
            assert isinstance(src, dict)
            assert "evidence_id" in src and "source_path" in src and "summary" in src


# ── B4: model_version + generation_version_id ─────────────────

class TestB4VersionFields:
    def test_draft_report_includes_model_version(self):
        draft = _run()["draft_report"]
        assert isinstance(draft["model_version"], str) and draft["model_version"]

    def test_model_version_matches_settings(self):
        from backend.config import settings
        assert _run()["draft_report"]["model_version"] == settings.OLLAMA_MODEL

    def test_generation_version_id_format(self):
        gen_id = _run()["draft_report"]["generation_version_id"]
        assert gen_id.startswith("GEN-")
        parts = gen_id.split("-")
        assert len(parts) >= 4
        assert len(parts[-1]) == 8

    def test_generation_version_id_changes_with_retry_count(self):
        r1 = _run({**MOCK_STATE, "retry_count": 0})
        r2 = _run({**MOCK_STATE, "retry_count": 1})
        assert r1["draft_report"]["generation_version_id"] \
            != r2["draft_report"]["generation_version_id"]

    def test_generation_version_id_helper_is_stable_for_same_inputs(self):
        from backend.agents.a5_drafting_specialist import _build_generation_version_id
        v1 = _build_generation_version_id("RUN-X", 0, "body-preview", "2026-06-01T08:00")
        v2 = _build_generation_version_id("RUN-X", 0, "body-preview", "2026-06-01T08:00")
        assert v1 == v2

    def test_generation_version_id_helper_changes_with_body(self):
        from backend.agents.a5_drafting_specialist import _build_generation_version_id
        v1 = _build_generation_version_id("RUN-X", 0, "body-A", "2026-06-01T08:00")
        v2 = _build_generation_version_id("RUN-X", 0, "body-B", "2026-06-01T08:00")
        assert v1 != v2
