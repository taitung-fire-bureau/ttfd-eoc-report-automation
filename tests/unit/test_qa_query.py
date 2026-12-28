# -*- coding: utf-8 -*-
"""教育訓練 QA 機器人查詢層單元測試（DEVLOG-034）。

不載真嵌入模型、不打真 LLM：encode_fn / llm_fn 皆可注入，
驗證混合檢索排序、低分拒答、LLM 失敗降級、ASCII 代號精確匹配加權。
"""
import io
import json

import pytest

from backend.scripts import qa_query
from backend.services.qa import llm as qa_llm


def _kb_chunks():
    """假知識庫：兩頁，向量互相正交方便控制 cosine。"""
    return [
        {
            "slide": 3,
            "title": "登入作業",
            "text": "開啟 EMIC 系統首頁，輸入帳號密碼後點選登入，進入作業選單。",
            "enriched_text": "",
            "vector": [1.0, 0.0],
        },
        {
            "slide": 17,
            "title": "災情通報單建立",
            "text": "於通報選單點選新增 E004 通報單，填寫災情類別與地點。",
            "enriched_text": "",
            "vector": [0.0, 1.0],
        },
    ]


def test_hybrid_retrieve_ranks_relevant_chunk_first():
    """向量 + 關鍵字都指向第 3 頁 → 第 3 頁要排第一。"""
    hits = qa_query.hybrid_retrieve(
        "如何登入系統",
        _kb_chunks(),
        encode_fn=lambda _q: [1.0, 0.0],
    )
    assert hits, "應檢索到結果"
    assert hits[0]["chunk"]["slide"] == 3
    assert hits[0]["score"] > hits[-1]["score"] or len(hits) == 1


def test_low_score_refuses_to_answer():
    """向量正交、零關鍵字重疊 → matched 必須是 False（寧可拒答不瞎掰）。"""
    result = qa_query.answer_question(
        "今天晚餐吃什麼比較好呢",
        _kb_chunks(),
        encode_fn=lambda _q: [0.0, 0.0],
        llm_fn=lambda _s, _u: pytest.fail("拒答路徑不該呼叫 LLM"),
    )
    assert result["ok"] is True
    assert result["matched"] is False


def test_llm_failure_degrades_to_raw_passages():
    """LLM 回 None → degraded=True，answer 直接帶手冊原文，sources 仍齊。"""
    result = qa_query.answer_question(
        "如何登入 EMIC",
        _kb_chunks(),
        encode_fn=lambda _q: [1.0, 0.0],
        llm_fn=lambda _s, _u: None,
    )
    assert result["matched"] is True
    assert result["degraded"] is True
    assert "登入" in result["answer"]
    assert result["sources"] and result["sources"][0]["slide"] == 3


def test_llm_success_returns_answer_with_sources():
    """LLM 正常 → degraded=False，answer 用 LLM 文字，sources 帶頁碼與標題。"""
    result = qa_query.answer_question(
        "如何登入 EMIC",
        _kb_chunks(),
        encode_fn=lambda _q: [1.0, 0.0],
        llm_fn=lambda _s, _u: "請開啟系統首頁輸入帳密登入。（出處：第 3 頁）",
    )
    assert result["matched"] is True
    assert result["degraded"] is False
    assert "帳密" in result["answer"]
    src = result["sources"][0]
    assert src["slide"] == 3 and src["title"] == "登入作業"


def test_llm_answer_with_cited_page_in_sources_accepted():
    """post-check：LLM 出處頁碼（第 3 頁）落在 retrieved sources 內 → 原樣採用、degraded=False。"""
    result = qa_query.answer_question(
        "如何登入 EMIC",
        _kb_chunks(),
        encode_fn=lambda _q: [1.0, 0.0],
        llm_fn=lambda _s, _u: "請開啟首頁輸入帳密登入。（出處：第 3 頁）",
    )
    assert result["matched"] is True
    assert result["degraded"] is False
    assert result["answer"] == "請開啟首頁輸入帳密登入。（出處：第 3 頁）"  # 未被竄改


def test_llm_answer_missing_page_gets_top_source_appended():
    """post-check：LLM 回答沒帶頁碼 → 安全補上檢索 top source 頁碼（第 3 頁），仍 degraded=False。"""
    result = qa_query.answer_question(
        "如何登入 EMIC",
        _kb_chunks(),
        encode_fn=lambda _q: [1.0, 0.0],
        llm_fn=lambda _s, _u: "請開啟首頁輸入帳密登入。",  # 故意不附出處
    )
    assert result["matched"] is True
    assert result["degraded"] is False
    assert "第 3 頁" in result["answer"]
    assert result["answer"].startswith("請開啟首頁輸入帳密登入。")


