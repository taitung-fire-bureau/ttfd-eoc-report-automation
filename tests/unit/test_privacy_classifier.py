"""Unit tests for backend.services.privacy_classifier（TODO-B5）。

「雙版本 + 自動化去識別化」與
「Level 1 = 最低機密、可公開」之規則式 PII 偵測 / 屏蔽行為驗證。
"""
from __future__ import annotations

import pytest

from backend.services.privacy_classifier import (
    ClassificationReport,
    PIIKind,
    PIISpan,
    PrivacyLevel,
    build_classification_report,
    classify_overall_level,
    detect_pii_spans,
    level_at_least,
    redact_text,
)


# ── Level 比較 ────────────────────────────────────────────


def test_level_at_least_basic():
    assert level_at_least(PrivacyLevel.L3_SENSITIVE, PrivacyLevel.L1_PUBLIC) is True
    assert level_at_least(PrivacyLevel.L1_PUBLIC, PrivacyLevel.L3_SENSITIVE) is False
    assert level_at_least(PrivacyLevel.L2_INTERNAL, PrivacyLevel.L2_INTERNAL) is True


# ── PIISpan 邊界檢查 ──────────────────────────────────────


def test_piispan_rejects_invalid_indices():
    with pytest.raises(ValueError):
        PIISpan(-1, 5, "x", PIIKind.PHONE, PrivacyLevel.L3_SENSITIVE, "○")
    with pytest.raises(ValueError):
        PIISpan(5, 5, "x", PIIKind.PHONE, PrivacyLevel.L3_SENSITIVE, "○")


# ── detect_pii_spans 各類偵測 ────────────────────────────


def test_detects_national_id():
    text = "受傷民眾身分證號 A123456789 已通報健保署。"
    spans = detect_pii_spans(text)
    nid = [s for s in spans if s.kind == PIIKind.NATIONAL_ID]
    assert len(nid) == 1
    assert nid[0].text == "A123456789"
    assert nid[0].level == PrivacyLevel.L3_SENSITIVE


def test_detects_mobile_phone():
    text = "緊急聯絡電話 0912-345-678 已開放。"
    spans = detect_pii_spans(text)
    phones = [s for s in spans if s.kind == PIIKind.PHONE]
    assert len(phones) == 1
    assert phones[0].level == PrivacyLevel.L3_SENSITIVE


def test_detects_landline_phone():
    text = "縣府客服電話 08-0000000 全天開放。"
    spans = detect_pii_spans(text)
    phones = [s for s in spans if s.kind == PIIKind.PHONE]
    assert len(phones) == 1


def test_detects_license_plate():
    text = "車輛 ABC-1234 受困中。"
    spans = detect_pii_spans(text)
    plates = [s for s in spans if s.kind == PIIKind.LICENSE_PLATE]
    assert len(plates) == 1
    assert plates[0].text == "ABC-1234"


def test_detects_health_id_with_context_keyword():
    """B5.3：含「健保」鎖定詞時應命中。"""
    text = "病患健保卡號 123456789012 已登錄。"
    spans = detect_pii_spans(text)
    hids = [s for s in spans if s.kind == PIIKind.HEALTH_ID]
    assert len(hids) == 1


def test_health_id_without_context_not_detected():
    """B5.3：12 碼數字無 health 上下文 → 不偵測（避免誤抓 timestamp）。"""
    text = "Unix timestamp 1700000000000 已記錄"
    spans = detect_pii_spans(text)
    hids = [s for s in spans if s.kind == PIIKind.HEALTH_ID]
    assert hids == []


def test_health_id_context_keyword_within_window():
    """B5.3：context keyword 在 ±20 字內應命中。"""
    text = "健保 病患資料 123456789012 已輸入"  # "健保" 距離 number 約 7 字
    spans = detect_pii_spans(text)
    hids = [s for s in spans if s.kind == PIIKind.HEALTH_ID]
    assert len(hids) == 1


def test_health_id_context_keyword_too_far_not_detected():
    """B5.3：context keyword 超過 ±20 字 → 不命中。"""
    # 「健保」與 number 之間插入超過 20 字
    text = "健保 " + "資料記錄項目省略區段中略內容" * 5 + " 123456789012"
    spans = detect_pii_spans(text)
    hids = [s for s in spans if s.kind == PIIKind.HEALTH_ID]
    assert hids == []


def test_detects_casualty_with_age():
    text = "傷者林○華（68 歲）已送醫。"
    spans = detect_pii_spans(text)
    casualties = [s for s in spans if s.kind == PIIKind.CASUALTY_DETAIL]
    assert len(casualties) == 1
    assert casualties[0].level == PrivacyLevel.L3_SENSITIVE


# ── B5.1: 中文姓名 NER（jieba） ─────────────────────────


