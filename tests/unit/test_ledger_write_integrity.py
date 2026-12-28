"""打開 `EOC_RUN_LEDGER` 之前必須先修的兩個寫入缺陷（W4）。

## 為什麼這兩件事要綁在「開旗標」這一包

兩個缺陷都只在旗標開啟時才會真正發生——旗標關著時那幾段程式根本不執行。
所以它們跟 W0 一樣，是「你一打開水龍頭才會開始漏」的裂縫，必須在打開之前補好。

### 缺陷一：`record_values()` 空集合直接返回，舊列不清

`record_values` 的契約（docstring 明寫）是「同一 run_id 重跑會先清掉舊列再寫」。
但 `if not rows: return 0` 擋在 DELETE 之前——**重跑時一個數值都抽不到，
帳本就會留著上一輪的數字**，而且外觀完全正常：查得到列、有來源、有時間。
這正是階段 5 一路守到現在的「查無資料不得冒充資料庫值」的反面。

### 缺陷二：`_safe_start_report()` 把 `awaiting_review` 覆寫回 `running`

路徑乙的順序是：產報（A5 → 數值檢核把 reports 寫成 `awaiting_review`）
→ 承辦人按審核 → HITL session 以**同一個 runId** 啟動 runtime
→ `_safe_start_report` 送 `status="running"` → `COALESCE(excluded.status, ...)`
照單全收 → 這一報的狀態倒退回「執行中」。

後果是帳本說不清這一報到底走到哪：明明草稿產好了在等人審，
`reports.status` 卻顯示還在跑。狀態只能前進，不能倒退。
"""
from __future__ import annotations

import pytest

from backend.services import report_store, workflow_runtime


NOW = "2026-09-16T10:00:00+08:00"


def _record(provenance_id: str, rendered: str) -> dict:
    """一筆最小的數值來源紀錄（欄位齊不齊不是本組測試的重點）。"""
    return {
        "provenance_id": provenance_id,
        "rendered": rendered,
        "value": rendered,
        "status": "sourced",
        "chapter": "陸",
        "line_no": 1,
        "matches": [],
    }


class TestRecordValuesClearsStaleRows:
    """重跑同一報時，帳本不得留著上一輪的數字。"""

    def test_empty_records_clear_previous_rows(self, tmp_path):
        db_path = tmp_path / "eoc.sqlite"
        assert report_store.record_values(
            "RUN-W4-VALUES", [_record("VP-1", "12")], db_path=db_path
        ) == 1
        assert [
            row["rendered"]
            for row in report_store.get_values("RUN-W4-VALUES", db_path=db_path)
        ] == ["12"]

        # 重跑：這次草稿裡一個可追溯的數值都沒有（看板缺料、或抽取失敗）。
        # 契約說要先清再寫，所以結果必須是「沒有任何列」，不是「留著上一輪的 12」。
        assert report_store.record_values("RUN-W4-VALUES", [], db_path=db_path) == 0
        assert report_store.get_values("RUN-W4-VALUES", db_path=db_path) == []

    def test_clearing_one_run_does_not_touch_another(self, tmp_path):
        db_path = tmp_path / "eoc.sqlite"
        report_store.record_values("RUN-W4-A", [_record("VP-A", "3")], db_path=db_path)
        report_store.record_values("RUN-W4-B", [_record("VP-B", "9")], db_path=db_path)

        report_store.record_values("RUN-W4-A", [], db_path=db_path)

        assert report_store.get_values("RUN-W4-A", db_path=db_path) == []
        assert [
            row["rendered"] for row in report_store.get_values("RUN-W4-B", db_path=db_path)
        ] == ["9"]


