"""格式規則（第一道固定規則）單元測試 — 階段 4 / DEVLOG-060。

涵蓋本階段需求 A 的六項：必填欄位、型別、日期時間、單位、schema、空值政策。
每項都有「成功」與「失敗」兩面，另加規則外置（改 YAML 行為跟著變）與 fail-safe 回退。

執行：
    python -m pytest tests/unit/test_format_rules.py -q
"""

from datetime import timedelta

import pytest

from backend.isa.primitives import now_taipei
from backend.services import format_rules as fr


def _now_iso() -> str:
    return now_taipei().strftime("%Y-%m-%dT%H:%M:%S")


def _chunk(**overrides) -> dict:
    base = {
        "evidence_id": "EVD-20260829-CWA-001",
        "source_type": "CWA_API",
        "observation_time": _now_iso(),
        "content_summary": "臺東市 10 分鐘累積雨量 5.0 毫米",
    }
    base.update(overrides)
    return base


def _rule_ids(violations) -> set:
    return {v["rule_id"] for v in violations}


# ═══════════════════════════════════════════════════════════════
# A-1 必填欄位
# ═══════════════════════════════════════════════════════════════

class TestRequiredFields:
    def test_complete_chunk_passes(self):
        assert fr.validate_chunk(_chunk(), now_taipei()) == []

    def test_missing_field_is_reported(self):
        v = fr.validate_chunk(_chunk(content_summary=""), now_taipei())
        assert fr.RULE_REQUIRED in _rule_ids(v)
        assert any("content_summary" in x["message"] for x in v)

    def test_required_violation_is_blocking(self):
        v = fr.validate_chunk(_chunk(evidence_id=""), now_taipei())
        req = [x for x in v if x["rule_id"] == fr.RULE_REQUIRED]
        assert req and all(x["blocking"] for x in req)


# ═══════════════════════════════════════════════════════════════
# A-2 空值政策（明確區分 None / "" / 空白 / 0 / False）
# ═══════════════════════════════════════════════════════════════

class TestNullPolicy:
    def test_none_is_missing(self):
        assert fr.is_missing(None) is True

    def test_empty_string_is_missing(self):
        assert fr.is_missing("") is True

    def test_whitespace_only_is_missing(self):
        assert fr.is_missing("   ") is True

    def test_zero_is_not_missing(self):
        """0 是有效數值，不是缺漏。

        階段 4 之前 Format Gate 用 `not chunk.get(f)` 判斷，0 會被當成沒填——
        這在「死亡 0 人」「累計撤離 0 人」這類欄位上是實質錯誤。
        """
        assert fr.is_missing(0) is False
        assert fr.is_missing(0.0) is False

    def test_false_is_not_missing(self):
        assert fr.is_missing(False) is False

    def test_empty_collection_is_missing(self):
        assert fr.is_missing([]) is True
        assert fr.is_missing({}) is True

    def test_non_empty_values_are_present(self):
        assert fr.is_missing("有值") is False
        assert fr.is_missing([1]) is False

    def test_policy_is_configurable(self):
        policy = {**fr._DEFAULT_RULES["null_policy"], "zero_is_missing": True}
        assert fr.is_missing(0, policy) is True


# ═══════════════════════════════════════════════════════════════
# A-3 型別
# ═══════════════════════════════════════════════════════════════

class TestFieldTypes:
    def test_correct_types_pass(self):
        assert fr.RULE_TYPE not in _rule_ids(fr.validate_chunk(_chunk(), now_taipei()))

    def test_wrong_type_is_reported(self):
        v = fr.validate_chunk(_chunk(evidence_id=12345), now_taipei())
        assert fr.RULE_TYPE in _rule_ids(v)
        assert any("期望 str" in x["message"] for x in v)

    def test_type_check_skips_absent_fields(self):
        chunk = _chunk()
        chunk.pop("sha256_hash", None)
        assert fr.RULE_TYPE not in _rule_ids(fr.validate_chunk(chunk, now_taipei()))

    def test_type_violation_is_blocking(self):
        v = fr.validate_chunk(_chunk(content_summary=123), now_taipei())
        types = [x for x in v if x["rule_id"] == fr.RULE_TYPE]
        assert types and all(x["blocking"] for x in types)


# ═══════════════════════════════════════════════════════════════
# A-4 列舉白名單
# ═══════════════════════════════════════════════════════════════

