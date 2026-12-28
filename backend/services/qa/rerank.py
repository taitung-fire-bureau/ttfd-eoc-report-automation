# -*- coding: utf-8 -*-
"""QA 檢索重排（階段 5：本機 cross-encoder）。

為什麼需要它（2026-09-20 實測，59 題）
--------------------------------------
vault 把跨頁流程合併成一篇之後，排序變好（現場題庫 top-1 15/21 → 17/21），
但**拒答能力退步**（誤放 0 → 4）。病因是結構性的：

    `kw_score` ＝「問句的詞有多少比例出現在這個 chunk」，
    chunk 從一頁變成一整篇後，**任何問題的覆蓋率都會上升**。

實測手冊根本沒寫的「這個系統的操作畫面背景顏色可以自己調整嗎」拿到 kw=0.75，
比多數真命中還高——因為「系統／操作／畫面／顏色／調整」在合併後的筆記裡全都有。
三參數掃描證明**調門檻救不回來**：誤放歸零要 KW≥0.76，但漏答會從 4 題變 9 題。

向量與關鍵字都是「兩邊各自算出表示再比距離」，本來就分不出
「字面很像但答非所問」。cross-encoder 是把**問句與文件一起送進模型**判相關性，
正是用來分這件事的。

實測結論（2026-09-20，59 題＝舊 golden 33＋現場 26）
----------------------------------------------------------------------------
接上 reranker 之後，**舊的 47 頁 KB 反而全面優於 vault 26 篇**，
所以階段 4 的 KB 切換**不做**（vault 留著，詳見 devlog 的「為什麼不切」）：

    現場 26 題 top-1：舊 KB 15/21 → **20/21**；vault 最好也只有 20/21
    59 題誤放：舊 KB 0 → **0**；vault 任何門檻組合都無法歸零（最好 1）
    59 題漏答：舊 KB 4 → **1**；vault 最好 3（且該組態誤放 6）

vault 的問題是結構性的、reranker 也救不動：一篇筆記涵蓋 3~4 頁，
切成視窗逐一打分再取最大值時，**長筆記等於多抽幾次獎**，
手冊沒寫的問題總有某個視窗看起來像。頁級 chunk 沒有這個放大效應。

不得成為單點故障
----------------
模型載不起來（沒下載、沒網路、記憶體不足）→ `rerank()` 原樣回傳輸入，
呼叫端照舊用 `rank_score` 排序、用既有門檻判定。
這條路徑有測試釘住（`test_qa_rerank.py`），因為它是停電時唯一還會動的那條。
"""
from __future__ import annotations

import os
from typing import Optional

# 候選數：先用便宜的混合檢索撈 RERANK_CANDIDATES 篇，再用貴的 cross-encoder 精排。
# 47 頁的語料其實可以全部送進去，但保留這個設計是為了語料長大後不必改架構；
# 候選數也直接決定延遲（本機無 CUDA，一次 10 個候選實測中位數約 3 秒）。
RERANK_CANDIDATES = int(os.environ.get("QA_RERANK_CANDIDATES", "10"))

# 公開版不內建任何重排模型：請以 QA_RERANK_MODEL 指定符合機關資安規範之 cross-encoder，
# 並設 QA_RERANK=on 啟用；未指定模型時重排一律停用（功能完整，僅少一層精排）。
DEFAULT_RERANK_MODEL = ""

_MODEL = None
_LOAD_FAILED = False


def model_name() -> str:
    """目前設定的 cross-encoder。每次讀 env，測試才切得動。"""
    return os.environ.get("QA_RERANK_MODEL") or DEFAULT_RERANK_MODEL


def enabled() -> bool:
    """重排是否開啟。設 `QA_RERANK=off` 即完全不載入（出事時的第一個止血閥）。

    **每次呼叫都讀 env**，不在 import 時定案：測試要能逐項開關，
    而 import 時定案的常數在 `monkeypatch.setenv` 之後不會改變（靜默失效）。
    """
    return os.environ.get("QA_RERANK", "off").strip().lower() in {
        "on", "1", "true", "yes",
    }


def available() -> bool:
    """模型是否真的載得起來。第一次呼叫會嘗試載入（之後走快取）。"""
    return _load() is not None


def reset_cache() -> None:
    """清掉載入快取（僅供測試：切換 QA_RERANK / QA_RERANK_MODEL 後要重試載入）。"""
    global _MODEL, _LOAD_FAILED
    _MODEL = None
    _LOAD_FAILED = False


def _load_cross_encoder():
    """延遲載入選用 ML 套件；公開版未安裝時由呼叫端走降級路徑。"""
    from sentence_transformers import CrossEncoder

    return CrossEncoder


def _load():
    """載入 cross-encoder。失敗只記一次，不重試——不要每題都卡一次載入逾時。"""
    global _MODEL, _LOAD_FAILED
    # 開關先判、快取後判：載過之後才設 `QA_RERANK=off` 也要立刻停用，
    # 否則這個「止血閥」只在還沒載過模型的行程裡有效（常駐 sidecar 正好不是）。
    if not enabled():
        return None
    if _MODEL is not None:
        return _MODEL
    if _LOAD_FAILED:
        return None
    if not model_name():
        # 未指定 QA_RERANK_MODEL：公開版不內建模型，視同停用
        return None
    try:
        _MODEL = _load_cross_encoder()(model_name(), max_length=512)
    except Exception:  # noqa: BLE001
        # 沒下載模型／沒網路／記憶體不足 → 跳過 rerank，不讓問答整個停擺
        _LOAD_FAILED = True
        _MODEL = None
    return _MODEL


def _passage(chunk: dict) -> str:
    """送進 cross-encoder 的文件表示。

    刻意**不送整篇**：512 token 上限會把後半截掉，而截掉的常常正好是注意事項。
    改送「標題＋摘要＋別名＋正文前段」，讓被截掉的是細節而不是主題。

    ⚠ 這個 1500 字截斷只在 **chunk 本來就短** 的時候是無害的。
    現行 KB 是一頁一 chunk（中位數 306 字、最長 566 字），完全不會被截到。
    若哪天換成長 chunk（例如 vault 一篇涵蓋 3~4 頁，中位數 1495、最長 5057 字），
    這裡就會把答案截掉再問模型「這篇相不相關」，量出來的分數是假的——
    屆時要改成滑動視窗逐窗打分取最大值（2026-09-20 實測過，見階段 5 devlog）。
    """
    from backend.services.qa.retrieval import chunk_text

    parts = [
        str(chunk.get("title") or ""),
        str(chunk.get("summary") or ""),
        " ".join(str(a) for a in (chunk.get("aliases") or [])),
        chunk_text(chunk),
    ]
    return " ".join(p for p in parts if p)[:1500]


def rerank(question: str, hits: list, top_k: Optional[int] = None) -> list:
    """用 cross-encoder 重排 hits，回傳新清單（每筆多一個 `rerank_score`）。

    模型不可用 → **原樣回傳**（只截 top_k），不拋例外、不改變既有判定。
    """
    if not hits:
        return []
    model = _load()
    if model is None:
        return hits[:top_k] if top_k else hits

    try:
        pairs = [(question, _passage(h["chunk"])) for h in hits]
        scores = model.predict(pairs)
    except Exception:  # noqa: BLE001
        return hits[:top_k] if top_k else hits

    out = []
    for hit, score in zip(hits, scores, strict=False):
        new = dict(hit)
        new["rerank_score"] = round(float(score), 4)
        out.append(new)
    out.sort(key=lambda h: h["rerank_score"], reverse=True)
    return out[:top_k] if top_k else out
