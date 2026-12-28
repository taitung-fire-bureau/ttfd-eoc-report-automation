"""數值來源檢核單元測試（階段 5 / DEVLOG-061）。

    python -m pytest tests/unit/test_value_provenance.py -q

涵蓋要求書列的八項情境（①全部有來源 ②AI 新增無來源數值 ③行政數值 allowlist
④人工輸入有來源 ⑤人工輸入無來源 ⑥fallback 數值 ⑦相同數值來自不同欄位
⑧DOCX 及 audit 回查）中屬於純函式層的部分；④⑤⑦另在整合測試再跑一次真流程。
"""

import pytest

from backend.isa.primitives import should_trigger_hard_gate
from backend.services import value_provenance as vp


def _trace(value, **kw):
    base = {"trace_id": "TV-0001", "value": value, "rendered": str(value),
            "chapter": "陸、災情統計", "table_id": "casualty_rows", "column": "死亡（人）",
            "row_label": "臺東市", "field": None, "source": None,
            "derived": False, "derivation": None}
    base.update(kw)
    return base


# ═══════════════════════════════════════════════════════════════
# A. 數字擷取與正規化
# ═══════════════════════════════════════════════════════════════

class TestExtraction:
    @pytest.mark.parametrize("raw,expected", [
        ("2,763", 2763.0), ("969", 969.0), ("12.5", 12.5), ("-3", -3.0),
        ("０１２", 12.0), ("１２．５", 12.5), ("", None), ("abc", None), (None, None),
    ])
    def test_normalize_number(self, raw, expected):
        assert vp.normalize_number(raw) == expected

    def test_thousands_separator_must_be_three_digits(self):
        """實測 8 份真實報告踩到的雷：「8163，20:20台東往池上停駛」。

        全形逗號是中文句讀，不是千分位。若把它當千分位，8163 與 20 會被併成 816320，
        兩個原本對得到來源的數字就雙雙變成「無來源」——一個純粹自製的假警報。
        """
        raws = [t["raw"] for t in vp.extract_numeric_tokens("客運：8163，20:20台東往池上")]
        assert raws == ["8163", "20", "20"]
        assert [t["raw"] for t in vp.extract_numeric_tokens("已預防性撤離2,763位居民")] == ["2,763"]

    def test_token_carries_line_and_chapter(self):
        text = "## 陸、災情統計\n\n| 臺東市 | 3 | 0 | 1 |"
        token = vp.extract_numeric_tokens(text)[0]
        assert token["line_no"] == 3
        assert token["chapter"] == "陸、災情統計"

    def test_chinese_numerals_are_not_extracted(self):
        """中文數字在本系統幾乎都是行政／法規用語，抓進來只會製造假警報。"""
        assert vp.extract_numeric_tokens("風力達七級風或陣風達十級風列為警戒") == []


# ═══════════════════════════════════════════════════════════════
# B. 行政數值 allowlist（要求 ③）
# ═══════════════════════════════════════════════════════════════

