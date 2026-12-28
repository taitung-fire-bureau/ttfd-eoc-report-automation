"""邏輯自洽檢查（第二道固定規則）單元測試 — 階段 4 / DEVLOG-060。

涵蓋本階段需求 B 的五類：非法負值、明顯超出合理範圍、總數與分項不一致、
關鍵欄位缺漏、已知單位及模板錯誤。每條規則都測「違反 → 命中對應事件碼」與
「邊界值 → 不誤報」，另測「缺輸入 → skip 且必須留下理由」。

執行：
    python -m pytest tests/unit/test_logic_checks.py -q
"""

import pytest

from backend.services import logic_checks as lc


def _result_of(results, rule_id):
    for r in results:
        if r["rule_id"] == rule_id:
            return r
    raise AssertionError(f"規則 {rule_id} 未出現在結果中：{[r['rule_id'] for r in results]}")


def _evidence(**content) -> dict:
    return {
        "evidence_id": "EVD-20260829-CWA-001",
        "content_summary": "臺東市雨量觀測",
        "content": content,
    }


# ═══════════════════════════════════════════════════════════════
# B-0 數值解析：必須能區分「填了 0」與「根本沒填」
# ═══════════════════════════════════════════════════════════════

class TestToNumber:
    def test_parses_numbers_and_numeric_strings(self):
        assert lc.to_number(5) == 5.0
        assert lc.to_number("12") == 12.0
        assert lc.to_number("1,234") == 1234.0
        assert lc.to_number(0) == 0.0        # 0 是有效值

    def test_blank_and_garbage_are_none(self):
        assert lc.to_number("") is None
        assert lc.to_number("   ") is None
        assert lc.to_number("無") is None
        assert lc.to_number(None) is None

    def test_bool_is_not_a_number(self):
        assert lc.to_number(True) is None


# ═══════════════════════════════════════════════════════════════
# B-1 非法負值（LC006）
# ═══════════════════════════════════════════════════════════════

class TestNonNegative:
    def test_negative_casualty_is_flagged(self):
        state = {"casualty_rows": [{"鄉鎮市別": "臺東市", "死亡": -1, "失蹤": 0, "受傷": 2}]}
        status, findings, _ = lc._check_non_negative(state, [], {})
        assert status == lc.STATUS_FAIL
        assert any("死亡" in f and "負值" in f for f in findings)

    def test_zero_is_legal(self):
        """邊界值：0 是合法的（沒有傷亡），不得誤報為負值。"""
        state = {"casualty_rows": [{"鄉鎮市別": "臺東市", "死亡": 0, "失蹤": 0, "受傷": 0}]}
        status, findings, _ = lc._check_non_negative(state, [], {})
        assert status == lc.STATUS_PASS
        assert findings == []

    def test_negative_evidence_value_is_flagged(self):
        status, findings, _ = lc._check_non_negative(
            {}, [_evidence(rainfall_10min=-3.0)], {})
        assert status == lc.STATUS_FAIL
        assert any("rainfall_10min" in f for f in findings)

    def test_blank_cells_are_not_negative(self):
        state = {"evacuation_rows": [{"鄉鎮市": "臺東市", "累計撤離": "", "實際撤離": ""}]}
        status, _, _ = lc._check_non_negative(state, [], {})
        assert status == lc.STATUS_PASS

    def test_no_input_skips_with_reason(self):
        status, _, reason = lc._check_non_negative({}, [], {})
        assert status == lc.STATUS_SKIP
        assert reason


# ═══════════════════════════════════════════════════════════════
# B-2 總數與分項不一致（LC007 收容合計＝男＋女）
# ═══════════════════════════════════════════════════════════════

