"""Unit tests for backend.services.coreference（TODO-B5.2）。

驗證 rule-based 代名詞指代消解；不依賴 LLM。
"""
from __future__ import annotations

from backend.services.coreference import (
    AttributeLink,
    CorefLink,
    attribute_pii_to_persons,
    detect_pronouns,
    enrich_spans_with_coref,
    link_pronouns_to_names,
    rerank_with_llm,
)
from backend.services.privacy_classifier import (
    PIIKind,
    PIISpan,
    PrivacyLevel,
)


# ── detect_pronouns ──────────────────────────────────────


def test_detect_pronouns_finds_common_pronouns():
    text = "他與她在現場，該員也到場"
    found = detect_pronouns(text)
    texts = {t for _, _, t in found}
    assert "他" in texts
    assert "她" in texts
    assert "該員" in texts


def test_detect_pronouns_finds_roles():
    text = "傷者已送醫，民眾配合疏散，住戶皆撤離"
    found = detect_pronouns(text)
    texts = {t for _, _, t in found}
    assert "傷者" in texts
    assert "民眾" in texts
    assert "住戶" in texts


def test_detect_pronouns_empty_text():
    assert detect_pronouns("") == []


# ── link_pronouns_to_names: 基本鏈結 ─────────────────────


def test_link_within_same_sentence_higher_confidence():
    """同句內代名詞 → 高信心度。"""
    text = "傷者王大華住院，他需要繼續觀察。"
    links = link_pronouns_to_names(text)
    assert len(links) >= 1
    he_links = [l for l in links if l.pronoun_text == "他"]
    assert len(he_links) == 1
    assert "王大華" in he_links[0].name_span.text
    assert he_links[0].confidence >= 0.5


def test_link_across_sentence_still_works():
    """跨句但近距離（< MAX_DISTANCE）仍 link。"""
    text = "王大明到場指揮。他要求疏散民眾。"
    links = link_pronouns_to_names(text)
    he_links = [l for l in links if l.pronoun_text == "他"]
    assert len(he_links) == 1
    assert "王大明" in he_links[0].name_span.text


def test_link_returns_nearest_prior_name():
    """有 2 個人名候選 → 取距離最近者。"""
    text = "陳大山到場。後來王大明也到場。他開始指揮。"
    links = link_pronouns_to_names(text)
    he_links = [l for l in links if l.pronoun_text == "他"]
    assert len(he_links) == 1
    assert "王大明" in he_links[0].name_span.text


def test_link_skips_when_no_prior_name():
    """代名詞之前無人名 → 不 link。"""
    text = "他到場了。後來王大明確認狀況。"
    links = link_pronouns_to_names(text)
    he_links = [l for l in links if l.pronoun_text == "他"]
    assert he_links == []


def test_link_skips_distant_pronoun():
    """超過 MAX_DISTANCE_CHARS 不 link。"""
    text = "王大華住院。" + "中間段落隔很遠的內容" * 20 + "他在持續觀察中。"
    links = link_pronouns_to_names(text)
    he_links = [l for l in links if l.pronoun_text == "他"]
    assert he_links == []


def test_link_empty_text():
    assert link_pronouns_to_names("") == []


def test_link_no_pronouns_returns_empty():
    text = "傷者王大華住院觀察中。"
    links = link_pronouns_to_names(text)
    assert links == []


def test_link_no_names_returns_empty():
    text = "他到場後她也跟進。"
    links = link_pronouns_to_names(text)
    assert links == []


def test_link_works_with_role_pronouns():
    """「該員」等角色代詞也應 link。"""
    text = "王大華到場，該員為里長。"
    links = link_pronouns_to_names(text)
    role_links = [l for l in links if l.pronoun_text == "該員"]
    assert len(role_links) == 1


def test_link_confidence_decreases_with_distance():
    text_close = "王大明到場。他開始指揮。"
    text_far = "王大明到場。" + "中間有距離緩衝區域內容描述各種情境。" * 1 + "他開始指揮。"

    close = link_pronouns_to_names(text_close)
    far = link_pronouns_to_names(text_far)
    close_he = [l for l in close if l.pronoun_text == "他"]
    far_he = [l for l in far if l.pronoun_text == "他"]
    if close_he and far_he:
        assert close_he[0].confidence >= far_he[0].confidence


