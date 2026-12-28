"""
Coreference rerank — 跨句代名詞指代消解服務（TODO-B5.2）。

對應 docs/technical/privacy_classification.md §6 限制「無跨句 coreference」。

使用情境：
    text = "傷者王大華住院。他的電話是 0987-111-222。"
    → 「他」指代「王大華」（前句的人名）
    → 將電話與姓名 link，可在 KPI / audit / 強化 redaction 中使用

設計：
- **v0.1：rule-based proximity + 代名詞清單**
  - 掃描 PRONOUNS（他/她/該員/此人/患者/傷者/民眾/當事人 等）
  - 對每個代名詞找「之前最近的人名 span」（同段內 / 跨句容忍）
  - 不依賴 LLM，無外部呼叫 → 測試友善
- **A.5 強化（2026-05-22）**
  - 擴充限定式指代（該名/該童/該婦/該男/該女/該生）
  - **屬性歸屬** `attribute_pii_to_persons()`：把同句的 PII 屬性（電話/身分證/
    健保/車牌/門牌）歸屬到人名 —— 直接同句，或經代名詞 coref 解析到人名。
    實現本模組開頭宣稱的「將電話與姓名 link」用途，供內部稽核 / KPI 用。
- **預留 LLM hook**：`rerank_with_llm()` 為可選擴充點，
  目前回 None；後續若接 Ollama 可在此實作 prompt-based rerank

不保證精度極高（無 entity disambiguation / 長距代名詞 / 性別匹配），
但對「同段、相鄰 1-2 句、僅一個人名候選」場景應用率約 80-90%。

Out of scope：
- 跨段落代名詞
- 性別 / 數量匹配（中文「他」常通用）
- 多人名候選的 reranking（v0.1 採「最近距離 + 同段內」啟發式）
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Optional

from backend.services.privacy_classifier import (
    PIIKind,
    PIISpan,
    detect_pii_spans,
)

logger = logging.getLogger(__name__)


# 中文常見人指代名詞 + 角色稱謂（指向「人」之代詞）
# A.5：補限定式指代「該名/該童/該婦/該男/該女/該生」（EOC 報告常見、明確回指前述人物）。
# 注意長詞排前面（該名 早於 該員/該人），避免「該名」被「該」類短詞先吃掉。
_PRONOUN_PATTERN = re.compile(
    r"該名|該童|該婦|該男|該女|該生|他|她|該員|該人|此人|當事人|本人|患者|傷者|罹難者|民眾|住戶|居民"
)

# 句子斷點（中英文標點）
_SENTENCE_BREAK = re.compile(r"[。！？\n]")

# 同段內代名詞與人名距離上限（字元）— 超出視為無關
_MAX_DISTANCE_CHARS = 80


@dataclass
class CorefLink:
    """單一代名詞指代鏈結。

    Args:
        pronoun_span: 代名詞在原文中的位置（start, end）
        pronoun_text: 命中的代名詞文字
        name_span: 指代的人名 PIISpan
        confidence: 信心度 0.0–1.0（rule-based 採距離倒數 + 同句加分）
        method: "rule" / "llm"（v0.1 永為 "rule"）
    """
    pronoun_span: tuple[int, int]
    pronoun_text: str
    name_span: PIISpan
    confidence: float
    method: str = "rule"


# A.5：可歸屬到人的 PII 屬性類別（電話 / 身分證 / 健保 / 車牌 / 門牌）
_ATTRIBUTE_KINDS = (
    PIIKind.PHONE,
    PIIKind.NATIONAL_ID,
    PIIKind.HEALTH_ID,
    PIIKind.LICENSE_PLATE,
    PIIKind.ADDRESS_DETAIL,
)


@dataclass
class AttributeLink:
    """單一 PII 屬性 → 人名的歸屬（A.5）。

    Args:
        attribute_span: 屬性 PII span（電話 / 身分證 …）
        person_span: 歸屬到的人名 PIISpan
        via: "same_sentence"（同句直接）/ "coref"（經代名詞解析）
        confidence: 信心度 0.0–1.0
    """
    attribute_span: PIISpan
    person_span: PIISpan
    via: str
    confidence: float


# ── 主 API ────────────────────────────────────────────────


def detect_pronouns(text: str) -> list[tuple[int, int, str]]:
    """找出所有代名詞位置；回傳 [(start, end, text)]。"""
    if not text:
        return []
    return [(m.start(), m.end(), m.group()) for m in _PRONOUN_PATTERN.finditer(text)]


def link_pronouns_to_names(
    text: str,
    name_spans: Optional[list[PIISpan]] = None,
) -> list[CorefLink]:
    """把文字中的代名詞鏈結到最近的（之前出現的）人名 span。

    Args:
        text: 原文
        name_spans: 預先偵測之人名 spans（可選）；缺則自動偵測

    Returns:
        list[CorefLink] — 依代名詞出現位置排序。對於找不到候選人名的
        代名詞，**不會回傳 link**（不可猜）。
    """
    if not text:
        return []
    if name_spans is None:
        all_spans = detect_pii_spans(text)
        name_spans = [s for s in all_spans
                      if s.kind in (PIIKind.NAME_FULL, PIIKind.CASUALTY_DETAIL)]
    if not name_spans:
        return []

    pronouns = detect_pronouns(text)
    if not pronouns:
        return []

    # 預先找出所有句子起點（含 0）— 用於同句加分
    sentence_starts = [0] + [m.end() for m in _SENTENCE_BREAK.finditer(text)]

    def _same_sentence(pos_a: int, pos_b: int) -> bool:
        # 兩個位置間沒有句子斷點 → 同句
        low, high = min(pos_a, pos_b), max(pos_a, pos_b)
        return not any(low < s < high for s in sentence_starts)

    links: list[CorefLink] = []
    for ps, pe, ptext in pronouns:
        # 找在代名詞之前出現的人名（按距離由近到遠）
        prior_names = sorted(
            [n for n in name_spans if n.end <= ps],
            key=lambda n: ps - n.end,
        )
        if not prior_names:
            continue
        nearest = prior_names[0]
        distance = ps - nearest.end
        if distance > _MAX_DISTANCE_CHARS:
            continue

        # 信心度：距離越近越高；同句加 0.2；跨段不扣（句子斷點是常見的）
        conf = max(0.0, 1.0 - distance / _MAX_DISTANCE_CHARS)
        if _same_sentence(ps, nearest.end):
            conf = min(1.0, conf + 0.2)

        links.append(CorefLink(
            pronoun_span=(ps, pe),
            pronoun_text=ptext,
            name_span=nearest,
            confidence=round(conf, 3),
        ))

    return links


def attribute_pii_to_persons(
    text: str,
    spans: Optional[list[PIISpan]] = None,
    links: Optional[list[CorefLink]] = None,
) -> list[AttributeLink]:
    """把 PII 屬性（電話 / 身分證 / 門牌 …）歸屬到人名（A.5）。

    兩條路徑（保守，皆限「同句」）：
      1. **同句直接**：屬性與人名同句 → 取同句內最近人名（conf 0.9）
      2. **經代名詞**：屬性所在句有代名詞，且該代名詞已 coref 到某人名
         → 歸屬到該人名（conf = 該 coref link 信心度，上限 0.85）

    找不到同句人名 / 同句已解析代名詞者 **不歸屬**（不可猜）。

    Args:
        text: 原文
        spans: 預先偵測之 PII spans（可選）
        links: 預先算好的 coref links（可選）
    """
    if not text:
        return []
    if spans is None:
        spans = detect_pii_spans(text)
    attr_spans = [s for s in spans if s.kind in _ATTRIBUTE_KINDS]
    if not attr_spans:
        return []
    name_spans = [s for s in spans
                  if s.kind in (PIIKind.NAME_FULL, PIIKind.CASUALTY_DETAIL)]
    if links is None:
        links = link_pronouns_to_names(text, name_spans=name_spans)

    sentence_starts = [0] + [m.end() for m in _SENTENCE_BREAK.finditer(text)]

    def _same_sentence(pos_a: int, pos_b: int) -> bool:
        low, high = min(pos_a, pos_b), max(pos_a, pos_b)
        return not any(low < s < high for s in sentence_starts)

    results: list[AttributeLink] = []
    for attr in attr_spans:
        # 1. 同句直接：取同句內、與屬性距離最近的人名
        same_names = [n for n in name_spans if _same_sentence(attr.start, n.start)]
        if same_names:
            nearest = min(same_names, key=lambda n: abs(attr.start - n.start))
            results.append(AttributeLink(attr, nearest, "same_sentence", 0.9))
            continue
        # 2. 經代名詞：同句代名詞已 coref 到人名
        coref_cand = next(
            (lk for lk in links if _same_sentence(attr.start, lk.pronoun_span[0])),
            None,
        )
        if coref_cand is not None:
            results.append(AttributeLink(
                attr, coref_cand.name_span, "coref",
                round(min(0.85, coref_cand.confidence), 3),
            ))
    return results


# ── LLM hook（未實作，預留）─────────────────────────────


def rerank_with_llm(
    text: str,
    links: list[CorefLink],
    *,
    enable: bool = False,
) -> list[CorefLink]:
    """可選 LLM rerank — 對 rule-based 結果做 confidence 修正。

    v0.1 永遠回傳原 links（不接 LLM 呼叫）。後續若接 Ollama：
    1. 將 text + links 整理為 prompt
    2. 解析 LLM 回覆中的「pronoun → name」對應
    3. 對 link.confidence 做 +/- 修正，method 改為 "llm"

    Args:
        enable: 必須顯式 True 才會嘗試呼叫（避免測試誤觸）
    """
    if not enable:
        return links
    logger.info("[coreference] LLM rerank 尚未實作（v0.2 預留）")
    return links


# ── 整合：替 PII spans 補上 coref 連結資訊 ───────────────


def enrich_spans_with_coref(text: str) -> dict:
    """把 detect_pii_spans 結果 + coref links 合併為一份 report。

    用於 KPI / audit — 例如 PHONE 偵測 + coref 後可標「該電話歸屬之姓名」，
    強化內部稽核可讀性（外部版仍走 redact_text 屏蔽到 L1）。
    """
    spans = detect_pii_spans(text)
    name_spans = [s for s in spans if s.kind in (PIIKind.NAME_FULL, PIIKind.CASUALTY_DETAIL)]
    links = link_pronouns_to_names(text, name_spans=name_spans)
    attribute_links = attribute_pii_to_persons(text, spans=spans, links=links)
    return {
        "spans": spans,
        "coref_links": links,
        "attribute_links": attribute_links,
        "name_count": len(name_spans),
        "pronoun_count": sum(1 for _ in detect_pronouns(text)),
        "linked_count": len(links),
        "attributed_count": len(attribute_links),
    }
