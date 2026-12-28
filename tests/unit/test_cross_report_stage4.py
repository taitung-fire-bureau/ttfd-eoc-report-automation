"""跨報累計檢查（第三道固定規則）階段 4 強化 — DEVLOG-060。

DEVLOG-056 的 X1／X2 基本規則測試留在 `test_cross_report_checks.py`；
本檔專測階段 4 補上的部分（本階段需求 C）：

- 只檢查語意上屬於累計值的欄位（快照型欄位合法下降不得誤擋）
- 事件切換、合法歸零、資料訂正三種合法情境的明確處理
- 訊息含欄位／前值／本值／報次／來源五要素
- 所有 skip 都留下可稽核記錄（原本只有 logger.warning）

執行：
    python -m pytest tests/unit/test_cross_report_stage4.py -q
"""

import pytest

from backend.isa.primitives import should_trigger_hard_gate
from backend.services.cross_report_checks import (
    CUMULATIVE_REVIEW,
    CUMULATIVE_STRICT,
    FIELD_CLASS_CUMULATIVE_REVIEW,
    FIELD_CLASS_CUMULATIVE_STRICT,
    FIELD_CLASS_SNAPSHOT,
    FIELD_CLASS_UNKNOWN,
    SKIP_BAD_PREVIOUS,
    SKIP_EVENT_SWITCHED,
    SKIP_FIRST_REPORT,
    SKIP_NO_PREVIOUS,
    SKIP_ZERO_RESET_STANDDOWN,
    SNAPSHOT_FIELDS,
    check_cumulative_regression,
    check_report_time_regression,
    classify_field,
    is_standdown,
    run_cross_report_checks,
)
from backend.services.cross_report_checks import (
    SKIP_EVENT_SWITCHED,
    SKIP_NO_EVENT_KEY,
)


# ── 測試輔助 ─────────────────────────────────────────────────

def make_evidence(observation_time="2026-03-17T10:00:00+08:00", content=None):
    return {
        "evidence_id": "EVD-20260317-CWA-001",
        "source_type": "CWA_API",
        "observation_time": observation_time,
        "collection_time": "2026-03-17T10:05:00+08:00",
        "content": content or {},
    }


# W3 起 X1／X2 的基準改向帳本要「已核准的第 N-1 報」，不再採信呼叫端傳進來的
# previous_d_state。本檔測的是**規則本身**（欄位分類、事件切換、合法歸零、
# 資料訂正、訊息五要素），基準從哪裡來是另一件事，由
# `tests/integration/test_cross_report_w3_wiring.py` 負責（含突變檢查）。
# 所以這裡把帳本查詢接到「這個測試剛剛建的那份基準」，規則測試才不必各自
# 去 seed 一套完整的核可鏈。
_LAST_BASELINE: dict = {}


def make_previous_d_state(cumulative=None, report_observation_time=None):
    prev = {
        "rainfall": {},
        "wind_speed": {},
        "power_outage": 0,
        "evacuation": 0,
        "traffic_blocks": [],
        "timestamp": "2026-03-17T09:00:00+08:00",
    }
    if cumulative is not None:
        prev["cumulative"] = cumulative
    if report_observation_time is not None:
        prev["report_observation_time"] = report_observation_time
    _LAST_BASELINE["value"] = prev
    return prev


@pytest.fixture(autouse=True)
def _baseline_from_ledger(monkeypatch):
    """把帳本查詢導向本測試剛建立的基準（見上方說明）。

    沒建過基準的測試（例如第一報）拿到 None，行為與「查無已核准基準」一致。
    """
    import backend.services.cross_report_checks as crc

    _LAST_BASELINE.pop("value", None)
    monkeypatch.setattr(crc, "_load_approved_baseline",
                        lambda state, db_path=None: _LAST_BASELINE.get("value"))


def skip_reasons(result):
    return {sk["reason"] for sk in result["skips"]}


# ═══════════════════════════════════════════════════════════════
# C-1 只檢查語意上屬於累計值的欄位
# ═══════════════════════════════════════════════════════════════