def test_link_explicit_name_spans_overrides_detection():
    """可注入預先偵測的 name_spans 避免重複偵測（performance）。"""
    text = "王大明指揮，他確認狀況。"
    fake_span = PIISpan(0, 3, "王大明", PIIKind.NAME_FULL, PrivacyLevel.L3_SENSITIVE, "○○○")
    links = link_pronouns_to_names(text, name_spans=[fake_span])
    assert len(links) >= 1
    assert links[0].name_span is fake_span


# ── rerank_with_llm（v0.1 預留）───────────────────────────


def test_rerank_returns_input_when_disabled():
    """LLM rerank 預設關閉，回傳原始 list。"""
    text = "王大華住院，他在觀察。"
    rule_links = link_pronouns_to_names(text)
    rerank = rerank_with_llm(text, rule_links, enable=False)
    assert rerank == rule_links


def test_rerank_with_enable_true_still_returns_input_v01():
    """v0.1 即使 enable=True 也僅 log，不修改 links。"""
    text = "王大華住院，他在觀察。"
    rule_links = link_pronouns_to_names(text)
    rerank = rerank_with_llm(text, rule_links, enable=True)
    assert rerank == rule_links


# ── enrich_spans_with_coref ──────────────────────────────


def test_enrich_returns_report_shape():
    text = "傷者王大明住院。他的電話是 0987-111-222。"
    report = enrich_spans_with_coref(text)
    assert "spans" in report
    assert "coref_links" in report
    assert "name_count" in report
    assert "pronoun_count" in report
    assert "linked_count" in report
    assert report["name_count"] >= 1
    assert report["pronoun_count"] >= 1
    assert report["linked_count"] >= 1


def test_enrich_clean_text():
    """無人名、無代名詞之乾淨文字 — 全部 0。"""
    text = "本縣現有開設臨時收容所 3 處。"
    report = enrich_spans_with_coref(text)
    assert report["name_count"] == 0
    assert report["pronoun_count"] == 0
    assert report["linked_count"] == 0


def test_method_field_is_rule_in_v01():
    text = "王大華住院，他在觀察。"
    links = link_pronouns_to_names(text)
    if links:
        assert links[0].method == "rule"


# ── A.5: 新限定式代名詞 ───────────────────────────────────


def test_detect_determiner_pronouns():
    """A.5：補抓「該名/該童/該男」等限定式指代。"""
    text = "陳大山在場，該名男子協助疏散，該童亦獲救"
    found = {t for _, _, t in detect_pronouns(text)}
    assert "該名" in found
    assert "該童" in found


# ── A.5: 屬性歸屬 attribute_pii_to_persons ───────────────


def test_attribute_phone_same_sentence():
    """A.5：同句「王大明的電話是X」→ 電話歸屬王大明（same_sentence）。"""
    text = "王大明的電話是0987-111-222。"
    links = attribute_pii_to_persons(text)
    assert len(links) == 1
    assert links[0].attribute_span.text == "0987-111-222"
    assert "王大明" in links[0].person_span.text
    assert links[0].via == "same_sentence"


def test_attribute_phone_via_coref():
    """A.5：「傷者王大明住院。他的電話是X」→ 經代名詞「他」歸屬王大明。"""
    text = "傷者王大明住院。他的電話是0987-111-222。"
    links = attribute_pii_to_persons(text)
    phone_links = [l for l in links if l.attribute_span.kind.value == "phone"]
    assert len(phone_links) == 1
    assert "王大明" in phone_links[0].person_span.text
    assert phone_links[0].via == "coref"


def test_attribute_skips_when_no_person():
    """A.5：無人名、無已解析代名詞 → 不歸屬（不可猜）。"""
    text = "聯絡電話0912-333-444需確認。"
    links = attribute_pii_to_persons(text)
    assert links == []


def test_attribute_empty_text():
    assert attribute_pii_to_persons("") == []


def test_enrich_includes_attribute_links():
    """A.5：enrich 報告應含 attribute_links 與 attributed_count。"""
    text = "傷者王大明住院。他的電話是0987-111-222。"
    report = enrich_spans_with_coref(text)
    assert "attribute_links" in report
    assert "attributed_count" in report
    assert report["attributed_count"] >= 1
    assert all(isinstance(a, AttributeLink) for a in report["attribute_links"])
