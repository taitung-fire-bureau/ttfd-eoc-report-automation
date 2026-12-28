# -*- coding: utf-8 -*-
"""QA 混合檢索（自 qa_query.py 拆出，權重 / 門檻 / 演算法原封不動）。

- 檢索優先：混合「jieba 關鍵字重疊 + 向量 cosine」，ASCII 代號（EMIC/E004…）精確匹配加權。
- 嵌入模型載不起來 → 純關鍵字檢索照樣可用（vec 分數記 0）。
"""
from __future__ import annotations

import math
import os
import re
from typing import Callable, Optional

# 嵌入模型強制離線（模型已在 HF 快取；沒快取就降級純關鍵字，不卡下載）。
# 放在本模組頂端：不論從 CLI 或直接 import 本套件，都會在載模型前生效。
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

# 檢索權重（用於「排序」分數；代號加權只影響排序，不能單獨開門 → 見 is_confident_hit）
VEC_WEIGHT = 0.55
KW_WEIGHT = 0.45
CODE_BONUS = 0.35

# --- 排序與開門分離（2026-09-19，階段 5）-------------------------------------
# 實測：26 題現場題庫 top-1 只對 15/21，
# 失敗多半是「撈到相鄰頁、答案不在裡面」（結案顏色撈到 p29、A1a 撈到 p43）。
# 病因：kw_score 是「問句 token 命中比例」，每個詞等重——
# 「EMIC」「災情」這種每頁都有的詞，和「A1a」「綠色」這種只有一頁有的詞算同樣分。
#
# 修法：引入 IDF 加權重疊（rare term 權重高），但**只拿來排序**：
#   - `score`（開門用）維持原公式不動 → KW_FLOOR/VEC_FLOOR/MATCH_THRESHOLD
#     以及 33 題 golden 的校準全部繼續有效，誤放底線不受影響。
#   - `rank_score`（排序用）＝ score + IDF_WEIGHT × kw_idf。
# 完整 BM25（含詞頻飽和）要等階段 4 新 ingest 存下 token 詞頻；
# 目前 KB 的 tokens 是去重集合，詞頻資訊已遺失，故先做 IDF 加權重疊。
IDF_WEIGHT = 0.45

# 代號加權的鑑別力閘門：出現在超過此比例文件中的代號不給 bonus。
# 實測誤放案例：「EMIC 可以看即時雨量嗎」「EMIC 系統當掉要打給誰」——
# `EMIC` 出現在 47 頁的每一頁、零鑑別力，卻被當成最強訊號 (+0.35) 直接開門。
CODE_DF_MAX = 0.30
CODE_DF_MIN_DOCS = 3   # 絕對下限：語料太小時比例沒有意義（見 _code_is_discriminative）
# MATCH_THRESHOLD：保留為總分地板（back-compat 匯出）；真正的拒答判斷在 is_confident_hit。
MATCH_THRESHOLD = 0.22
TOP_K = 3

# 多訊號拒答閘門（2026-06-13 T2，依 tests/golden/qa_golden.jsonl 真 KB 實測校準）。
# 公務場景「答錯比答不出嚴重」：寧可拒答，不靠單一弱訊號或代號巧合放行。
# 實測：17 個真命中 kw_score 全 ≥ 0.667；5 個該拒答 kw_score 全 ≤ 0.25、vec ≤ 0.46
# → 取兩者鴻溝間的門檻，並要求向量主導時至少有一個字面錨點（kw>0）。
KW_FLOOR = 0.55    # 關鍵字重疊達門檻 → 字面把握足夠（lexical-driven 命中）
VEC_FLOOR = 0.50   # 向量語意夠強，且有 IDF 加權字面錨點才採信（semantic-driven 命中）
IDF_ANCHOR = 0.10  # 字面錨點的最低鑑別力（取代舊的「kw > 0」——通用詞不算錨點）
# 2026-07-08（devlog 039）：代號命中重新可開門。保留常數供 back-compat 匯入，
# 但 2026-09-19 起**代號不再能開門**（見下方 is_confident_hit 的說明）。
CODE_KW_FLOOR = 0.30