def test_detects_full_chinese_name_via_jieba():
    """B5.1：jieba nr tag 抓「林大華」。"""
    text = "通報人王大明已聯繫家屬"
    spans = detect_pii_spans(text)
    names = [s for s in spans if s.kind == PIIKind.NAME_FULL]
    assert len(names) >= 1
    assert any("王大明" in s.text for s in names)


def test_detects_masked_chinese_name():
    """B5.1：「李○華」遮罩格式 — 由 fallback regex 抓。"""
    text = "傷者李○華已送醫"
    spans = detect_pii_spans(text)
    names = [s for s in spans if s.kind == PIIKind.NAME_FULL]
    assert any("李○華" in s.text for s in names)


def test_name_with_age_prefers_casualty_detail():
    """B5.1：「林○華（68 歲）」應由 casualty_detail 拿下（更完整），name 不重複。"""
    text = "傷者林○華（68 歲）住院"
    spans = detect_pii_spans(text)
    casualties = [s for s in spans if s.kind == PIIKind.CASUALTY_DETAIL]
    names = [s for s in spans if s.kind == PIIKind.NAME_FULL]
    assert len(casualties) == 1
    # name 重疊於 casualty 範圍 → dedupe 應移除（casualty 較長）
    for n in names:
        c = casualties[0]
        # name 不應完全被 casualty 範圍包含
        assert not (n.start >= c.start and n.end <= c.end), \
            f"name {n.text}({n.start},{n.end}) overlaps casualty {c.text}({c.start},{c.end})"


def test_name_not_detect_non_name_nr_tag():
    """B5.1：jieba 偶有把「方向」/「白雲」等標 nr — 必須過濾。"""
    text = "確認方向後撤離至北方"
    spans = detect_pii_spans(text)
    names = [s for s in spans if s.kind == PIIKind.NAME_FULL]
    # 「方」不屬常見百家姓清單 → 應被過濾
    assert not any(s.text.startswith("方向") for s in names)


def test_name_not_detect_short_or_long():
    """B5.1：< 2 或 > 4 字不應視為姓名。"""
    text = "李 是其中一位救難員，王大華博士到場指揮，葉先生也參與"
    spans = detect_pii_spans(text)
    names = [s for s in spans if s.kind == PIIKind.NAME_FULL]
    for n in names:
        assert 2 <= len(n.text) <= 4


def test_name_redaction_strips_to_placeholder():
    """B5.1：redact 應把姓名轉為 ○○○ placeholder。"""
    text = "通報人王大明已聯繫"
    redacted = redact_text(text, PrivacyLevel.L1_PUBLIC)
    assert "王大明" not in redacted
    assert "○" in redacted


def test_pure_surname_alone_not_detected():
    """B5.1：單獨姓字（如「李先生」中「李」單字）不應抓 — 必須 ≥ 2 字。"""
    text = "李在現場指揮"
    spans = detect_pii_spans(text)
    names = [s for s in spans if s.kind == PIIKind.NAME_FULL]
    # 即使有可能 jieba 把「李」當人名，過濾後不應留
    assert not any(s.text == "李" for s in names)


# ── A.4: NER 強化（複姓 / 職稱錨定 / 台東地名防誤判）─────────


def test_detects_compound_surname_name():
    """A.4：複姓（歐陽）姓名應被偵測 — 原單姓清單會漏掉開頭非單姓字者。"""
    text = "歐陽明組長負責調度"
    spans = detect_pii_spans(text)
    names = [s for s in spans if s.kind == PIIKind.NAME_FULL]
    assert any(s.text == "歐陽明" for s in names)


def test_detects_masked_compound_surname():
    """A.4：遮罩格式複姓「司馬○華」由 fallback regex 抓。"""
    text = "傷者司馬○華送醫"
    spans = detect_pii_spans(text)
    names = [s for s in spans if s.kind == PIIKind.NAME_FULL]
    assert any("司馬○華" in s.text for s in names)


def test_title_anchored_masks_surname_keeps_title():
    """A.4：姓 + 職稱（王分隊長）→ 去識別化但職稱保留（Pattern A 只遮姓字）。"""
    text = "王分隊長率隊搶救"
    redacted = redact_text(text, PrivacyLevel.L1_PUBLIC)
    assert "王分隊長" not in redacted   # 已去識別化
    assert "分隊長" in redacted          # 職稱保留


def test_taitung_place_names_not_detected_as_names():
    """A.4：台東鄉鎮市（成功 / 池上 / 關山 / 長濱）不應被當人名遮蔽。"""
    place_words = {"成功", "池上", "關山", "長濱"}
    for text in ["成功鎮通報災情", "池上鄉長前往會勘", "關山鎮災情穩定", "長濱鄉道路中斷"]:
        spans = detect_pii_spans(text)
        names = [s.text for s in spans if s.kind == PIIKind.NAME_FULL]
        assert not any(n in place_words for n in names), \
            f"{text} 誤判地名為人名：{names}"