class TestEnums:
    @pytest.mark.parametrize("src", ["CWA_API", "Fire_Dept_Scraper", "Diff_Log"])
    def test_valid_source_types_pass(self, src):
        v = fr.validate_chunk(_chunk(source_type=src), now_taipei())
        assert fr.RULE_ENUM not in _rule_ids(v)

    def test_invalid_source_type_is_reported(self):
        v = fr.validate_chunk(_chunk(source_type="MADE_UP"), now_taipei())
        assert fr.RULE_ENUM in _rule_ids(v)
        assert any("MADE_UP" in x["message"] for x in v)


# ═══════════════════════════════════════════════════════════════
# A-5 日期時間
# ═══════════════════════════════════════════════════════════════

class TestDatetime:
    def test_current_time_passes(self):
        v = fr.validate_chunk(_chunk(), now_taipei())
        assert fr.RULE_DATETIME not in _rule_ids(v)

    def test_unparseable_is_reported(self):
        v = fr.validate_chunk(_chunk(observation_time="不是時間"), now_taipei())
        assert fr.RULE_DATETIME in _rule_ids(v)
        assert any("無法解析" in x["message"] for x in v)

    def test_too_old_is_reported(self):
        old = (now_taipei() - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S")
        v = fr.validate_chunk(_chunk(observation_time=old), now_taipei())
        assert any("超出合理範圍" in x["message"] for x in v)

    def test_future_time_is_also_reported(self):
        """±24hr 是對稱檢查——未來時間同樣不合理。"""
        future = (now_taipei() + timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S")
        v = fr.validate_chunk(_chunk(observation_time=future), now_taipei())
        assert any("超出合理範圍" in x["message"] for x in v)

    def test_boundary_inside_window_passes(self):
        edge = (now_taipei() - timedelta(hours=23)).strftime("%Y-%m-%dT%H:%M:%S")
        v = fr.validate_chunk(_chunk(observation_time=edge), now_taipei())
        assert fr.RULE_DATETIME not in _rule_ids(v)

    def test_multiple_formats_supported(self):
        assert fr.parse_datetime("2026-08-29 10:00:00") is not None
        assert fr.parse_datetime("2026-08-29T10:00:00") is not None
        assert fr.parse_datetime("garbage") is None


# ═══════════════════════════════════════════════════════════════
# A-6 schema
# ═══════════════════════════════════════════════════════════════

class TestSchema:
    def test_valid_chunk_has_no_schema_violation(self):
        v = fr.validate_chunk(_chunk(), now_taipei())
        assert fr.RULE_SCHEMA not in _rule_ids(v)

    def test_type_mismatch_surfaces_as_schema_violation(self):
        v = fr.validate_chunk(_chunk(observation_time=["not", "a", "string"]), now_taipei())
        assert fr.RULE_SCHEMA in _rule_ids(v)

    def test_non_dict_chunk_does_not_raise(self):
        v = fr.validate_chunk("我不是 dict", now_taipei())
        assert fr.RULE_SCHEMA in _rule_ids(v)


# ═══════════════════════════════════════════════════════════════
# A-7 單位與範本用語（非阻擋）
# ═══════════════════════════════════════════════════════════════

class TestUnitsAndTemplate:
    def test_correct_unit_passes(self):
        rules = fr.load_format_rules()
        assert fr.check_units("累積雨量 5.0 毫米", rules) == []

    def test_wrong_unit_is_flagged_but_not_blocking(self):
        rules = fr.load_format_rules()
        hits = fr.check_units("累積雨量 5.0 釐米", rules)
        assert hits and hits[0]["rule_id"] == fr.RULE_UNIT
        assert hits[0]["blocking"] is False
        assert "毫米" in hits[0]["message"]

    def test_known_template_typo_is_flagged(self):
        rules = fr.load_format_rules()
        hits = fr.check_template_phrases("捌、支援縣市害應變處理情形", rules)
        assert hits and hits[0]["rule_id"] == fr.RULE_TEMPLATE
        assert hits[0]["blocking"] is False

    def test_correct_template_wording_passes(self):
        rules = fr.load_format_rules()
        assert fr.check_template_phrases("捌、支援縣市災害應變處理情形", rules) == []

    def test_substring_entry_does_not_false_positive(self):
        """錯字是正確寫法的子字串時不得誤報（否則正確文字會被判成錯字）。"""
        rules = {**fr.load_format_rules(),
                 "template_phrases": [{"wrong": "傷亡", "correct": "人員傷亡"}]}
        assert fr.check_template_phrases("人員傷亡情形", rules) == []

    def test_non_blocking_violations_do_not_block(self):
        v = fr.validate_chunk(_chunk(content_summary="雨量 5 釐米"), now_taipei())
        assert any(x["rule_id"] == fr.RULE_UNIT for x in v)
        assert not any(x["blocking"] for x in v if x["rule_id"] == fr.RULE_UNIT)


# ═══════════════════════════════════════════════════════════════
# A-8 禁用詞（沿用規則庫）
# ═══════════════════════════════════════════════════════════════

class TestForbidden:
    def test_forbidden_term_is_blocking(self):
        rules = fr.load_format_rules()
        hits = fr.check_forbidden("據說有災情發生", None, rules)
        assert hits and hits[0]["rule_id"] == fr.RULE_FORBIDDEN
        assert hits[0]["blocking"] is True

    def test_clean_text_passes(self):
        rules = fr.load_format_rules()
        assert fr.check_forbidden("臺東市發生積水", None, rules) == []


# ═══════════════════════════════════════════════════════════════
# A-9 規則外置：改設定 → 行為跟著變（差距表 C12 指名待補的測試）
# ═══════════════════════════════════════════════════════════════

class TestRulesAreExternalised:
    def test_required_fields_come_from_config(self):
        rules = {**fr.load_format_rules(), "required_fields": ["evidence_id", "自訂欄位"]}
        v = fr.check_required(_chunk(), rules)
        assert v and "自訂欄位" in v[0]["message"]

    def test_time_window_comes_from_config(self):
        rules = fr.load_format_rules()
        narrow = {**rules, "datetime": {**rules["datetime"], "window_hours": 1}}
        two_hours_ago = (now_taipei() - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
        chunk = _chunk(observation_time=two_hours_ago)
        assert fr.check_datetimes(chunk, now_taipei(), rules) == []          # 24hr 窗：通過
        assert fr.check_datetimes(chunk, now_taipei(), narrow) != []         # 1hr 窗：不過

    def test_blocking_flag_comes_from_config(self):
        rules = fr.load_format_rules()
        strict = {**rules, "blocking": {**rules["blocking"], fr.RULE_UNIT: True}}
        hits = fr.check_units("雨量 5 釐米", strict)
        assert hits and hits[0]["blocking"] is True

    def test_enum_whitelist_comes_from_config(self):
        rules = {**fr.load_format_rules(), "enums": {"source_type": ["ONLY_THIS"]}}
        assert fr.check_enums(_chunk(source_type="CWA_API"), rules) != []
        assert fr.check_enums(_chunk(source_type="ONLY_THIS"), rules) == []


# ═══════════════════════════════════════════════════════════════
# A-10 失敗路徑：設定壞掉時必須 fail-safe，不得 fail-open
# ═══════════════════════════════════════════════════════════════

class TestFailSafe:
    def test_missing_yaml_section_falls_back_to_defaults(self, monkeypatch):
        monkeypatch.setattr(fr, "load_rules", lambda: {})
        rules = fr.load_format_rules()
        assert rules["required_fields"] == fr._DEFAULT_RULES["required_fields"]
        assert rules["datetime"]["window_hours"] == 24

    def test_yaml_read_failure_falls_back_to_defaults(self, monkeypatch):
        def _boom():
            raise RuntimeError("YAML 壞了")
        monkeypatch.setattr(fr, "load_rules", _boom)
        rules = fr.load_format_rules()
        assert rules["required_fields"] == fr._DEFAULT_RULES["required_fields"]

    def test_fallback_still_detects_violations(self, monkeypatch):
        """回退不是「不檢查」——回退後仍要抓得到違規。"""
        monkeypatch.setattr(fr, "load_rules", lambda: {})
        v = fr.validate_chunk(_chunk(source_type="MADE_UP"), now_taipei())
        assert fr.RULE_ENUM in _rule_ids(v)

    def test_partial_config_merges_with_defaults(self):
        """YAML 只寫一部分時，其餘鍵仍用預設，不會把既有檢查整批關掉。"""
        import backend.services.format_rules as mod
        original = mod.load_rules
        try:
            mod.load_rules = lambda: {"format_rules": {"units": []}}
            rules = mod.load_format_rules()
            assert rules["units"] == []
            assert rules["required_fields"] == mod._DEFAULT_RULES["required_fields"]
            assert rules["blocking"]["FMT-REQUIRED"] is True
        finally:
            mod.load_rules = original

    def test_unknown_rule_defaults_to_blocking(self):
        assert fr.is_blocking("FMT-DOES-NOT-EXIST", fr.load_format_rules()) is True
