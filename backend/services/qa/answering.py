# -*- coding: utf-8 -*-
"""QA 完整問答流程（自 qa_query.py 拆出，流程與輸出 schema 原封不動）。

寧可拒答不瞎掰：最高分低於 MATCH_THRESHOLD → matched=False，不呼叫 LLM。
LLM 掛掉 → degraded=True 直接回手冊原文段落（不開天窗）。
LLM 明說資訊不足 → 誠實拒答並附最接近手冊段落，不補頁碼避免自相矛盾。
LLM 有答時，出處標註一律對齊實際檢索頁碼；若只有括號出處造假，保留潤飾文字並改寫頁碼。
正文引用不存在頁碼、具體宣稱無依據，或規則段落的改寫無法逐句支持時，
degraded 回手冊原文段落（見 post-check）。
"""
from __future__ import annotations

import logging
import re
from typing import Callable, Optional

from backend.services.qa.llm import SYSTEM_PROMPT, call_llm
from backend.services.qa.retrieval import (
    RERANK_VETO,
    chunk_text,
    hybrid_retrieve,
    is_confident_hit,
)

_log = logging.getLogger(__name__)

# LLM 出處頁碼樣式：「第 3 頁」「第3頁」，容許數字前後空白（system prompt 要求「（出處：第 N 頁）」）。
_PAGE_RE = re.compile(r"第\s*(\d+)\s*頁")
_CITATION_RE = re.compile(r"[（(]\s*出處[^）)]*[）)]")
# LLM 誠實說「手冊沒寫」的說法不只一種。只認 system prompt 指定的那一句的話，
# 模型改口說「手冊中沒有提到瀏覽器相容性」就會被當成正常回答，**還被補上一個頁碼**
# ——變成「手冊沒有提到 X（出處：第 4 頁）」這種自相矛盾句，正是本檔一開始要避免的。
# 樣式刻意綁住主詞（手冊／段落／資料／內容），否則「結案描述沒有寫到就不能結案」
# 這種正常答案會被誤判成拒答。
_INSUFFICIENT_RE = re.compile(
    r"沒有足夠資訊|(手冊|段落|資料|內容|文件)[^。\n]{0,10}(沒有|未|無)(提到|提及|寫到|說明|記載|敘明)"
)

# --- grounding post-check（2026-09-20）----------------------------------------
# 為什麼出處頁碼對了還不夠：頁碼只證明「這段話是從那一頁生出來的」，
# 不證明「那一頁真的寫了這件事」。實測兩題負向題閘門放行後，模型
# 拿著正確的頁碼編出手冊沒有的內容（瀏覽器相容性清單／忘記密碼的操作步驟）。
#
# 這裡只驗**具體且可逐字比對**的宣稱，不驗語氣也不驗改寫：
#   ①「」括起來的畫面元素名稱
#   ②數字（人數、時間、件數、頁次以外的任何數字）
#   ③顏色與版面位置詞——最常被憑空想像的一類（「黃色框中的…」）
# 任何一項在手冊段落裡找不到 → 整段不可信，退回原文直出。
#
# ⚠ 第①條靠的是模型**自發**把畫面元素加「」（實測 llama3.2 會）。曾試過在
# system prompt 明文要求，反而讓它多拒答手冊寫過的題目，所以沒有採用
# （`llm.py` 有完整的四版實測紀錄）。也就是說 ①的涵蓋率取決於模型習慣，
# 換模型時要重量一次；②③不依賴模型配合。
#
# ⚠ 它**抓不到**沒有具體名詞的空泛瞎掰（「系統支援主流瀏覽器」）。
# 這道防線的定位是「不要冒充手冊寫過的畫面細節」，不是「保證答案正確」。
_QUOTED_RE = re.compile(r"[「『]([^」』\n]{1,24})[」』]")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_MARKUP_RE = re.compile(r"[\s*#`_~\-—－·•]+")
# 只容許欄位標籤與緊接的描述間有格式差異，不將片段分散搜尋。
_FIELD_FORMAT_RE = re.compile(r"[（）()：:「」『』]")
_REQUIRED_MARKER_RE = re.compile(r"[（(]必填[）)]")
_SOURCE_SEGMENT_RE = re.compile(r"[\n。！？；;]+")
_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９．", "0123456789.")