class TestFieldClassification:
    def test_strict_cumulative_field(self):
        assert classify_field("evacuated_cumulative") == FIELD_CLASS_CUMULATIVE_STRICT

    @pytest.mark.parametrize("key", sorted(CUMULATIVE_REVIEW))
    def test_review_cumulative_fields(self, key):
        assert classify_field(key) == FIELD_CLASS_CUMULATIVE_REVIEW

    def test_case_count_is_registered_as_snapshot(self):
        """案件數是快照型欄位。

        階段 4 起主動登錄在 SNAPSHOT_FIELDS，不再只是「沒被寫進累計清單」而被動排除——
        離線回測 45 筆 X1 命中裡有 27 筆來自它，全是假陽性。
        """
        assert "case_count" in SNAPSHOT_FIELDS
        assert classify_field("case_count") == FIELD_CLASS_SNAPSHOT

    def test_unknown_field_is_unknown(self):
        assert classify_field("某個沒登錄的欄位") == FIELD_CLASS_UNKNOWN

    def test_snapshot_and_cumulative_do_not_overlap(self):
        overlap = set(SNAPSHOT_FIELDS) & (set(CUMULATIVE_STRICT) | set(CUMULATIVE_REVIEW))
        assert not overlap, f"欄位不可同時是累計型與快照型：{overlap}"


# ═══════════════════════════════════════════════════════════════
# C-2 快照值合法下降 → 不得被錯誤阻擋
# ═══════════════════════════════════════════════════════════════

class TestSnapshotMayLegallyDecline:
    def test_case_count_drop_produces_no_error(self):
        prev = make_previous_d_state(
            cumulative={"case_count": 120, "evacuated_cumulative": 50})
        errors = check_cumulative_regression(
            {"case_count": 30, "evacuated_cumulative": 50}, prev)
        assert errors == []

    def test_case_count_drop_via_orchestrator(self):
        prev = make_previous_d_state(cumulative={"case_count": 120})
        result = run_cross_report_checks(
            {"report_seq": 5}, [make_evidence()], prev)
        assert result["errors"] == []


# ═══════════════════════════════════════════════════════════════
# C-3 累計值正常增加 → 不報
# ═══════════════════════════════════════════════════════════════

class TestNormalIncrease:
    def test_increase_produces_no_error(self):
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": 50})
        assert check_cumulative_regression({"evacuated_cumulative": 80}, prev) == []

    def test_equal_is_not_regression(self):
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": 50})
        assert check_cumulative_regression({"evacuated_cumulative": 50}, prev) == []


# ═══════════════════════════════════════════════════════════════
# C-4 訊息五要素：欄位、前值、本值、報次、來源
# ═══════════════════════════════════════════════════════════════

class TestMessageHasFiveElements:
    def test_all_five_elements_present(self):
        prev = make_previous_d_state(
            cumulative={"evacuated_cumulative": 80, "report_seq": 4, "source": "board"})
        errors = check_cumulative_regression(
            {"evacuated_cumulative": 30, "report_seq": 5, "source": "board"}, prev)
        assert len(errors) == 1
        desc = errors[0]["description"]
        assert "累計撤離人數" in desc                      # ① 欄位（中文標籤）
        assert "evacuated_cumulative" in desc              # ① 欄位（鍵名）
        assert "80" in desc                                # ② 前值
        assert "30" in desc                                # ③ 本值
        assert "第 4 報" in desc and "第 5 報" in desc      # ④ 報次
        assert "board" in desc                             # ⑤ 來源

    def test_falls_back_to_generic_labels_without_seq(self):
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": 80})
        errors = check_cumulative_regression({"evacuated_cumulative": 30}, prev)
        desc = errors[0]["description"]
        assert "上一報" in desc and "本報" in desc

    def test_source_falls_back_when_unknown(self):
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": 80})
        errors = check_cumulative_regression({"evacuated_cumulative": 30}, prev)
        assert "未標示" in errors[0]["description"]


# ═══════════════════════════════════════════════════════════════
# C-5 事件切換
# ═══════════════════════════════════════════════════════════════