class TestNumericValidationIsTheOnlyValueWriter:
    """移除 `run_pipeline._record_values_if_enabled` 後，數值帳本仍必須寫得進去。

    刪掉鏡像的整個前提，是 `validate_numeric_report()` **不看旗標**照樣寫。
    這件事原本沒有任何測試守著——只有一條比對原始碼字串的接線測試，
    而字串測試證明不了「刪掉之後還寫得進去」。
    """

    def test_values_are_written_even_with_the_ledger_flag_off(self, tmp_path, monkeypatch):
        from backend.services.numeric_validation import validate_numeric_report

        monkeypatch.setenv("EOC_RUN_LEDGER", "off")
        db_path = tmp_path / "eoc.sqlite"
        record = {
            "provenance_id": "VP-0001",
            "rendered": "120",
            "value": 120,
            "status": "sourced",
            "chapter": "撤離及收容情形",
            "line_no": 12,
            "matches": [{
                "canonical_key": "evacuation_rows:太麻里鄉:累計撤離",
                "field_class": "cumulative_strict",
                "table_id": "evacuation_rows",
                "row_label": "太麻里鄉",
                "column": "累計撤離",
                "source": {
                    "source_system": "TTFD_BOARD_DB",
                    "source_mode": "primary",
                    "source_locator": "mysql://board/evacuation",
                    "source_field": "evacuation.total",
                    "source_record_id": "evacuation#42",
                },
            }],
        }

        validate_numeric_report(
            run_id="RUN-W4-NV",
            event="康芮",
            report_seq=1,
            provenance_records=[record],
            value_summary={"total": 1, "unsourced_count": 0},
            draft_body="累計撤離 120 人",
            db_path=db_path,
        )

        rows = report_store.get_values("RUN-W4-NV", db_path=db_path)
        assert [row["rendered"] for row in rows] == ["120"]
        assert rows[0]["source_system"] == "TTFD_BOARD_DB"


class TestStatusDoesNotRegress:
    """`status_no_regress=True` 時，較早的狀態不得覆蓋較晚的狀態。"""

    def test_running_does_not_overwrite_awaiting_review(self, tmp_path):
        db_path = tmp_path / "eoc.sqlite"
        report_store.upsert_report("RUN-W4-S1", status="awaiting_review", db_path=db_path)
        report_store.upsert_report(
            "RUN-W4-S1", status="running", status_no_regress=True, db_path=db_path
        )
        assert report_store.get_report("RUN-W4-S1", db_path=db_path)["status"] \
            == "awaiting_review"

    def test_moving_forward_still_writes(self, tmp_path):
        db_path = tmp_path / "eoc.sqlite"
        report_store.upsert_report("RUN-W4-S2", status="running", db_path=db_path)
        report_store.upsert_report(
            "RUN-W4-S2", status="awaiting_review", status_no_regress=True, db_path=db_path
        )
        assert report_store.get_report("RUN-W4-S2", db_path=db_path)["status"] \
            == "awaiting_review"

    def test_first_insert_still_writes(self, tmp_path):
        db_path = tmp_path / "eoc.sqlite"
        report_store.upsert_report(
            "RUN-W4-S3", status="running", status_no_regress=True, db_path=db_path
        )
        assert report_store.get_report("RUN-W4-S3", db_path=db_path)["status"] == "running"

    def test_unknown_status_is_not_silently_dropped(self, tmp_path):
        """階梯上沒有的狀態一律放行——日後新增狀態不該被這張表安靜擋掉。"""
        db_path = tmp_path / "eoc.sqlite"
        report_store.upsert_report("RUN-W4-S4", status="awaiting_review", db_path=db_path)
        report_store.upsert_report(
            "RUN-W4-S4", status="quarantined", status_no_regress=True, db_path=db_path
        )
        assert report_store.get_report("RUN-W4-S4", db_path=db_path)["status"] == "quarantined"

    def test_payload_merge_keeps_existing_keys(self, tmp_path):
        db_path = tmp_path / "eoc.sqlite"
        report_store.upsert_report(
            "RUN-W4-P1", payload={"numeric_validation": {"failed": 0}}, db_path=db_path
        )
        report_store.upsert_report(
            "RUN-W4-P1", payload={"triggerType": "human_review"},
            payload_merge=True, db_path=db_path,
        )
        payload = report_store.get_report("RUN-W4-P1", db_path=db_path)["payload"]
        assert payload == {"numeric_validation": {"failed": 0}, "triggerType": "human_review"}

    def test_payload_merge_lets_new_value_win_on_same_key(self, tmp_path):
        db_path = tmp_path / "eoc.sqlite"
        report_store.upsert_report("RUN-W4-P2", payload={"title": "舊"}, db_path=db_path)
        report_store.upsert_report(
            "RUN-W4-P2", payload={"title": "新"}, payload_merge=True, db_path=db_path
        )
        assert report_store.get_report("RUN-W4-P2", db_path=db_path)["payload"] == {"title": "新"}

    def test_default_callers_still_replace_payload(self, tmp_path):
        """不傳旗標時維持整份取代——多數呼叫端要的就是這個語意。"""
        db_path = tmp_path / "eoc.sqlite"
        report_store.upsert_report("RUN-W4-P3", payload={"a": 1}, db_path=db_path)
        report_store.upsert_report("RUN-W4-P3", payload={"b": 2}, db_path=db_path)
        assert report_store.get_report("RUN-W4-P3", db_path=db_path)["payload"] == {"b": 2}

    def test_default_callers_keep_last_write_wins(self, tmp_path):
        """不傳旗標的呼叫端行為完全不變（例如核准流程要能寫 completed）。"""
        db_path = tmp_path / "eoc.sqlite"
        report_store.upsert_report("RUN-W4-S5", status="awaiting_review", db_path=db_path)
        report_store.upsert_report("RUN-W4-S5", status="running", db_path=db_path)
        assert report_store.get_report("RUN-W4-S5", db_path=db_path)["status"] == "running"