# --- cross-encoder 閘門（2026-09-20，階段 5）---------------------------------
# 二維掃描 59 題（舊 golden 33 + 現場 26）＋ WP-C 的 15 題負向題得出：
# reranker 最好的用法是**同時當否決與開門**，兩個門檻各治一種病。
#
#   RERANK_VETO：舊門檻放行、但 cross-encoder 判不相關 → 否決（治誤放）
#   RERANK_OPEN：舊門檻擋下、但 cross-encoder 很有把握 → 開門（治漏答）
#
# 開門這半是「口語↔術語對不上」那批題的解藥：承辦說「沒東西可以填」、
# 手冊寫「無資料可填報」，字面與向量都對不上，但 cross-encoder 看得懂是同一件事。
# 實測 T_veto=0.05 / T_open=0.30：
#   現場 26 題 top-1 15/21 → 20/21、漏答 4 → 1、誤放 0 → 0、
#   15 題負向（非循環證據）誤放 8 → 3。
# 改動門檻必須以 backend/scripts/qa_rerank_sweep.py 重跑掃描，不要憑感覺調。
RERANK_VETO = 0.05
RERANK_OPEN = 0.30


def _base_confident(hit: dict) -> bool:
    """既有的 kw/vec/IDF 錨點門檻（2026-09-19 校準）。reranker 不可用時就只有這個。"""
    kw = hit.get("kw_score", 0.0)
    vec = hit.get("vec_score", 0.0)
    # 舊 KB／舊呼叫端沒有 kw_idf 欄位 → 退回 kw>0 的舊錨點語意，行為不變
    anchor = hit["kw_idf"] if "kw_idf" in hit else (IDF_ANCHOR if kw > 0.0 else 0.0)
    if hit.get("score", 0.0) < MATCH_THRESHOLD:
        return False
    if anchor < IDF_ANCHOR:
        return False
    return kw >= KW_FLOOR or vec >= VEC_FLOOR


def is_confident_hit(hit: dict) -> bool:
    """是否有把握回答（取代舊的「score ≥ MATCH_THRESHOLD」單一門檻）。

    matched 條件（任一）：
      1. kw_score ≥ KW_FLOOR 且 kw_idf ≥ IDF_ANCHOR    — 字面把握足夠
      2. vec_score ≥ VEC_FLOOR 且 kw_idf ≥ IDF_ANCHOR  — 語意夠強且有鑑別力錨點
    另要求總分仍 ≥ MATCH_THRESHOLD（防守縱深）。

    2026-09-19 重新校準（階段 5）——**代號不再能開門**
    ---------------------------------------------------
    舊規則 3「代號命中 + 中等字面重疊」實測會被 `EMIC` 這個字整碗端走：
    它出現在 47 頁的每一頁、零鑑別力，卻讓「EMIC 可以看即時雨量嗎」
    「EMIC 系統當掉要打電話給誰」這類手冊根本沒寫的問題拿到 +0.35 直接放行。

    而同一個 `EMIC` 也出現在該答的題目裡（「EMIC 要從哪個網址進去」），
    所以**代號本身無法區分該答與該拒**——真正的差別是問句裡其他罕見詞
    有沒有命中。因此改以 `kw_idf`（IDF 加權覆蓋率）當錨點，並刪掉代號開門。

    門檻由 59 題（舊 golden 33 + 現場題庫 26）實測搜尋得出：
    16 題該拒答者沒有任何一題 kw ≥ 0.55 或 vec ≥ 0.50。
    結果：誤放 2 → **0**，漏答 7 → 4（剩下 4 題是口語↔術語對不上，
    屬資料問題，由 vault 的 aliases 解決，不靠放寬門檻硬救）。

    ⚠ 現階段 IDF_ANCHOR 不影響任何一題判定（負例都先被 kw/vec 擋掉），
    保留它是為了擋「向量很高但一個有鑑別力的字都沒對上」的未來案例，
    不是因為它在這 59 題上有作用——這點不可對外宣稱成已驗證的防線。

    2026-09-20 加上 cross-encoder 閘門（階段 5）
    --------------------------------------------
    hit 帶 `rerank_score` 時改判：

        matched =（上述舊門檻通過 且 rerank ≥ RERANK_VETO）或 rerank ≥ RERANK_OPEN

    **沒有 `rerank_score` 就完全走舊路**——模型沒下載、載不起來、`QA_RERANK=off`、
    或呼叫端自己手組 hit，判定與 2026-09-19 校準完全一致，一個字都不變。
    這是刻意的：reranker 不得成為單點故障（見 `rerank.py` 的同名段落）。
    """
    base = _base_confident(hit)
    if "rerank_score" not in hit:
        return base
    rerank_score = hit.get("rerank_score") or 0.0
    if rerank_score >= RERANK_OPEN:
        return True
    return base and rerank_score >= RERANK_VETO