def test_title_plus_common_word_no_false_positive():
    """A.4：「鄉長成功連任」不應把「成功連」當人名（移除貪婪 Pattern B 後的回歸守護）。"""
    text = "鄉長成功連任後視察災區"
    spans = detect_pii_spans(text)
    names = [s.text for s in spans if s.kind == PIIKind.NAME_FULL]
    assert not any("成功" in n for n in names)


# ── A.5: PII 邊界修正（數字緊接中文時 \b 失效 → 漏抓 → 外洩）─────


def test_phone_detected_adjacent_to_chinese():
    """A.5：「電話是0987-111-222」（數字緊接中文、無空格）應被偵測。"""
    text = "他的電話是0987-111-222。"
    spans = detect_pii_spans(text)
    assert any(s.kind == PIIKind.PHONE and s.text == "0987-111-222" for s in spans)


def test_national_id_detected_adjacent_to_chinese():
    """A.5：「身分證A123456789」（緊接中文）應被偵測。"""
    text = "查得身分證A123456789屬實。"
    spans = detect_pii_spans(text)
    assert any(s.kind == PIIKind.NATIONAL_ID and s.text == "A123456789" for s in spans)


def test_phone_still_not_match_inside_longer_digit_run():
    """A.5：邊界修正後仍不應在更長數字串中誤切（避免誤抓）。"""
    text = "序號1209871112223456。"
    spans = detect_pii_spans(text)
    assert not any(s.kind == PIIKind.PHONE for s in spans)


def test_detects_detailed_address():
    text = "災情地點：範例路 234 號二樓"
    spans = detect_pii_spans(text)
    addrs = [s for s in spans if s.kind == PIIKind.ADDRESS_DETAIL]
    assert len(addrs) >= 1
    assert any(a.level == PrivacyLevel.L3_SENSITIVE for a in addrs)


def test_detects_rin_neighborhood():
    """『第 5 鄰』屬 L2_INTERNAL，不到 L3。"""
    text = "撤離範圍：太麻里鄉第 5 鄰住戶。"
    spans = detect_pii_spans(text)
    addrs = [s for s in spans if s.kind == PIIKind.ADDRESS_DETAIL]
    assert any(a.level == PrivacyLevel.L2_INTERNAL for a in addrs)


def test_detects_email_as_l2():
    text = "通報人 reviewer@ttfd.gov.tw 確認"
    spans = detect_pii_spans(text)
    uids = [s for s in spans if s.kind == PIIKind.USER_ID]
    assert len(uids) == 1
    assert uids[0].level == PrivacyLevel.L2_INTERNAL


def test_detects_internal_user_handle():
    text = "由 @reviewer_lin 接手處置"
    spans = detect_pii_spans(text)
    uids = [s for s in spans if s.kind == PIIKind.USER_ID]
    assert len(uids) == 1


def test_email_no_overcapture_adjacent_to_chinese():
    """A.5 後續：email 緊接中文時只抓 email 本身，不吃進前後中文（避免過度遮蔽）。"""
    text = "聯絡信箱reviewer@ttfd.gov.tw請洽"
    spans = detect_pii_spans(text)
    uids = [s for s in spans if s.kind == PIIKind.USER_ID]
    assert len(uids) == 1
    assert uids[0].text == "reviewer@ttfd.gov.tw"


def test_email_redaction_preserves_surrounding_chinese():
    """A.5 後續：遮蔽 email 後，旁邊中文應保留。"""
    redacted = redact_text("admin@ttfd.gov.tw的帳號", PrivacyLevel.L1_PUBLIC)
    assert "admin@ttfd.gov.tw" not in redacted
    assert "的帳號" in redacted


def test_internal_handle_no_overcapture_adjacent_to_chinese():
    """A.5 後續：@handle 緊接中文時不吃進中文。"""
    text = "由 @reviewer_lin接手處置"
    spans = detect_pii_spans(text)
    uids = [s for s in spans if s.kind == PIIKind.USER_ID]
    assert len(uids) == 1
    assert uids[0].text == "@reviewer_lin"


def test_no_spans_for_clean_public_text():
    text = "本縣現有開設臨時收容所 3 處，總計收容 120 人。"
    spans = detect_pii_spans(text)
    assert spans == []


def test_empty_text_returns_empty_list():
    assert detect_pii_spans("") == []
    assert detect_pii_spans(None) == []  # type: ignore[arg-type]