def test_llm_insufficient_info_degrades_to_reference_passages():
    """LLM 明說資訊不足 → 不補頁碼，改回誠實拒答＋最接近段落。"""
    result = qa_query.answer_question(
        "如何登入 EMIC",
        _kb_chunks(),
        encode_fn=lambda _q: [1.0, 0.0],
        llm_fn=lambda _s, _u: "手冊中沒有足夠資訊",
    )
    assert result["matched"] is True
    assert result["degraded"] is True
    assert result["answer"].startswith("手冊中沒有直接寫到這題")
    assert "開啟 EMIC 系統首頁" in result["answer"]
    assert "（出處：第" not in result["answer"]
    assert result["sources"]


def test_llm_insufficient_info_with_citation_still_degrades():
    """LLM 拒答又自行加頁碼時，仍要先走資訊不足降級，不被規則 1/2 搶走。"""
    result = qa_query.answer_question(
        "如何登入 EMIC",
        _kb_chunks(),
        encode_fn=lambda _q: [1.0, 0.0],
        llm_fn=lambda _s, _u: "手冊中沒有足夠資訊。（出處：第 3 頁）",
    )
    assert result["matched"] is True
    assert result["degraded"] is True
    assert result["answer"].startswith("手冊中沒有直接寫到這題")
    assert "開啟 EMIC 系統首頁" in result["answer"]
    assert "（出處：第" not in result["answer"]
    assert result["sources"]


def test_llm_answer_cites_nonexistent_page_soft_corrects():
    """post-check：只有括號出處造假時 → 保留潤飾文字，出處改寫為 top source。"""
    result = qa_query.answer_question(
        "如何登入 EMIC",
        _kb_chunks(),
        encode_fn=lambda _q: [1.0, 0.0],
        llm_fn=lambda _s, _u: "依規定請參閱。（出處：第 99 頁）",
    )
    assert result["matched"] is True
    assert result["degraded"] is False
    assert result["answer"] == "依規定請參閱。（出處：第 3 頁）"
    assert result["sources"][0]["slide"] == 3


def test_llm_answer_body_nonexistent_page_still_degrades():
    """post-check：正文仍引用不存在頁碼 → 整段不可信，degraded 回手冊原文。"""
    result = qa_query.answer_question(
        "如何登入 EMIC",
        _kb_chunks(),
        encode_fn=lambda _q: [1.0, 0.0],
        llm_fn=lambda _s, _u: "請依首頁流程登入，詳見第 99 頁的說明。（出處：第 99 頁）",
    )
    assert result["matched"] is True
    assert result["degraded"] is True
    assert "第 99 頁" not in result["answer"]
    assert "登入" in result["answer"]
    assert result["sources"][0]["slide"] == 3


def test_llm_answer_fake_citation_clean_body_soft_corrects():
    """post-check：出處括號含造假頁、正文乾淨 → 改寫成 top source 並正常回傳。"""
    result = qa_query.answer_question(
        "如何登入 EMIC",
        _kb_chunks(),
        encode_fn=lambda _q: [1.0, 0.0],
        llm_fn=lambda _s, _u: "請開啟首頁輸入帳密登入。(出處：第 99 頁)",
    )
    assert result["matched"] is True
    assert result["degraded"] is False
    assert result["answer"] == "請開啟首頁輸入帳密登入。（出處：第 3 頁）"
    assert result["sources"][0]["slide"] == 3


def test_qa_llm_ignores_global_llm_provider(monkeypatch):
    """QA 未設 QA_LLM_PROVIDER 時，即使全域 LLM_PROVIDER=gemini 也走 Ollama。"""
    from backend.isa import primitives

    calls = []

    def fake_ollama(*_args, **_kwargs):
        calls.append("ollama")
        return "ollama-answer"

    def fake_gemini(*_args, **_kwargs):
        calls.append("gemini")
        return "gemini-answer"

    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("QA_LLM_PROVIDER", raising=False)
    monkeypatch.setattr(primitives, "call_ollama_chat", fake_ollama)
    monkeypatch.setattr(primitives, "call_gemini_chat", fake_gemini)

    assert qa_llm.call_llm("system", "user") == "ollama-answer"
    assert calls == ["ollama"]


