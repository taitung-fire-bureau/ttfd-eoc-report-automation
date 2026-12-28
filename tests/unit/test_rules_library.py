"""Unit tests for backend.services.rules_library and degradation."""
from backend.services import rules_library
from backend.services.degradation import (
    FieldTier,
    build_degraded_payload,
    degrade_field,
    tier_for,
)


def test_rules_version_present():
    assert rules_library.rules_version() != "unknown"


def test_typhoon_whitelist():
    assert rules_library.validate_typhoon_name("海葵")
    assert not rules_library.validate_typhoon_name("三陀兒")


def test_township_whitelist():
    assert rules_library.validate_township("太麻里鄉")
    assert not rules_library.validate_township("太瑪莉")


def test_stt_correction_applies_and_reports():
    text = "三陀兒造成兔子流 需要車力"
    fixed, applied = rules_library.apply_stt_corrections(text)
    assert "山陀兒" in fixed
    assert "土石流" in fixed
    assert "撤離" in fixed
    categories = {a["category"] for a in applied}
    assert {"typhoon", "disaster", "action"}.issubset(categories)


def test_forbidden_terms_detected():
    hits = rules_library.check_forbidden_terms("據說災情可能嚴重")
    terms = {h["term"] for h in hits}
    assert "據說" in terms
    assert "可能嚴重" in terms


def test_forbidden_term_three_column_structure():
    """三欄結構：錯誤樣態 / 正確寫法 / 觸發條件"""
    hits = rules_library.check_forbidden_terms("據說現場狀況不堪設想")
    by_term = {h["term"]: h for h in hits}
    assert "據說" in by_term
    entry = by_term["據說"]
    # 三欄齊全
    for field in ("correct", "trigger", "reason", "severity", "category"):
        assert field in entry, f"forbidden_term entry missing field: {field}"
    assert entry["correct"], "correct (正確寫法) should not be empty"
    assert entry["trigger"], "trigger (觸發條件) should not be empty"
    assert entry["category"] == "speculation"


def test_forbidden_terms_cover_30_plus():
    """規則庫應有 30–50 條規則"""
    terms = rules_library.load_rules().get("forbidden_terms", [])
    assert len(terms) >= 30, f"expected ≥30 forbidden terms, got {len(terms)}"


def test_forbidden_terms_categorized():
    """每條禁用詞應標註 category，便於規則庫 v2 統計"""
    terms = rules_library.load_rules().get("forbidden_terms", [])
    categories = {t.get("category") for t in terms}
    # 至少涵蓋三類核心用詞
    for required in ("speculation", "quantifier", "magnitude"):
        assert required in categories, f"missing required category: {required}"


def test_known_disaster_types_nonempty():
    types = rules_library.known_disaster_types()
    assert "土石流" in types
    assert len(types) >= 20


# ── F1: context_type 分流（2026-05-14） ───────────────────────────────

def test_forbidden_terms_strict_by_default():
    """預設 context_type=None → 嚴格模式，量詞類仍應命中。"""
    hits = rules_library.check_forbidden_terms("撤離大約 9 位遊客一些問題產生")
    terms = {h["term"] for h in hits}
    assert "大約" in terms
    assert "一些" in terms


def test_forbidden_terms_meeting_minutes_exempts_quantifier():
    """會議紀錄語境豁免 quantifier 類（會議口語慣例）— lifecycle test §4.1 / §9.2 結論。"""
    hits = rules_library.check_forbidden_terms(
        "撤離大約 9 位遊客一些問題產生",
        context_type="meeting_minutes",
    )
    terms = {h["term"] for h in hits}
    assert "大約" not in terms, "meeting_minutes 應豁免 quantifier 類"
    assert "一些" not in terms, "meeting_minutes 應豁免 quantifier 類"


def test_forbidden_terms_meeting_minutes_still_blocks_speculation():
    """會議紀錄不豁免推測性用詞，正式公文紀錄仍禁用『據說』。"""
    hits = rules_library.check_forbidden_terms(
        "據說現場狀況可能嚴重",
        context_type="meeting_minutes",
    )
    terms = {h["term"] for h in hits}
    assert "據說" in terms
    assert "可能嚴重" in terms  # magnitude 類也保留