# ASCII 代號：純英文字串（EMIC）或英數混合代號（E004、A5）
_CODE_RE = re.compile(r"[A-Za-z]+\d+|[A-Za-z]{2,}")

_STOPWORDS = {
    "的", "了", "在", "是", "我", "要", "怎麼", "如何", "哪裡", "什麼",
    "請問", "可以", "嗎", "呢", "比較", "一下", "怎樣", "哪個", "進行",
}


def _tokenize(text: str) -> set:
    """jieba 斷詞 + 小寫 ASCII 代號；濾停用詞與單字元（中文單字噪音大）。"""
    import jieba  # 延遲載入：jieba 首載約 1 秒

    tokens = set()
    for tok in jieba.lcut(text):
        tok = tok.strip().lower()
        if not tok or tok in _STOPWORDS:
            continue
        if len(tok) >= 2 or tok.isascii():
            tokens.add(tok)
    for code in _CODE_RE.findall(text):
        tokens.add(code.lower())
    return tokens


def vectors_match_runtime(kb_metadata: dict) -> bool:
    """KB 向量所用的嵌入模型是否與目前 runtime 一致（T6 一致性護欄）。

    不一致 → 呼叫端應視 KB 向量不可信，剝除向量降級純關鍵字，
    避免拿維度/語意不符的向量默默算出垃圾 cosine。
    舊 KB 無 embedding_model 欄位 → 回 True（沿用既有行為，不擋）。
    """
    from backend.config import settings

    kb_model = (kb_metadata or {}).get("embedding_model") or (kb_metadata or {}).get("model")
    if not kb_model:
        return True
    return kb_model == settings.EMBEDDING_MODEL


def _chunk_tokens(chunk: dict) -> set:
    """chunk 的檢索 token。

    優先用 ingest 預先算好的 `tokens`（半年改版重跑 ingest 才更新）；
    舊 KB 無此欄位 → 即時 jieba 斷詞（向後相容，行為不變）。
    """
    tokens = chunk.get("tokens")
    if tokens:
        return set(tokens)
    return _tokenize(chunk_text(chunk))


def build_corpus_stats(chunks: list) -> dict:
    """語料統計：每個 token 的文件頻率（df）與文件總數。

    供 ①IDF 加權排序 ②代號鑑別力閘門 使用。
    純函式、無副作用；呼叫端可快取（語料固定時每次查詢結果相同）。
    """
    df: dict = {}
    for chunk in chunks:
        for tok in _chunk_tokens(chunk):
            df[tok] = df.get(tok, 0) + 1
    return {"df": df, "n_docs": len(chunks)}


def _idf(token: str, stats: dict) -> float:
    """平滑 IDF：越少文件出現的詞權重越高，全語料都有的詞趨近 0。"""
    n = stats.get("n_docs", 0)
    if not n:
        return 0.0
    df = stats.get("df", {}).get(token, 0)
    return math.log(1.0 + (n - df + 0.5) / (df + 0.5))


def _kw_idf_score(q_tokens: set, c_tokens: set, stats: dict) -> float:
    """IDF 加權的問句覆蓋率 ∈[0,1]：命中詞的 IDF 總和 ÷ 問句全部詞的 IDF 總和。

    與 kw_score 同樣是「覆蓋率」語意，差別只在每個詞的權重不再相等。
    """
    if not q_tokens:
        return 0.0
    total = sum(_idf(t, stats) for t in q_tokens)
    if total <= 0.0:
        return 0.0
    hit = sum(_idf(t, stats) for t in (q_tokens & c_tokens))
    return hit / total


def _code_is_discriminative(code: str, stats: dict) -> bool:
    """這個代號夠不夠稀有到可以當強訊號。

    `EMIC` 這種每份文件都有的字沒有鑑別力，給 bonus 只會製造誤放。
    語料統計不可得時回 True（維持舊行為，不主動改變既有判定）。

    ⚠ 只用比例會在小語料上失效：兩頁的測試語料裡 `E004` 出現 1 次就是 50%，
    比例超標，但它其實完全區分得開那兩頁。因此要**同時**超過比例與絕對筆數
    （至少 3 份文件都有）才判定為無鑑別力。
    """
    n = stats.get("n_docs", 0)
    if not n:
        return True
    df = stats.get("df", {}).get(code, 0)
    return not (df >= CODE_DF_MIN_DOCS and df / n > CODE_DF_MAX)