def test_ascii_code_exact_match_boost():
    """問句帶 E004 代號、向量卻偏向另一頁 → 代號精確匹配要把第 17 頁拉回第一。"""
    hits = qa_query.hybrid_retrieve(
        "E004 通報單在哪裡建",
        _kb_chunks(),
        encode_fn=lambda _q: [1.0, 0.0],  # 向量故意指向第 3 頁
    )
    assert hits[0]["chunk"]["slide"] == 17


def test_scripts_reexports_match_services_package():
    """qa_query 拆模組後（backend/services/qa/）re-export 必須是同一物件，
    舊 import 路徑（backend.scripts.qa_query.*）才不會與新路徑行為漂移。"""
    from backend.services import qa as qa_pkg

    assert qa_query.answer_question is qa_pkg.answer_question
    assert qa_query.hybrid_retrieve is qa_pkg.hybrid_retrieve
    assert qa_query.load_kb is qa_pkg.load_kb
    assert qa_query.MATCH_THRESHOLD == qa_pkg.MATCH_THRESHOLD
    assert qa_query.VEC_WEIGHT == qa_pkg.VEC_WEIGHT
    assert qa_query.KW_WEIGHT == qa_pkg.KW_WEIGHT
    assert qa_query.CODE_BONUS == qa_pkg.CODE_BONUS


def test_cli_reads_utf8_stdin_for_chinese_questions(monkeypatch, capsys):
    """Node 以 UTF-8 JSON 傳 stdin；Windows 預設 cp950 時仍不能把純中文問句解壞。"""
    captured = {}
    payload = {"question": "什麼時候要填通報表？"}
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    monkeypatch.setattr(
        "sys.stdin",
        io.TextIOWrapper(io.BytesIO(raw), encoding="cp950"),
    )
    monkeypatch.setattr(qa_query, "load_kb_payload", lambda: {"chunks": [{"slide": 41}]})

    def _answer(question, chunks):
        captured["question"] = question
        return {
            "ok": True,
            "matched": True,
            "answer": "應變中心開設運作期間要填通報表。",
            "degraded": False,
            "sources": [{"slide": 41}],
        }

    monkeypatch.setattr(qa_query, "answer_question", _answer)

    assert qa_query.main() == 0
    assert captured["question"] == "什麼時候要填通報表？"
    assert json.loads(capsys.readouterr().out)["matched"] is True


def test_encoder_unavailable_falls_back_to_lexical():
    """嵌入模型不可用（encode_fn 拋例外）→ 純關鍵字檢索仍要能命中。"""

    def _broken(_q):
        raise RuntimeError("model unavailable")

    result = qa_query.answer_question(
        "災情通報單怎麼建立",
        _kb_chunks(),
        encode_fn=_broken,
        llm_fn=lambda _s, _u: None,
    )
    assert result["matched"] is True
    assert result["sources"][0]["slide"] == 17


def test_standalone_code_match_still_refuses():
    """T2：問句含代號（EMIC）巧合命中某頁，但語意/關鍵字皆弱 → 仍須拒答。

    代號加權只能影響排序，不能單獨衝破拒答閘門（公務場景：答錯比答不出嚴重）。
    """
    chunks = [{
        "slide": 8,
        "title": "首頁",
        "text": "EMIC2.0 首頁監控儀表板顯示應變專案即時數據",
        "enriched_text": "",
        "vector": [0.0, 1.0],
    }]
    result = qa_query.answer_question(
        "EMIC 開發公司的股價是多少",
        chunks,
        encode_fn=lambda _q: [1.0, 0.0],  # 向量故意正交 → vec_score=0
        llm_fn=lambda _s, _u: pytest.fail("拒答路徑不該呼叫 LLM"),
    )
    assert result["matched"] is False