class TestSafeStartReportKeepsReviewStatus:
    """真實情境：產報完成 → 承辦人按審核 → runtime 以同一 runId 啟動。"""

    def test_start_does_not_reset_awaiting_review(self, tmp_path, monkeypatch):
        db_path = tmp_path / "eoc.sqlite"
        monkeypatch.setenv("EOC_SQLITE_PATH", str(db_path))
        monkeypatch.setenv("EOC_RUN_LEDGER", "on")

        # 路徑乙：數值檢核在 A5 之後把這一報寫成「等待人工審核」
        report_store.upsert_report(
            "RUN-W4-HITL",
            event="康芮",
            report_seq=3,
            status="awaiting_review",
            validation_status="passed",
            publication_blocked=False,
            payload={"numeric_validation": {"failed": 0, "total": 52}},
            db_path=db_path,
        )

        workflow_runtime._safe_start_report(
            "RUN-W4-HITL", "human_review", {"event": "康芮", "reportSeq": 3}, NOW
        )

        row = report_store.get_report("RUN-W4-HITL", db_path=db_path)
        assert row["status"] == "awaiting_review"
        assert row["validation_status"] == "passed"
        # payload 也不得被 start 的 metadata 整份蓋掉：狀態守住了、摘要卻不見，
        # 帳本一樣回答不了「這一報的數值檢核結果是什麼」。
        assert row["payload"]["numeric_validation"] == {"failed": 0, "total": 52}
        assert row["payload"]["triggerType"] == "human_review"

        # `_safe_start_report` 會吞例外，所以要證明它「真的跑到了」而不是靜靜失敗——
        # 少了這一條，上面兩個斷言在完全沒寫入的情況下也會是綠的。
        actions = report_store.get_actions("RUN-W4-HITL", db_path=db_path)
        assert [a["action"] for a in actions] == ["workflow_start"]

    def test_start_on_a_brand_new_run_still_writes_running(self, tmp_path, monkeypatch):
        """正向路徑：全新的 run 照樣要被寫成 running。"""
        db_path = tmp_path / "eoc.sqlite"
        monkeypatch.setenv("EOC_SQLITE_PATH", str(db_path))
        monkeypatch.setenv("EOC_RUN_LEDGER", "on")

        workflow_runtime._safe_start_report(
            "RUN-W4-NEW", "hard_gate", {"event": "康芮", "reportSeq": 1}, NOW
        )

        row = report_store.get_report("RUN-W4-NEW", db_path=db_path)
        assert row is not None
        assert row["status"] == "running"
        assert row["event"] == "康芮"