def test_forbidden_terms_unknown_context_falls_back_to_strict():
    """未知 context_type 應退回嚴格模式（fail-safe）。"""
    hits = rules_library.check_forbidden_terms(
        "撤離大約 9 位",
        context_type="some_unknown_type",
    )
    assert any(h["term"] == "大約" for h in hits)


def test_field_tier_defaults():
    assert tier_for("casualty_count") is FieldTier.CRITICAL
    # F2（2026-05-14）：rainfall_10min 為 snapshot → 改 SECONDARY；
    # 累計值改用 rainfall_cumulative_max_mm（IMPORTANT，可延用）
    assert tier_for("rainfall_10min") is FieldTier.SECONDARY
    assert tier_for("rainfall_1hr") is FieldTier.SECONDARY
    assert tier_for("rainfall_cumulative_max_mm") is FieldTier.IMPORTANT
    assert tier_for("remark") is FieldTier.SECONDARY
    assert tier_for("trend_summary") is FieldTier.DERIVED
    assert tier_for("unknown_field") is FieldTier.SECONDARY


def test_degrade_critical_rejects():
    res = degrade_field("casualty_count", current_value=None)
    assert res.rejected is True


def test_degrade_important_reuses_previous():
    """F2: 累積值欄位缺漏應延用上批"""
    res = degrade_field(
        "rainfall_cumulative_max_mm",
        current_value=None,
        previous_value=12.4,
    )
    assert res.value == 12.4
    assert res.reused_from == "T-3h"


def test_degrade_snapshot_rainfall_blanks_not_reuses():
    """F2: snapshot 類雨量缺漏應標『資料暫缺』而不延用過時值"""
    res = degrade_field("rainfall_10min", current_value=None, previous_value=12.4)
    assert res.value is None, "snapshot 不應延用前一報的值"
    assert res.reused_from is None
    assert res.note == "資料暫缺"


def test_degrade_secondary_blanks():
    res = degrade_field("remark", current_value=None)
    assert res.value is None
    assert res.note


def test_build_degraded_payload_reports_reuse_and_drop():
    # F2: rainfall_10min 已改 SECONDARY；用 rainfall_cumulative_max_mm 驗證 IMPORTANT reuse
    current = {
        "rainfall_cumulative_max_mm": None,
        "remark": None,
        "trend_summary": None,
    }
    previous = {"rainfall_cumulative_max_mm": 8.0}
    payload, report = build_degraded_payload(current, previous)
    assert payload["rainfall_cumulative_max_mm"] == 8.0
    assert "trend_summary" in report.dropped_fields
    assert "rainfall_cumulative_max_mm" in report.reused_fields
    assert report.fallback_used is True


def test_build_degraded_payload_critical_missing_rejects():
    current = {"casualty_count": None}
    _, report = build_degraded_payload(current, {})
    assert report.reject_reasons


# ── F6: 早期報的 CRITICAL 缺漏允許（2026-05-14） ──────────────────

def test_build_degraded_payload_early_report_critical_missing_not_rejected():
    """F6: seq ≤ 3 的早期報 CRITICAL 缺漏應視為合理（撤離尚未啟動）"""
    current = {"casualty_count": None, "evacuation_count": None}
    payload, report = build_degraded_payload(current, {}, report_seq=2)
    # 不應該寫進 reject_reasons
    assert not report.reject_reasons, f"早期報不應 reject，但實際 reject_reasons={report.reject_reasons}"
    # 但應該標註合理缺漏
    assert "casualty_count" in report.field_notes
    assert "早期報" in report.field_notes["casualty_count"]
    assert report.fallback_used is True


def test_build_degraded_payload_late_report_critical_missing_still_rejects():
    """F6 邊界：seq > 3 仍應 reject"""
    current = {"casualty_count": None}
    _, report = build_degraded_payload(current, {}, report_seq=10)
    assert report.reject_reasons


def test_build_degraded_payload_no_seq_defaults_to_strict():
    """F6 預設：未提供 report_seq 時行為與舊版相同（嚴格）"""
    current = {"casualty_count": None}
    _, report = build_degraded_payload(current, {})  # 無 report_seq
    assert report.reject_reasons


def test_build_degraded_payload_early_threshold_inclusive():
    """F6 邊界：seq == 3 仍視為早期報"""
    current = {"casualty_count": None}
    _, report = build_degraded_payload(current, {}, report_seq=3)
    assert not report.reject_reasons
    _, report4 = build_degraded_payload(current, {}, report_seq=4)
    assert report4.reject_reasons