def test_is_confident_hit_gate_branches():
    """拒答閘門的判斷分支（2026-09-19 階段 5 重新校準）。

    新契約：kw ≥ 0.55 或 vec ≥ 0.50，且兩者都要有 IDF 錨點（kw_idf ≥ 0.10），
    另要求總分 ≥ MATCH_THRESHOLD。代號**不再能開門**。
    """
    from backend.services.qa.retrieval import is_confident_hit

    # 字面把握足夠
    assert is_confident_hit(
        {"kw_score": 0.6, "vec_score": 0.0, "kw_idf": 0.3, "score": 0.3}) is True
    # 語意夠強且有鑑別力錨點
    assert is_confident_hit(
        {"kw_score": 0.1, "vec_score": 0.6, "kw_idf": 0.2, "score": 0.4}) is True
    # 語意很強但一個有鑑別力的字都沒對上 → 不開門
    assert is_confident_hit(
        {"kw_score": 0.0, "vec_score": 0.9, "kw_idf": 0.0, "score": 0.5}) is False
    # 兩訊號皆弱
    assert is_confident_hit(
        {"kw_score": 0.1, "vec_score": 0.1, "kw_idf": 0.1, "score": 0.5}) is False
    # 低於總分地板（防守縱深）
    assert is_confident_hit(
        {"kw_score": 0.9, "vec_score": 0.9, "kw_idf": 0.9, "score": 0.1}) is False
    # 邊界：kw 落在舊門檻(0.45)與新門檻(0.55)之間 → 依新契約不開門。
    # 實測這區間住著「EMIC 系統當掉要打電話給誰」這類手冊沒寫的問題。
    assert is_confident_hit(
        {"kw_score": 0.5, "vec_score": 0.3, "kw_idf": 0.25, "score": 0.4}) is False


def test_code_bonus_alone_cannot_open_gate():
    """代號不得單獨開門（階段 5）。

    `EMIC` 出現在全部 47 頁、零鑑別力，舊規則卻讓它 +0.35 直接放行，
    實測造成「EMIC 可以看即時雨量嗎」等手冊沒寫的問題被誤放。
    """
    from backend.services.qa.retrieval import is_confident_hit

    assert is_confident_hit({
        "kw_score": 0.4, "vec_score": 0.4, "kw_idf": 0.2,
        "code_bonus": 0.35, "score": 0.75,
    }) is False


def test_non_discriminative_code_gets_no_bonus():
    """出現在多數文件的代號不給 bonus；只出現在少數文件的照給。"""
    from backend.services.qa.retrieval import _code_is_discriminative

    common = {"df": {"emic": 47}, "n_docs": 47}      # 每頁都有 → 無鑑別力
    rare = {"df": {"a1a": 2}, "n_docs": 47}          # 只有兩頁有 → 有鑑別力
    tiny = {"df": {"e004": 1}, "n_docs": 2}          # 小語料：比例 50% 但仍有鑑別力
    assert _code_is_discriminative("emic", common) is False
    assert _code_is_discriminative("a1a", rare) is True
    assert _code_is_discriminative("e004", tiny) is True


def test_kw_idf_weights_rare_terms_higher():
    """IDF 加權覆蓋率：命中罕見詞應比命中通用詞得分高（排序精度的來源）。"""
    from backend.services.qa.retrieval import _kw_idf_score

    stats = {"df": {"emic": 47, "系統": 40, "綠色": 1, "結案": 4}, "n_docs": 47}
    q = {"emic", "綠色"}
    hit_rare = _kw_idf_score(q, {"emic", "綠色"}, stats)
    hit_common_only = _kw_idf_score(q, {"emic", "系統"}, stats)
    assert hit_rare > hit_common_only
    assert 0.0 <= hit_common_only < 0.5, "只命中通用詞不該拿到高覆蓋率"


def test_chunk_tokens_preferred_over_live_tokenize():
    """T6：chunk 帶 ingest 預存 tokens 時，關鍵字比對以 tokens 為準（不再即時斷詞）。"""
    chunks = [{
        "slide": 9, "title": "", "text": "zzz999 無關文字", "enriched_text": "",
        "vector": [1.0, 0.0], "tokens": ["登入", "emic"],
    }]
    hits = qa_query.hybrid_retrieve("如何登入", chunks, encode_fn=lambda _q: [1.0, 0.0])
    assert hits[0]["kw_score"] > 0  # 命中靠預存 tokens 的「登入」，而非 text


def test_vectors_match_runtime_guard():
    """T6：嵌入模型一致性護欄——不一致回 False（呼叫端據此降級純關鍵字）。"""
    from backend.config import settings
    from backend.services.qa.retrieval import vectors_match_runtime

    assert vectors_match_runtime({}) is True  # 舊 KB 無欄位 → 不擋
    assert vectors_match_runtime({"embedding_model": settings.EMBEDDING_MODEL}) is True
    assert vectors_match_runtime({"embedding_model": "some-other-model"}) is False
    assert vectors_match_runtime({"model": "some-other-model"}) is False