class TestAdminAllowlist:
    @pytest.mark.parametrize("line,category", [
        ("統計截止時間：113/10/2 15：00", "roc_date"),
        ("彙整時間：2026-08-29", "iso_date"),
        ("本縣今日（10月2日）全縣停止上班", "calendar_month_day"),
        ("截至今日15時30分止", "clock_time"),
        ("# 臺東縣災害應變中心處置報告內容(第21報-15時)", "report_sequence"),
        ("（1）道路搶通情形", "heading_enumerator"),
        ("| 1 | 交通運輸(道路) | 內容 | 處理中 |", "table_row_index"),
        ("聯絡電話（089）000000", "phone"),
        ("聯絡電話0900000000", "phone"),
        ("地址：範例路1鄰2號", "address"),
        ("未結案件詳如附件2", "page_attachment"),
        ("（僅列前5大測站，其餘3站略）", "truncation_note"),
        ("（達豪雨標準：24小時累積雨量達200毫米以上，或3小時累積達100毫米以上。）",
         "regulatory_threshold"),
    ])
    def test_administrative_numbers_are_allowlisted(self, line, category):
        records = vp.check_text_values(line, {})
        assert records, f"沒抓到任何數字：{line}"
        assert all(r["status"] == vp.STATUS_ADMIN for r in records), \
            [(r["rendered"], r["status"]) for r in records]
        assert any(r["admin_category"] == category for r in records)

    def test_business_number_is_not_swallowed_by_allowlist(self):
        """白名單不可以把真的業務數值一起放行——那等於偷偷關掉檢查。"""
        records = vp.check_text_values("目前收容 87 人", {})
        assert [r["status"] for r in records] == [vp.STATUS_UNSOURCED]

    def test_broken_allowlist_pattern_is_skipped_not_fatal(self):
        rules = {"admin_allowlist": [{"category": "bad", "pattern": "([unclosed"},
                                     {"category": "clock_time", "pattern": r"\d{1,2}時"}],
                 "tolerance": 0.0}
        records = vp.check_text_values("截至15時止", {}, rules)
        assert records[0]["status"] == vp.STATUS_ADMIN

    @pytest.mark.parametrize("line,fabricated", [
        # 舊版「達豪雨標準[^|\n]*」吞掉整行行尾，捏造數字寫在門檻文字後面就被放行。
        ("達豪雨標準，本鄉撤離 999 人", "999"),
        # 舊版裸「\d+號」把「N號橋樑」「N號機組」這類非地址用語誤判成地址。
        ("1號橋樑中斷，死亡 7 人", "7"),
        ("5號機組故障", "5"),
        # 舊版裸「\d+時」把「累計停電 12 時」這種量詞語境的數字誤判成時刻。
        ("本區累計停電 12 時，撤離 456 人", "456"),
    ])
    def test_fabricated_business_number_is_not_allowlisted(self, line, fabricated):
        """白名單收緊後（DEVLOG-061 修正），這些捏造/業務數字必須是 unsourced。"""
        records = vp.check_text_values(line, {})
        target = next(r for r in records if r["rendered"] == fabricated)
        assert target["status"] == vp.STATUS_UNSOURCED, \
            f"{fabricated!r} 不應被白名單放行：{target}"

    @pytest.mark.parametrize("line,category", [
        # 收緊後，真正的地址／法規門檻／時刻仍要放行，不能連好人一起錯殺。
        ("地址：範例路1鄰2號", "address"),
        ("臺東市範例路 100 號", "address"),
        ("（達豪雨標準：24小時累積雨量達200毫米以上，或3小時累積達100毫米以上。）",
         "regulatory_threshold"),
        ("截至今日15時30分止", "clock_time"),
    ])
    def test_tightened_allowlist_still_admits_real_admin_numbers(self, line, category):
        records = vp.check_text_values(line, {})
        assert all(r["status"] == vp.STATUS_ADMIN for r in records), \
            [(r["rendered"], r["status"]) for r in records]
        assert any(r["admin_category"] == category for r in records)


# ═══════════════════════════════════════════════════════════════
# C. 對應 Evidence（要求 ①②⑥⑦）
# ═══════════════════════════════════════════════════════════════

class TestMatching:
    def test_exact_mode_does_not_let_another_same_value_back_the_token(self):
        source = {"source_system": "TTFD_BOARD_DB", "source_mode": "primary",
                  "source_locator": "mysql://board", "source_field": "casualties.death",
                  "source_record_id": "casualties#7"}
        trace = _trace(3, location_bound=True, line_no=1, start=3, end=4, source=source)
        records = vp.check_text_values("死亡 3 人、收容 3 人", vp.build_value_index([trace]))
        assert [record["status"] for record in records] == [vp.STATUS_SOURCED, vp.STATUS_UNSOURCED]

    def test_exact_mode_rejects_state_pointer_without_db_row_and_field(self):
        trace = _trace(3, location_bound=True, line_no=1, start=3, end=4,
                       source={"origin": "state", "state_key": "casualty_rows"})
        record = vp.check_text_values("死亡 3 人", vp.build_value_index([trace]))[0]
        assert record["status"] == vp.STATUS_UNSOURCED

    def test_placeholder_zero_is_blocking_not_derived(self):
        trace = _trace(0, location_bound=True, line_no=1, start=3, end=4,
                       placeholder=True, derived=True, derivation="查無資料，填 0 骨架")
        record = vp.check_text_values("死亡 0 人", vp.build_value_index([trace]))[0]
        assert record["status"] == vp.STATUS_PLACEHOLDER
        assert vp.summarize([record])["unsourced_count"] == 1

    def test_all_values_sourced(self):
        index = vp.build_value_index([_trace(3), _trace(87)])
        records = vp.check_text_values("| 臺東市 | 3 | 87 |", index)
        assert [r["status"] for r in records] == [vp.STATUS_SOURCED] * 2
        assert vp.summarize(records)["unsourced_count"] == 0

    def test_ai_invented_number_is_flagged(self):
        """要求 ②：AI 新增沒有 Evidence 支持的業務數字。"""
        index = vp.build_value_index([_trace(3)])
        records = vp.check_text_values("已預防性撤離 99887 人", index)
        assert records[0]["status"] == vp.STATUS_UNSOURCED
        summary = vp.summarize(records)
        error = vp.build_unsourced_error(summary)
        assert error["code"] == "E016"
        assert error["severity"] == "P2"
        assert error["class_"] == "B"
        assert "99887" in error["description"]
        assert should_trigger_hard_gate([error]) is True

    def test_derived_value_keeps_its_derivation(self):
        index = vp.build_value_index([
            _trace(8, derived=True, derivation="beaufort_level(wind_speed=18.0)"),
        ])
        record = vp.check_text_values("陣風8級", index)[0]
        assert record["status"] == vp.STATUS_DERIVED
        assert record["matches"][0]["derivation"].startswith("beaufort_level")

    def test_fallback_source_still_matches_and_keeps_reason(self):
        """要求 ⑥：備援來源的數值一樣要對得上，且降級原因不可遺失。"""
        source = {"source_system": "EMIC_A3", "source_mode": "fallback",
                  "fallback_reason": "看板出動人車無資料", "source_record_id": "ERA2_A3#臺東縣"}
        index = vp.build_value_index([_trace(42, source=source, table_id="equipment_dispatch")])
        record = vp.check_text_values("| 合計 | 42 |", index)[0]
        assert record["status"] == vp.STATUS_SOURCED
        assert record["matches"][0]["source"]["source_mode"] == "fallback"
        assert record["matches"][0]["source"]["fallback_reason"] == "看板出動人車無資料"

    def test_same_value_from_different_fields_keeps_every_candidate(self):
        """要求 ⑦：同一個「3」同時是死亡數與收容所處數 —— 兩筆都要留，且不得誤報。"""
        index = vp.build_value_index([
            _trace(3, trace_id="TV-0001", column="死亡（人）", table_id="casualty_rows"),
            _trace(3, trace_id="TV-0002", column="收容合計", table_id="shelter_rows"),
        ])
        record = vp.check_text_values("| 臺東市 | 3 |", index)[0]
        assert record["status"] == vp.STATUS_SOURCED
        assert len(record["matches"]) == 2
        assert {m["table_id"] for m in record["matches"]} == {"casualty_rows", "shelter_rows"}

    def test_zero_is_a_real_value_not_a_gap(self):
        """0 是有效數值（死亡 0 人）。沿用階段 4 修掉的同一類 bug，別再退化回去。"""
        index = vp.build_value_index([_trace(0)])
        assert vp.check_text_values("| 臺東市 | 0 |", index)[0]["status"] == vp.STATUS_SOURCED