class TestTableSum:
    def test_mismatch_is_flagged(self):
        state = {"shelter_rows": [
            {"鄉鎮市": "臺東市", "收容場所": "活動中心",
             "收容男": 5, "收容女": 3, "收容合計": 10},
        ]}
        status, findings, _ = lc._check_table_sum(state, [], {})
        assert status == lc.STATUS_FAIL
        assert any("合計不符" in f for f in findings)

    def test_correct_sum_passes(self):
        state = {"shelter_rows": [
            {"鄉鎮市": "臺東市", "收容場所": "活動中心",
             "收容男": 5, "收容女": 3, "收容合計": 8},
        ]}
        status, findings, _ = lc._check_table_sum(state, [], {})
        assert status == lc.STATUS_PASS
        assert findings == []

    def test_all_zero_passes(self):
        state = {"shelter_rows": [
            {"鄉鎮市": "臺東市", "收容場所": "活動中心",
             "收容男": 0, "收容女": 0, "收容合計": 0},
        ]}
        assert lc._check_table_sum(state, [], {})[0] == lc.STATUS_PASS

    def test_missing_cell_is_not_a_mismatch(self):
        """欄位沒填是「缺漏」（LC008 的事），不是「合計不符」，不得誤報。"""
        state = {"shelter_rows": [
            {"鄉鎮市": "臺東市", "收容場所": "活動中心",
             "收容男": "", "收容女": 3, "收容合計": 8},
        ]}
        assert lc._check_table_sum(state, [], {})[0] == lc.STATUS_SKIP

    def test_no_table_skips_with_reason(self):
        status, _, reason = lc._check_table_sum({}, [], {})
        assert status == lc.STATUS_SKIP
        assert reason


# ═══════════════════════════════════════════════════════════════
# B-3 累計不得小於本期實際（LC010）
# ═══════════════════════════════════════════════════════════════

class TestRowFieldOrder:
    def test_cumulative_below_actual_is_flagged(self):
        state = {"evacuation_rows": [
            {"鄉鎮市": "臺東市", "村里": "中山里", "實際撤離": 20, "累計撤離": 10},
        ]}
        status, findings, _ = lc._check_row_field_order(state, [], {})
        assert status == lc.STATUS_FAIL
        assert any("累計撤離" in f for f in findings)

    def test_equal_is_legal(self):
        """邊界值：累計＝實際（第一次撤離）合法。"""
        state = {"evacuation_rows": [
            {"鄉鎮市": "臺東市", "村里": "中山里", "實際撤離": 20, "累計撤離": 20},
        ]}
        assert lc._check_row_field_order(state, [], {})[0] == lc.STATUS_PASS

    def test_no_pairs_skips(self):
        assert lc._check_row_field_order({}, [], {})[0] == lc.STATUS_SKIP


# ═══════════════════════════════════════════════════════════════
# B-4 明顯超出合理範圍（LC003 雨量時距單調性）
# ═══════════════════════════════════════════════════════════════

class TestRainfallWindowMonotonic:
    def test_shorter_window_larger_than_longer_is_flagged(self):
        ev = _evidence(rainfall_10min=50.0, rainfall_1hr=20.0)
        status, findings, _ = lc._check_rainfall_window_monotonic({}, [ev], {})
        assert status == lc.STATUS_FAIL
        assert any("時距矛盾" in f for f in findings)

    def test_monotonic_values_pass(self):
        ev = _evidence(rainfall_10min=5.0, rainfall_1hr=20.0,
                       rainfall_3hr=40.0, rainfall_24hr=100.0)
        assert lc._check_rainfall_window_monotonic({}, [ev], {})[0] == lc.STATUS_PASS

    def test_equal_values_pass(self):
        """邊界值：雨停後長短時距相等，合法。"""
        ev = _evidence(rainfall_10min=10.0, rainfall_1hr=10.0)
        assert lc._check_rainfall_window_monotonic({}, [ev], {})[0] == lc.STATUS_PASS

    def test_single_field_skips(self):
        ev = _evidence(rainfall_10min=10.0)
        assert lc._check_rainfall_window_monotonic({}, [ev], {})[0] == lc.STATUS_SKIP