class TestEventSwitch:
    def test_different_event_skips_entirely(self):
        prev = make_previous_d_state(
            cumulative={"evacuated_cumulative": 500, "event_key": "山陀兒"},
            report_observation_time="2026-03-17T23:00:00+08:00")
        result = run_cross_report_checks(
            {"report_seq": 2, "event_name": "巴威"}, [make_evidence()], prev)
        assert result["errors"] == []
        assert SKIP_EVENT_SWITCHED in skip_reasons(result)

    def test_skip_record_names_both_events(self):
        prev = make_previous_d_state(
            cumulative={"evacuated_cumulative": 500, "event_key": "山陀兒"})
        result = run_cross_report_checks(
            {"report_seq": 2, "event_name": "巴威"}, [make_evidence()], prev)
        detail = result["skips"][0]["detail"]
        assert "山陀兒" in detail and "巴威" in detail

    def test_same_event_still_compares(self):
        prev = make_previous_d_state(
            cumulative={"evacuated_cumulative": 500, "event_key": "巴威"})
        result = run_cross_report_checks(
            {"report_seq": 2, "event_name": "巴威"},
            [make_evidence(content={"evacuation_count": 10})], prev)
        assert any(e["code"] == "E009" for e in result["errors"])

    def test_unknown_event_now_skips_instead_of_borrowing_a_shared_baseline(self):
        """**政策反轉**（W3 + 外部程式審查 H-02）：認不出事件時改成整段 skip。

        舊政策是「保守比對——不因為缺 event_key 就整段不查」，當時成立是因為
        基準由呼叫端連同本次流程一起送進來，缺事件名頂多是少一道事件切換判定。

        W3 之後基準改成**用事件鍵去共用帳本查**，而 `normalize_event_key(None)`
        會回共用的 `"unknown-event"`——兩個不同事件只要都漏填事件名，第二報就會
        拿第一報當基準並報出 E009，把「無法確認是不是同一個事件」當成「累計倒退」。
        舊政策的安全前提消失了，所以改成認不出就說認不出（skip 有理由、進 run_alarms）。
        """
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": 500})
        result = run_cross_report_checks(
            {"report_seq": 2}, [make_evidence(content={"evacuation_count": 10})], prev)
        assert result["errors"] == [], "認不出事件時不得比對，更不得報 E009"
        assert skip_reasons(result) == {SKIP_NO_EVENT_KEY}

    def test_event_name_differing_only_by_case_is_the_same_event(self):
        """外部程式審查 H-01：查詢與事件切換判定必須用同一把尺。"""
        prev = make_previous_d_state(
            cumulative={"evacuated_cumulative": 500, "event_key": "Typhoon  A"})
        result = run_cross_report_checks(
            {"report_seq": 2, "event_name": "typhoon a"},
            [make_evidence(content={"evacuation_count": 10})], prev)
        assert SKIP_EVENT_SWITCHED not in skip_reasons(result)
        assert any(e["code"] == "E009" for e in result["errors"])


# ═══════════════════════════════════════════════════════════════
# C-6 第一報
# ═══════════════════════════════════════════════════════════════

class TestFirstReport:
    def test_first_report_skips_with_record(self):
        result = run_cross_report_checks({"report_seq": 1}, [make_evidence()], None)
        assert result["errors"] == []
        assert SKIP_FIRST_REPORT in skip_reasons(result)

    def test_first_report_skip_covers_both_checks(self):
        result = run_cross_report_checks({"report_seq": 1}, [make_evidence()], None)
        assert {sk["check"] for sk in result["skips"]} == {"X1", "X2"}


# ═══════════════════════════════════════════════════════════════
# C-7 合法歸零
# ═══════════════════════════════════════════════════════════════

class TestLegalZeroReset:
    @pytest.mark.parametrize("level,expected", [
        ("應變中心撤除", True),
        ("三級開設解除", True),
        ("開設結束", True),
        ("一級開設", False),
        ("", False),
    ])
    def test_standdown_detection(self, level, expected):
        assert is_standdown({"emergency_response_level": level}) is expected

    def test_standdown_detection_on_malformed_state(self):
        assert is_standdown({}) is False
        assert is_standdown(None) is False

    def test_zero_reset_during_standdown_is_skipped(self):
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": 500})
        result = run_cross_report_checks(
            {"report_seq": 9, "event_name": "測試颱風", "emergency_response_level": "應變中心撤除"},
            [make_evidence(content={"evacuation_count": 0})], prev)
        assert result["errors"] == []
        assert SKIP_ZERO_RESET_STANDDOWN in skip_reasons(result)

    def test_zero_without_standdown_is_still_an_error(self):
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": 500})
        result = run_cross_report_checks(
            {"report_seq": 9, "event_name": "測試颱風"},
            [make_evidence(content={"evacuation_count": 0})], prev)
        errors = [e for e in result["errors"] if e["code"] == "E009"]
        assert errors
        assert "本報歸零" in errors[0]["description"]

    def test_non_zero_decline_during_standdown_is_still_an_error(self):
        """撤除只豁免「歸零」；一般下降仍要查，否則撤除變成萬用免死金牌。"""
        prev = make_previous_d_state(cumulative={"evacuated_cumulative": 500})
        result = run_cross_report_checks(
            {"report_seq": 9, "event_name": "測試颱風", "emergency_response_level": "應變中心撤除"},
            [make_evidence(content={"evacuation_count": 300})], prev)
        assert any(e["code"] == "E009" for e in result["errors"])


# ═══════════════════════════════════════════════════════════════
# C-8 資料訂正
# ═══════════════════════════════════════════════════════════════