# ═══════════════════════════════════════════════════════════════
# D. 人工補入數值（要求 ④⑤）
# ═══════════════════════════════════════════════════════════════

_FULL_ENTRY = {
    "field": "evacuated_cumulative", "value": 120,
    "source": "民政處電話通報（承辦紀錄簿 p.12）",
    "reason": "看板尚未更新，先依電話通報登錄",
    "actor": "值班承辦 王小明",
    "recorded_at": "2026-08-29T10:00:00+08:00",
}


class TestManualEntries:
    def test_complete_entry_is_accepted(self):
        valid, rejected = vp.validate_manual_entries([_FULL_ENTRY])
        assert len(valid) == 1 and rejected == []

    def test_manual_value_matches_and_carries_the_four_required_facts(self):
        """要求 ④：人工輸入有來源 —— 操作者／原因／來源／時間四件事都要查得到。"""
        index = vp.build_value_index([], [_FULL_ENTRY])
        record = vp.check_text_values("累計撤離 120 人", index)[0]
        assert record["status"] == vp.STATUS_MANUAL
        match = record["matches"][0]
        assert match["actor"] == "值班承辦 王小明"
        assert match["reason"].startswith("看板尚未更新")
        assert match["source"].startswith("民政處")
        assert match["recorded_at"] == "2026-08-29T10:00:00+08:00"

    @pytest.mark.parametrize("missing", list(vp.MANUAL_ENTRY_REQUIRED_FIELDS))
    def test_incomplete_entry_is_rejected_field_by_field(self, missing):
        """要求 ⑤：缺任一欄就**不算有來源**，其數值出現在草稿裡照樣報 E016。"""
        entry = {k: v for k, v in _FULL_ENTRY.items() if k != missing}
        valid, rejected = vp.validate_manual_entries([entry])
        assert valid == []
        assert rejected[0]["missing"] == [missing]

        index = vp.build_value_index([], valid)
        assert vp.check_text_values("累計撤離 120 人", index)[0]["status"] == vp.STATUS_UNSOURCED

    @pytest.mark.parametrize("bad", ["", "   ", None])
    def test_blank_field_counts_as_missing(self, bad):
        entry = dict(_FULL_ENTRY, reason=bad)
        valid, rejected = vp.validate_manual_entries([entry])
        assert valid == [] and "reason" in rejected[0]["missing"]

    def test_non_numeric_value_is_rejected(self):
        valid, rejected = vp.validate_manual_entries([dict(_FULL_ENTRY, value="不詳")])
        assert valid == [] and rejected[0]["reason"].startswith("value")

    def test_garbage_entries_do_not_crash(self):
        valid, rejected = vp.validate_manual_entries(["not-a-dict", None, 42])
        assert valid == [] and len(rejected) == 3