# A correct citation does not establish permission or preserve a prerequisite.
# In rule-bearing context, fail closed to source text unless every answer sentence
# is a complete source sentence. This is conservative extractive validation, NOT
# semantic entailment: correct paraphrases may also fall back to the manual.
# Kept on purpose after an A/B on 2026-11-14 (qa_grounding_eval, llama3.2, 45 Qs):
# turning it off let 7 rule questions through as LLM answers; 6 were right, but one
# said "第二報的人數是填新增的" when the manual says cumulative (累計) — and the
# grounding post-check passed it because 5/6/11 all appear in the source. The user
# ruled to keep this check; a fallback to source text is slower to read, not wrong.
_RULE_RE = re.compile(
    r"不得|禁止|不能|不可|不准|不允許|不等於|不代表|只有|"
    r"僅(?:能|可|供|提供|限)|必須|必需|(?:須|需)(?:先|經|有|找|通過|完成|確認|核對|具|由)"
)
_LIST_PREFIX_RE = re.compile(r"(?m)^\s*(?:[-*•]\s+|\d+[.)、]\s+)")


def _rule_sentences(text: str) -> set[str]:
    # Keep comma/semicolon conditions together. PDF line wraps must not turn
    # "不\n可以" into a separate affirmative sentence. Preserve minus signs:
    # _norm() is unsuitable here because it would conflate N-1 and N1.
    text = _LIST_PREFIX_RE.sub("\x1e", text)
    parts = re.split(r"([。！？!?\x1e]+)", text)
    sentences = set()
    for index in range(0, len(parts), 2):
        sentence = re.sub(r"[\s*`]", "", parts[index]).strip('「」『』')
        end = parts[index + 1] if index + 1 < len(parts) else ''
        # A source question is not permission to assert the same words as fact.
        if sentence:
            sentences.add(sentence + ('?' if re.search(r'[？?]', end) else ''))
    return sentences


def rule_answer_requires_source(answer: str, source_texts: list[str]) -> bool:
    """Require extractive sentences for explicit rules; never infer permission.

    Source texts are the actual context chunks, not the question, generated
    citations, or all retrieved pages. No second LLM decides whether to pass.
    This does not prove completeness or resolve contradictory source documents.
    """
    if not any(_RULE_RE.search(re.sub(r"[\s*`]", "", text)) for text in source_texts):
        return False
    source_sentences = set().union(*(_rule_sentences(text) for text in source_texts))
    answer_sentences = _rule_sentences(_CITATION_RE.sub("", answer))
    return not answer_sentences or not answer_sentences.issubset(source_sentences)


def _is_pure_refusal(answer: str) -> bool:
    """True when every sentence of the answer is an "the manual doesn't say" refusal.

    A pure refusal asserts nothing, so the rule check has nothing to protect
    against; letting it run first would only replace the honest "手冊中沒有直接
    寫到這題" prefix with bare passages. A mixed answer ("可以…。手冊中沒有足夠
    資訊。") is not a pure refusal and still goes through the rule check.
    """
    sentences = [s for s in re.split(r"[。！？!?\n]+", _CITATION_RE.sub("", answer)) if s.strip()]
    return bool(sentences) and all(_INSUFFICIENT_RE.search(s) for s in sentences)

# 顏色／位置：只列「手冊有寫才說得出口」的描述詞。
# 這份清單刻意短——多一個詞就多一種誤殺，寧可漏抓也不要把正確答案打成 degraded。
_SCREEN_WORDS = (
    "紅色", "黃色", "綠色", "藍色", "橘色", "灰色", "白色", "黑色", "紫色",
    "左上", "右上", "左下", "右下", "左側", "右側", "上方", "下方",
    "底部", "頂端", "中間", "正中央",
)


def _norm(text: str) -> str:
    """比對用正規化：去掉 markdown 記號與空白、全形英數轉半形、小寫。

    來源段落裡的 `**無資料可填報**` 與回答裡的「無資料可填報」必須視為同一串，
    否則每個粗體詞都會被誤判成瞎掰（同 `qa_vault_check._norm` 的教訓）。
    """
    if not text:
        return ""
    folded = "".join(
        chr(ord(ch) - 0xFEE0) if "０" <= ch <= "ｚ" and ord(ch) - 0xFEE0 >= 0x30 else ch
        for ch in text
    )
    return _MARKUP_RE.sub("", folded).lower()


def _claims(answer: str, question: str) -> list:
    """從回答抽出具體宣稱；問句中的前提也必須由來源支持。"""
    body = _CITATION_RE.sub("", answer)
    body = _PAGE_RE.sub("", body)

    out = []
    for term in _QUOTED_RE.findall(body):
        term = term.strip()
        if term:
            out.append(term)
    out.extend(_NUM_RE.findall(body.translate(_FULLWIDTH_DIGITS)))
    for word in _SCREEN_WORDS:
        if word in body:
            out.append(word)
    # 去重但保留順序：同一個瞎掰詞重複三次不該在報表上算成三筆
    seen, unique = set(), []
    for c in out:
        if c not in seen:
            seen.add(c)
            unique.append(c)
    return unique