# ═══════════════════════════════════════════════════════════════
# B-5 關鍵欄位缺漏（LC008）
# ═══════════════════════════════════════════════════════════════

class TestRequiredRowFields:
    def test_blank_key_field_is_flagged(self):
        state = {"casualty_rows": [{"鄉鎮市別": "", "死亡": 1}]}
        status, findings, _ = lc._check_required_row_fields(state, [], {})
        assert status == lc.STATUS_FAIL
        assert any("鄉鎮市別" in f for f in findings)

    def test_complete_rows_pass(self):
        state = {"casualty_rows": [{"鄉鎮市別": "臺東市", "死亡": 1}]}
        assert lc._check_required_row_fields(state, [], {})[0] == lc.STATUS_PASS

    def test_no_rows_skips(self):
        assert lc._check_required_row_fields({}, [], {})[0] == lc.STATUS_SKIP


# ═══════════════════════════════════════════════════════════════
# B-6 已知單位及模板錯誤（LC009 → E014）
# ═══════════════════════════════════════════════════════════════

class TestTemplateTerms:
    def test_known_typo_is_flagged(self):
        ev = {"evidence_id": "EVD-1", "content_summary": "捌、支援縣市害應變處理情形"}
        status, findings, _ = lc._check_template_terms({}, [ev], {})
        assert status == lc.STATUS_FAIL
        assert any("支援縣市害" in f for f in findings)

    def test_wrong_unit_is_flagged(self):
        ev = {"evidence_id": "EVD-1", "content_summary": "時雨量 30 釐米"}
        status, findings, _ = lc._check_template_terms({}, [ev], {})
        assert status == lc.STATUS_FAIL
        assert any("釐米" in f for f in findings)

    def test_correct_wording_passes(self):
        ev = {"evidence_id": "EVD-1", "content_summary": "捌、支援縣市災害應變處理情形；時雨量 30 毫米"}
        assert lc._check_template_terms({}, [ev], {})[0] == lc.STATUS_PASS

    def test_no_text_skips(self):
        assert lc._check_template_terms({}, [], {})[0] == lc.STATUS_SKIP


# ═══════════════════════════════════════════════════════════════
# B-7 開設級別順序（LC004）
# ═══════════════════════════════════════════════════════════════

class TestResponseLevelOrder:
    def test_level_jump_is_flagged(self):
        state = {"emergency_response_level": "三級開設",
                 "previous_d_state": {"emergency_response_level": "一級開設"}}
        status, findings, _ = lc._check_response_level_order(state, [], {})
        assert status == lc.STATUS_FAIL
        assert any("跳階" in f for f in findings)

    def test_adjacent_level_change_passes(self):
        state = {"emergency_response_level": "二級開設",
                 "previous_d_state": {"emergency_response_level": "一級開設"}}
        assert lc._check_response_level_order(state, [], {})[0] == lc.STATUS_PASS

    def test_missing_level_skips_with_reason(self):
        status, _, reason = lc._check_response_level_order({}, [], {})
        assert status == lc.STATUS_SKIP
        assert reason


# ═══════════════════════════════════════════════════════════════
# B-8 缺基準資料的規則：必須誠實 skip，不得假裝有檢查
# ═══════════════════════════════════════════════════════════════

class TestNotSupportedRules:
    @pytest.mark.parametrize("rule_id", ["LC001", "LC002", "LC005"])
    def test_unsupported_rules_skip_with_explicit_reason(self, rule_id):
        _, results = lc.run_logic_checks({}, [])
        res = _result_of(results, rule_id)
        assert res["status"] == lc.STATUS_SKIP
        assert res["skip_reason"], f"{rule_id} skip 必須附理由"

    def test_unsupported_rules_produce_no_errors(self):
        errors, _ = lc.run_logic_checks({}, [])
        assert not any("LC001" in e["description"] for e in errors)


# ═══════════════════════════════════════════════════════════════
# B-9 主入口：事件碼、嚴重度、skip 全數留存
# ═══════════════════════════════════════════════════════════════