class TestDataCorrectionOverride:
    def _prev(self):
        return make_previous_d_state(cumulative={"evacuated_cumulative": 500})

    def test_override_downgrades_to_p3(self):
        overrides = [{"field": "evacuated_cumulative", "reason": "上一報誤植多一個 0",
                      "actor": "值班承辦", "recorded_at": "2026-08-29T10:00:00+08:00"}]
        errors = check_cumulative_regression(
            {"evacuated_cumulative": 50}, self._prev(), overrides=overrides)
        assert len(errors) == 1
        assert errors[0]["severity"] == "P3"

    def test_override_reason_and_actor_are_quoted(self):
        overrides = [{"field": "evacuated_cumulative", "reason": "上一報誤植多一個 0",
                      "actor": "值班承辦"}]
        errors = check_cumulative_regression(
            {"evacuated_cumulative": 50}, self._prev(), overrides=overrides)
        desc = errors[0]["description"]
        assert "上一報誤植多一個 0" in desc
        assert "值班承辦" in desc

    def test_p3_override_does_not_trigger_hard_gate(self):
        overrides = [{"field": "evacuated_cumulative", "reason": "訂正", "actor": "承辦"}]
        errors = check_cumulative_regression(
            {"evacuated_cumulative": 50}, self._prev(), overrides=overrides)
        assert should_trigger_hard_gate(errors) is False

    def test_without_override_stays_p2_and_gates(self):
        errors = check_cumulative_regression({"evacuated_cumulative": 50}, self._prev())
        assert errors[0]["severity"] == "P2"
        assert should_trigger_hard_gate(errors) is True

    def test_override_for_other_field_does_not_apply(self):
        overrides = [{"field": "deaths", "reason": "別的欄位", "actor": "承辦"}]
        errors = check_cumulative_regression(
            {"evacuated_cumulative": 50}, self._prev(), overrides=overrides)
        assert errors[0]["severity"] == "P2"

    def test_overrides_flow_from_state(self):
        state = {
            "report_seq": 5,
            "event_name": "測試颱風",
            "cross_report_overrides": [
                {"field": "evacuated_cumulative", "reason": "資料訂正", "actor": "承辦"},
            ],
        }
        result = run_cross_report_checks(
            state, [make_evidence(content={"evacuation_count": 50})], self._prev())
        e009 = [e for e in result["errors"] if e["code"] == "E009"]
        assert e009 and e009[0]["severity"] == "P3"


# ═══════════════════════════════════════════════════════════════
# C-9 skip 落帳
# ═══════════════════════════════════════════════════════════════

class TestSkipsAreAuditable:
    def test_no_previous_produces_skip_record(self):
        skips = []
        check_cumulative_regression({"evacuated_cumulative": 10}, None, skips=skips)
        assert skips and skips[0]["reason"] == SKIP_NO_PREVIOUS

    def test_bad_previous_type_produces_skip_record(self):
        skips = []
        check_cumulative_regression(
            {"evacuated_cumulative": 10}, {"cumulative": "壞掉"}, skips=skips)
        assert any(sk["reason"] == SKIP_BAD_PREVIOUS for sk in skips)

    def test_non_numeric_previous_value_produces_field_level_skip(self):
        skips = []
        check_cumulative_regression(
            {"evacuated_cumulative": 10},
            make_previous_d_state(cumulative={"evacuated_cumulative": "很多"}),
            skips=skips)
        assert any(sk["field"] == "evacuated_cumulative" for sk in skips)

    def test_x2_missing_previous_time_produces_skip_record(self):
        skips = []
        check_report_time_regression([make_evidence()], make_previous_d_state(), skips=skips)
        assert any(sk["check"] == "X2" for sk in skips)

    def test_every_skip_record_has_detail_and_check(self):
        result = run_cross_report_checks({"report_seq": 1}, [], None)
        for sk in result["skips"]:
            assert sk.get("detail")
            assert sk.get("check") in {"X1", "X2"}
            assert sk.get("reason")

    def test_omitting_skips_list_keeps_old_behaviour(self):
        """不傳 skips 時行為與階段 4 之前一致，不得 raise。"""
        assert check_cumulative_regression({"evacuated_cumulative": 10}, None) == []
        assert check_report_time_regression([], None) == []


# ═══════════════════════════════════════════════════════════════
# C-10 orchestrator 契約與防禦
# ═══════════════════════════════════════════════════════════════

class TestOrchestratorContract:
    def test_returns_errors_skips_snapshot(self):
        result = run_cross_report_checks({"report_seq": 2}, [make_evidence()], None)
        assert set(result) == {"errors", "skips", "snapshot"}

    def test_snapshot_carries_seq_and_event(self):
        result = run_cross_report_checks(
            {"report_seq": 7, "event_name": "巴威"}, [make_evidence()], None)
        assert result["snapshot"]["report_seq"] == 7
        assert result["snapshot"]["event_key"] == "巴威"

    def test_malformed_state_does_not_raise(self):
        assert run_cross_report_checks({}, None, None)["errors"] == []