def _cosine(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def chunk_text(chunk: dict) -> str:
    return " ".join(
        s for s in (chunk.get("title", ""), chunk.get("text", ""), chunk.get("enriched_text", ""))
        if s
    )


_MODEL = None


def _default_encode(question: str):
    """真嵌入模型（與 A4 同款，settings.EMBEDDING_MODEL）。失敗交由呼叫端降級。"""
    global _MODEL
    if _MODEL is None:
        from sentence_transformers import SentenceTransformer

        from backend.config import settings

        _MODEL = SentenceTransformer(settings.EMBEDDING_MODEL)
    raw = _MODEL.encode(question)
    return raw.tolist() if hasattr(raw, "tolist") else list(raw)


def hybrid_retrieve(
    question: str,
    chunks: list,
    encode_fn: Optional[Callable] = None,
    top_k: int = TOP_K,
    corpus_stats: Optional[dict] = None,
) -> list:
    """混合檢索：回傳 [{chunk, score, rank_score, vec_score, kw_score, kw_idf,
    rerank_score?}]（`rerank_score` 只在 cross-encoder 可用時出現）。

    三段式：算分 → 依 rank_score 取 RERANK_CANDIDATES 個候選 → cross-encoder 精排。
    **依 rank_score 降冪排序，但 is_confident_hit 判的是 score（＋rerank_score）**——
    排序與開門刻意分離：排序可以用更聰明的訊號，開門的門檻則維持已校準的定義。

    encode_fn：把問句轉向量；None 時用真嵌入模型；拋例外 → 降級純關鍵字。
    corpus_stats：語料 df 統計；None 時當場計算（小語料成本可忽略，
                  呼叫端要跑整批題目時可先算一次傳進來）。
    """
    if not chunks:
        return []

    q_vec = None
    try:
        fn = encode_fn or _default_encode
        q_vec = fn(question)
    except Exception:
        q_vec = None  # 嵌入不可用 → 純關鍵字

    q_tokens = _tokenize(question)
    q_codes = {c.lower() for c in _CODE_RE.findall(question)}
    stats = corpus_stats or build_corpus_stats(chunks)

    scored = []
    for chunk in chunks:
        vec_score = 0.0
        vec = chunk.get("vector")
        if q_vec is not None and vec:
            # cosine ∈[-1,1] → 線性映射回 [0,1]（負相關視為 0）
            vec_score = max(0.0, _cosine(q_vec, vec))

        c_text = chunk_text(chunk)
        c_tokens = _chunk_tokens(chunk)
        kw_score = len(q_tokens & c_tokens) / len(q_tokens) if q_tokens else 0.0
        kw_idf = _kw_idf_score(q_tokens, c_tokens, stats)

        # 代號 bonus 要同時滿足「出現在本段」與「這個代號夠稀有」。
        # 少了後者，`EMIC` 會讓任何一頁都拿到 +0.35 → 實測造成 2 題誤放。
        code_bonus = CODE_BONUS if q_codes and any(
            code in c_text.lower() and _code_is_discriminative(code, stats)
            for code in q_codes
        ) else 0.0

        # score：開門用，公式不動（既有門檻與 golden 校準全部繼續有效）
        score = VEC_WEIGHT * vec_score + KW_WEIGHT * kw_score + code_bonus
        # rank_score：排序用，加上 IDF 加權重疊以拉開「罕見詞命中」與「通用詞命中」
        rank_score = score + IDF_WEIGHT * kw_idf

        scored.append({
            "chunk": chunk,
            "score": round(score, 4),
            "rank_score": round(rank_score, 4),
            "vec_score": round(vec_score, 4),
            "kw_score": round(kw_score, 4),
            "kw_idf": round(kw_idf, 4),
            "code_bonus": code_bonus,  # 供 is_confident_hit 第 3 條（代號開門）判斷
        })

    scored.sort(key=lambda h: h["rank_score"], reverse=True)

    # cross-encoder 精排（階段 5）：先用便宜的混合檢索撈候選，再用貴的模型重排。
    # 延遲載入 rerank：本模組會被 backend.services.qa.__init__ 匯入，
    # 在頂層 import 同套件的兄弟模組會撞到「套件初始化到一半」的循環匯入。
    from backend.services.qa import rerank as _rerank

    candidates = scored[:max(top_k, _rerank.RERANK_CANDIDATES)]
    # 模型不可用 → rerank() 原樣回傳並截 top_k，與未接線前逐位元相同。
    return _rerank.rerank(question, candidates, top_k=top_k)