class TestRunLogicChecks:
    def test_every_rule_appears_in_results(self):
        _, results = lc.run_logic_checks({}, [])
        ids = {r["rule_id"] for r in results}
        for expected in ("LC001", "LC003", "LC006", "LC007", "LC008", "LC009", "LC010"):
            assert expected in ids

    def test_violation_produces_e013(self):
        state = {"casualty_rows": [{"鄉鎮市別": "臺東市", "死亡": -1}]}
        errors, _ = lc.run_logic_checks(state, [])
        codes = {e["code"] for e in errors}
        assert "E013" in codes

    def test_template_violation_produces_e014_p3(self):
        ev = {"evidence_id": "EVD-1", "content_summary": "捌、支援縣市害應變處理情形"}
        errors, _ = lc.run_logic_checks({}, [ev])
        e014 = [e for e in errors if e["code"] == "E014"]
        assert e014
        assert all(e["severity"] == "P3" for e in e014)
        assert all(e["class_"] == "D" for e in e014)

    def test_e013_class_is_data(self):
        state = {"casualty_rows": [{"鄉鎮市別": "臺東市", "死亡": -1}]}
        errors, _ = lc.run_logic_checks(state, [])
        assert all(e["class_"] == "B" for e in errors if e["code"] == "E013")

    def test_clean_state_produces_no_errors(self):
        state = {
            "casualty_rows": [{"鄉鎮市別": "臺東市", "死亡": 0, "失蹤": 0, "受傷": 0}],
            "shelter_rows": [{"鄉鎮市": "臺東市", "收容場所": "活動中心",
                              "收容男": 2, "收容女": 3, "收容合計": 5}],
            "evacuation_rows": [{"鄉鎮市": "臺東市", "村里": "中山里",
                                 "實際撤離": 5, "累計撤離": 10}],
        }
        errors, _ = lc.run_logic_checks(state, [])
        assert errors == []

    def test_severity_is_configurable_per_rule(self):
        """LC008 預設 P3（標記不擋）——真實看板資料本就稀疏。"""
        state = {"casualty_rows": [{"鄉鎮市別": "", "死亡": 1}]}
        errors, _ = lc.run_logic_checks(state, [])
        lc008 = [e for e in errors if "LC008" in e["description"]]
        assert lc008 and all(e["severity"] == "P3" for e in lc008)

    def test_check_exception_becomes_skip_not_crash(self, monkeypatch):
        """單條規則爆掉不得中斷整個 A3。"""
        def _boom(state, raw_evidence, params):
            raise RuntimeError("故意炸掉")
        monkeypatch.setitem(lc.CHECK_REGISTRY, "non_negative", _boom)
        errors, results = lc.run_logic_checks({}, [])
        res = _result_of(results, "LC006")
        assert res["status"] == lc.STATUS_SKIP
        assert res["skip_reason"].startswith("[INTERNAL_ERROR]")
        assert "故意炸掉" not in res["skip_reason"]

    def test_unknown_check_type_skips(self, monkeypatch):
        monkeypatch.setattr(lc, "load_logic_specs", lambda: [
            {"id": "LCX", "name": "不存在的檢查", "severity": "P2",
             "check": "no_such_check", "params": {}, "code": "E013", "reason": None},
        ])
        errors, results = lc.run_logic_checks({}, [])
        assert errors == []
        assert results[0]["status"] == lc.STATUS_SKIP
        assert "未實作" in results[0]["skip_reason"]

    def test_yaml_failure_falls_back_to_builtin_rules(self, monkeypatch):
        def _boom():
            raise RuntimeError("YAML 壞了")
        monkeypatch.setattr(lc, "load_rules", _boom)
        specs = lc.load_logic_specs()
        ids = {s["id"] for s in specs}
        # 回退後仍要跑本階段新增的五條，不得退化成「都不檢查」
        for expected in lc._EXTRA_RULE_IDS:
            assert expected in ids