def test_spans_are_sorted_by_position():
    text = "電話 0912-111-222，車牌 XYZ-9999，身分證 B987654321。"
    spans = detect_pii_spans(text)
    positions = [s.start for s in spans]
    assert positions == sorted(positions)


def test_dedupe_overlapping_keeps_higher_level():
    """email match 與 internal handle match 重疊 — 應保留 email 一個。"""
    text = "聯絡 admin@ttfd.gov.tw 處置"
    spans = detect_pii_spans(text)
    uids = [s for s in spans if s.kind == PIIKind.USER_ID]
    # 不應重複偵測 — email 內含 @admin 子序列
    assert len(uids) == 1


# ── redact_text ───────────────────────────────────────────


def test_redact_to_l1_strips_all_sensitive():
    text = "傷者王○明（45 歲），身分證 A123456789，電話 0987-111-222"
    redacted = redact_text(text, PrivacyLevel.L1_PUBLIC)
    assert "A123456789" not in redacted
    assert "0987-111-222" not in redacted
    assert "45 歲" not in redacted
    assert "○" in redacted   # placeholder 仍可讀


def test_redact_to_l2_keeps_internal_strips_sensitive():
    """目標 L2 — 應屏蔽 L3 但保留 L2（如鄰別、email）。"""
    text = "身分證 A123456789，撤離至第 5 鄰，通報 reviewer@ttfd.gov.tw"
    redacted = redact_text(text, PrivacyLevel.L2_INTERNAL)
    assert "A123456789" not in redacted
    # 鄰別 + email 屬 L2 — 不被屏蔽
    assert "第 5 鄰" in redacted
    assert "reviewer@ttfd.gov.tw" in redacted


def test_redact_to_l3_keeps_everything():
    text = "身分證 A123456789，電話 0987-111-222"
    redacted = redact_text(text, PrivacyLevel.L3_SENSITIVE)
    assert redacted == text


def test_redact_handles_empty_text():
    assert redact_text("", PrivacyLevel.L1_PUBLIC) == ""


def test_redact_preserves_surrounding_text():
    text = "受傷民眾 A123456789 住院觀察中。"
    redacted = redact_text(text, PrivacyLevel.L1_PUBLIC)
    assert redacted.startswith("受傷民眾 ")
    assert redacted.endswith(" 住院觀察中。")


def test_redact_with_explicit_spans():
    """可以注入預先偵測的 spans 避免重複偵測（performance）。"""
    text = "身分證 A123456789 已通報。"
    spans = detect_pii_spans(text)
    redacted = redact_text(text, PrivacyLevel.L1_PUBLIC, spans=spans)
    assert "A123456789" not in redacted


def test_redact_idempotent():
    """已 redact 過的文字再 redact 應該不變。"""
    text = "電話 0987-111-222"
    once = redact_text(text, PrivacyLevel.L1_PUBLIC)
    twice = redact_text(once, PrivacyLevel.L1_PUBLIC)
    assert once == twice


# ── classify_overall_level ────────────────────────────────


def test_overall_level_for_clean_text_is_l1():
    assert classify_overall_level("收容所開設 3 處，總計 120 人") == PrivacyLevel.L1_PUBLIC


def test_overall_level_returns_max_of_spans():
    text = "撤離至第 5 鄰（L2），身分證 A123456789（L3）"
    assert classify_overall_level(text) == PrivacyLevel.L3_SENSITIVE


def test_overall_level_only_l2_text():
    text = "通報人 reviewer@ttfd.gov.tw 確認狀況"
    assert classify_overall_level(text) == PrivacyLevel.L2_INTERNAL


# ── ClassificationReport ──────────────────────────────────


def test_classification_report_counts_by_kind_and_level():
    text = (
        "傷者王○明（45 歲），身分證 A123456789，"
        "電話 0987-111-222，撤離至第 5 鄰"
    )
    report = build_classification_report(text)
    assert isinstance(report, ClassificationReport)
    assert report.overall_level == PrivacyLevel.L3_SENSITIVE
    assert report.counts_by_kind.get(PIIKind.NATIONAL_ID.value) == 1
    assert report.counts_by_kind.get(PIIKind.PHONE.value) == 1
    assert report.counts_by_kind.get(PIIKind.CASUALTY_DETAIL.value) == 1
    assert report.counts_by_level.get(PrivacyLevel.L3_SENSITIVE.value) >= 3


def test_classification_report_empty_text():
    report = build_classification_report("")
    assert report.overall_level == PrivacyLevel.L1_PUBLIC
    assert report.spans == []
    assert report.counts_by_kind == {}


def test_classification_report_clean_text():
    report = build_classification_report("收容所開設 3 處")
    assert report.overall_level == PrivacyLevel.L1_PUBLIC
    assert report.spans == []