def _grounded(claim: str, haystack: str) -> bool:
    """逐段驗證連續原文，僅容許欄位括號、冒號及必填標記的差異。

    這是字面支持檢查，不是語意蘊含判定；無法證實的改寫退回來源。
    """
    if _NUM_RE.fullmatch(claim):
        return claim in _NUM_RE.findall(haystack.translate(_FULLWIDTH_DIGITS))
    needle = _norm(claim)
    formatted = _FIELD_FORMAT_RE.sub("", needle)
    for segment in _SOURCE_SEGMENT_RE.split(haystack):
        normalized = _norm(segment)
        if needle and needle in normalized:
            return True
        source = normalized if "必填" in needle else _REQUIRED_MARKER_RE.sub("", normalized)
        if formatted and formatted in _FIELD_FORMAT_RE.sub("", source):
            return True
    return False


def ungrounded_claims(answer: str, passages: str, question: str = "") -> list:
    """回答裡在手冊段落中找不到的具體宣稱（空清單＝全部落地）。"""
    return [c for c in _claims(answer, question) if not _grounded(c, passages)]


def _cited_pages(text: str) -> list:
    """從 LLM 回答抽出所有聲稱的出處頁碼（int 清單，可能為空）。"""
    return [int(m) for m in _PAGE_RE.findall(text or "")]


def _chunk_slides(chunk: dict) -> list:
    """這個 chunk 涵蓋的頁碼清單。

    ⚠ 階段 4 起一篇 note 涵蓋多頁（結案 = 36~39 頁），`slide` 只是 `slides[0]`。
    出處 post-check 若仍只比對單值，LLM 引用第 37 頁就會被當成造假 →
    大量誤降級成 degraded 原文直出。舊 KB 只有 `slide` → 照常運作。
    """
    slides = chunk.get("slides")
    if slides:
        return [int(s) for s in slides]
    single = chunk.get("slide")
    return [int(single)] if single is not None else []


def _citation_label(chunk: dict) -> str:
    """出處標示。有頁碼就用頁碼；report/opendata 沒有投影片 → 用篇名。

    沒有這一段的話，doc domain 的回答會因為「補不到頁碼」而一律 degraded。
    """
    single = chunk.get("slide")
    if single is not None:
        return f"第 {single} 頁"
    return str(chunk.get("title") or "知識庫")


def _snippet(chunk: dict, limit: int = 80) -> str:
    text = (chunk.get("text") or chunk.get("enriched_text") or "").strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _context_hits(hits: list) -> list:
    """真正要送進 LLM 的段落（2026-09-20 階段 5）。

    以前是 top-3 **全部**送，包括 cross-encoder 判定幾乎完全不相關的那兩段
    （實測第 2、3 名常常是 0.0001 這種數量級）。那不只是浪費 context：
    LLM 會從那些段落裡抓字，也會引用到它們的頁碼，等於**在答案裡混進錯的手冊內容**。

    有 `rerank_score` 時就用它篩；沒有（模型不可用／被關掉／舊呼叫端）→ 原樣回傳，
    行為與接線前完全一致。top-1 一律保留——它是通過拒答閘門的那一段，
    篩到一段都不剩會讓「已判定可以回答」與「沒有東西可以回答」自相矛盾。
    """
    if not hits or "rerank_score" not in hits[0]:
        return hits
    kept = [h for h in hits if (h.get("rerank_score") or 0.0) >= RERANK_VETO]
    return kept or hits[:1]


def _sources(hits: list) -> list:
    return [
        {
            "slide": h["chunk"].get("slide"),
            "slides": _chunk_slides(h["chunk"]),
            "title": h["chunk"].get("title", ""),
            "snippet": _snippet(h["chunk"]),
            "score": h["score"],
        }
        for h in hits
    ]