# ═══════════════════════════════════════════════════════════════
# E. 開場白後檢核（差距表 C25）
# ═══════════════════════════════════════════════════════════════

class TestNarrativeCheck:
    def test_narrative_with_invented_number_is_rejected(self):
        index = vp.build_value_index([_trace(969)])
        ok, offending = vp.check_narrative_numbers("本縣停電 12345 戶。", index)
        assert ok is False
        assert [o["rendered"] for o in offending] == ["12345"]
        error = vp.build_narrative_error(offending)
        assert error["code"] == "E017"
        assert error["severity"] == "P3"
        assert error["class_"] == "D"
        assert should_trigger_hard_gate([error]) is False, "E017 是 P3，不得阻擋流程"

    def test_narrative_quoting_real_numbers_is_kept(self):
        index = vp.build_value_index([_trace(969)])
        assert vp.check_narrative_numbers("本縣仍停電 969 戶。", index)[0] is True

    @pytest.mark.parametrize("narrative", [None, "", "   ", "本縣今日正常上班、正常上課。"])
    def test_narrative_without_numbers_is_kept(self, narrative):
        assert vp.check_narrative_numbers(narrative, {})[0] is True


# ═══════════════════════════════════════════════════════════════
# F. 主進入點與 fail-safe（失敗路徑）
# ═══════════════════════════════════════════════════════════════

class TestRunValueSourceCheck:
    def test_clean_draft_produces_no_error(self):
        state = {"draft_report": {"body": "| 臺東市 | 3 |"}, "value_trace": [_trace(3)]}
        out = vp.run_value_source_check(state)
        assert out["errors"] == []
        assert out["summary"]["status"] == "ok"

    def test_unsourced_draft_produces_e016(self):
        state = {"draft_report": {"body": "撤離 99887 人"}, "value_trace": []}
        out = vp.run_value_source_check(state)
        assert [e["code"] for e in out["errors"]] == ["E016"]

    def test_empty_body_is_not_checked_but_still_raises(self):
        """草稿是空的不代表「乾淨」。沒東西可檢核 → not_checked，照樣要人工確認。"""
        out = vp.run_value_source_check({"draft_report": {"body": ""}})
        assert out["summary"]["status"] == vp.STATUS_NOT_CHECKED
        assert out["errors"][0]["code"] == "E016"

    def test_internal_failure_is_fail_safe_never_fail_open(self, monkeypatch):
        """**最重要的一條**：檢核自己爆掉時，絕不可以安靜放行。"""
        def boom(*_a, **_k):
            raise RuntimeError("索引建立失敗")
        monkeypatch.setattr(vp, "build_value_index", boom)
        out = vp.run_value_source_check(
            {"draft_report": {"body": "撤離 3 人"}, "value_trace": [_trace(3)]})
        assert out["summary"]["status"] == vp.STATUS_NOT_CHECKED
        assert out["errors"][0]["code"] == "E016"
        assert "檢核未能執行" in out["errors"][0]["description"]
        assert should_trigger_hard_gate(out["errors"]) is True

    def test_broken_yaml_falls_back_to_builtin_rules(self, monkeypatch):
        """設定讀不到 → 回退內建預設（fail-safe），**不是**退化成都不檢查。"""
        monkeypatch.setattr(vp, "load_rules", lambda: (_ for _ in ()).throw(OSError("no yaml")))
        rules = vp.load_value_rules()
        assert rules["tolerance"] == 0.0
        assert len(rules["admin_allowlist"]) == len(vp._DEFAULT_RULES["admin_allowlist"])
        assert vp.check_text_values("撤離 99887 人", {}, rules)[0]["status"] == vp.STATUS_UNSOURCED


class TestSummary:
    def test_counts_and_digest_are_stable(self):
        records = vp.check_text_values(
            "第1報 撤離 3 人、收容 99 人",
            vp.build_value_index([_trace(3)]))
        summary = vp.summarize(records)
        assert summary["counts"]["admin"] == 1        # 第1報
        assert summary["counts"]["sourced"] == 1      # 3
        assert summary["counts"]["unsourced"] == 1    # 99
        assert summary["digest"] == vp.compute_digest(records)

    def test_unsourced_detail_is_capped(self):
        body = "\n".join(f"項目 {900000 + i} 人" for i in range(60))
        summary = vp.summarize(vp.check_text_values(body, {}),
                               {"max_reported_unsourced": 10, "admin_allowlist": []})
        assert summary["unsourced_count"] == 60
        assert len(summary["unsourced"]) == 10
        assert summary["unsourced_truncated"] is True