def answer_question(
    question: str,
    chunks: list,
    encode_fn: Optional[Callable] = None,
    llm_fn: Optional[Callable] = None,
    hits: Optional[list] = None,
) -> dict:
    """完整問答：檢索 → 門檻 → LLM 潤飾（失敗降級原文直出）。

    `hits`：呼叫端已用**同一組 question/chunks/encode_fn** 跑過 `hybrid_retrieve`
    時傳進來，省掉重算（自動分流已為選教材算過一次；每次都含 cross-encoder 重排）。
    """
    if hits is None:
        hits = hybrid_retrieve(question, chunks, encode_fn=encode_fn)
    if not hits or not is_confident_hit(hits[0]):
        return {
            "ok": True,
            "matched": False,
            "answer": "",
            "degraded": False,
            "sources": [],
        }

    # 拒答閘門判的是 top-1；送進 LLM 與回報給前端的來源則只留「夠相關」的那幾段。
    # 兩者用同一份 hits，出處 post-check 的合法頁碼集合才不會比實際給的段落還寬。
    hits = _context_hits(hits)

    passages = "\n\n".join(
        f"【{_citation_label(h['chunk'])}　{h['chunk'].get('title', '')}】\n{chunk_text(h['chunk'])}"
        for h in hits
    )
    user_prompt = f"手冊段落：\n{passages}\n\n同仁的問題：{question}"

    fn = llm_fn or call_llm
    llm_answer = fn(SYSTEM_PROMPT, user_prompt)

    # 手冊原文直出（不開天窗）：LLM 不可用、或 post-check 判定出處不可信時共用。
    degraded_result = {
        "ok": True,
        "matched": True,
        "answer": passages,
        "degraded": True,
        "sources": _sources(hits),
    }

    if not llm_answer:
        return degraded_result  # LLM 不可用

    # --- LLM 輸出 post-check：採用前驗證出處頁碼 ---------------------------------
    # 公務場景「答錯比答不出嚴重」：LLM 回答必須能對得上實際檢索到的手冊頁碼，
    # 出處標註永遠改寫為真實檢索頁碼，盡量保留潤飾文字；只有正文引用造假頁才退回原文。
    answer = llm_answer.strip()

    # Run before citation repair or insufficient-information handling: neither a
    # correct page number nor a later disclaimer can legitimize an earlier false
    # permission. Return the original context with its existing degraded flag.
    # Exception: a pure refusal makes no claim, so it keeps the honest-refusal
    # reply below (that branch never shows LLM text either way).
    source_texts = [h['chunk'][field] for h in hits
                    for field in ('title', 'text', 'enriched_text')
                    if h['chunk'].get(field)]
    if not _is_pure_refusal(answer) and rule_answer_requires_source(answer, source_texts):
        _log.warning("[QA] rule-bearing context: unverified paraphrase; returning source")
        return degraded_result

    # LLM 明說資訊不足：不能走補頁碼規則（會產生「沒足夠資訊（出處：第N頁）」矛盾句），
    # 依使用者拍板改為誠實拒答＋附最接近的手冊原文段落供參考。
    if _INSUFFICIENT_RE.search(answer):
        return {
            "ok": True,
            "matched": True,
            "answer": "手冊中沒有直接寫到這題。以下是最接近的手冊段落供參考：\n\n" + passages,
            "degraded": True,
            "sources": _sources(hits),
        }

    # 一篇 note 涵蓋多頁 → 用 slides 全集比對，否則引用第 37 頁會被當成造假
    retrieved_slides = {s for h in hits for s in _chunk_slides(h["chunk"])}
    cited = _cited_pages(answer)

    # 規則 1（造假頁碼）：先剝掉括號出處並改寫成 top source；若正文仍殘留造假頁碼才 degraded。
    if cited and any(page not in retrieved_slides for page in cited):
        cleaned = _CITATION_RE.sub("", answer).strip()
        if any(page not in retrieved_slides for page in _cited_pages(cleaned)):
            return degraded_result
        answer = f"{cleaned}（出處：{_citation_label(hits[0]['chunk'])}）"

    # 規則 1.5（grounding）：出處頁碼對了不代表那一頁真的寫了這件事。
    # 回答裡只要有一個「」畫面元素／數字／顏色位置詞在段落中找不到，
    # 就視為模型在描述它沒看到的畫面 → 退回原文直出（同「答錯比答不出嚴重」的一貫處置）。
    # ⚠ 不把 missing 塞進回傳值：`ok/matched/degraded/answer/sources` 這個 schema
    #   被前端、API 測試與 CLI 三方鎖定（C1–C7 與階段 5 全程未動）。要看是哪幾個詞
    #   被判不落地，呼叫 `ungrounded_claims()` 重算（評測腳本就是這樣做的）。
    missing = ungrounded_claims(answer, passages, question)
    if missing:
        _log.warning("[QA] grounding 退回原文直出；未落地宣稱=%s", missing)
        return degraded_result

    # 規則 2（缺出處）：回答完全沒帶頁碼 → 安全補上檢索 top source 的頁碼。
    # 一致策略：補頁碼（非 degraded）。理由：答案本就由 retrieved 段落生成，
    # 補的是「最相關來源」的真實頁碼，不會誤導；只有在無任何頁碼可補時才退而求其次。
    if not cited:
        answer = f"{answer}（出處：{_citation_label(hits[0]['chunk'])}）"

    return {
        "ok": True,
        "matched": True,
        "answer": answer,
        "degraded": False,
        "sources": _sources(hits),
    }
