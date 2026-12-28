"""N-1 基準只能是「真正完成的核准」（W0）。

## 為什麼要這一組測試

`get_exact_approved_baseline()` 決定下一報要拿哪一版來比。它挑錯人，整條
跨報檢核就是拿污染資料在比，而且**不會有任何告警**——它會安靜地通過。

修復前，這道查詢只看三件事：`human_decision='approved'`、
`validation_status='passed'`、`COALESCE(publication_blocked, 0) = 0`。
三件事都可以在「核准其實沒完成」的情況下成立：

- `workflow_runtime._safe_finalize_report` 在核准交易**還沒開始**前就先把
  `human_decision='approved'` 寫進 reports，之後才輪到 `approve_report()`
  去寫 `approved_at` 與綁定產物。中間任何一步失敗，就留下一列
  `approved` + `approved_at=NULL` 的半成品。
- `COALESCE(..., 0)` 讓 `publication_blocked IS NULL`（從沒跑過數值檢核的列，
  例如 `_safe_start_report` 或看板回溯產報建出來的）**被當成沒有被阻擋**。
- 沒有綁定核准產物（`approved_content_sha256 IS NULL`）的核可，發布閘
  以 `NO_APPROVED_ARTIFACT` 拒絕放行——基準查詢卻照收。

發布閘與基準查詢對「什麼叫已核准」用不同的尺，就是這組測試要消滅的東西。

四個「不得被選中」的案例在修復前有三個是綠的（＝缺陷成立）。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from backend.services import db, draft_manifest
from backend.services.numeric_validation import validate_numeric_report
from backend.services.report_store import approve_report, get_exact_approved_baseline


SOURCE = {
    "source_system": "TTFD_BOARD_DB",
    "source_mode": "primary",
    "source_locator": "mysql://board/evacuation",
    "source_field": "evacuation.total",
    "source_record_id": "evacuation#42",
}
EVENT = "基準測試颱風"


def _record(value: int) -> dict:
    return {
        "provenance_id": "VP-0001", "rendered": str(value), "value": value,
        "status": "sourced", "chapter": "撤離及收容情形", "section": "撤離人數",
        "line_no": 12, "start": 20, "end": 23, "location_id": "L12:C21-23",
        "matches": [{
            "canonical_key": "evacuation_rows:太麻里鄉/香蘭村:累計撤離",
            "field_class": "cumulative_strict",
            "table_id": "evacuation_rows", "row_key": "太麻里鄉/香蘭村",
            "row_label": "太麻里鄉", "column": "累計撤離", "source": SOURCE,
            "row_index": 0, "column_index": 5, "docx_bookmark": "vp_test",
        }],
    }


def _draft_body(value: int) -> str:
    return f"累計撤離 {value} 人"


def _validate(db_path: Path, run_id: str, seq: int, value: int) -> dict:
    return validate_numeric_report(
        run_id=run_id, event=EVENT, report_seq=seq,
        provenance_records=[_record(value)],
        value_summary={"total": 1, "unsourced_count": 0},
        draft_body=_draft_body(value), db_path=db_path,
    )


def complete_approval(db_path: Path, run_id: str, seq: int, value: int) -> str:
    """跑完一份**真正完成**的核准：檢核通過 → 草稿進 manifest → 綁定內容核可。

    這是唯一有資格當 N-1 基準的樣子。測試要證明「不合格的挑不中」，
    就必須先有一個合格的樣本擺在旁邊，否則全部回 None 也會讓測試變綠
    （空 DB 的守門本來就會拒絕——那不是守住，是什麼都沒有）。
    """
    result = _validate(db_path, run_id, seq, value)
    assert result["publicationAllowed"] is True, result["checks"]
    body = _draft_body(value)
    draft_manifest.record_draft(run_id, body, report_seq=seq, event=EVENT, db_path=db_path)
    approve_report(run_id, actor="tester", content=body, db_path=db_path)
    return body


def _columns(db_path: Path, run_id: str) -> dict:
    with db.connect(db_path) as conn:
        row = conn.execute(
            "SELECT human_decision, validation_status, publication_blocked, "
            "approved_at, approved_content_sha256 FROM reports WHERE run_id = ?",
            (run_id,),
        ).fetchone()
    return dict(row) if row else {}


def _force(db_path: Path, run_id: str, **columns) -> None:
    """直接改欄位，模擬「帳本裡實際會出現的殘局」。

    刻意用原始 SQL 而不是走服務層：這些殘局本來就是服務層中途失敗留下來的，
    用服務層去製造它反而製造不出來。註：`db.connect` 在測試裡被 conftest
    包過，這裡仍走它，才不會繞過「不准碰正式 data/」的護欄。
    """
    assignments = ", ".join(f"{name} = ?" for name in columns)
    with db.connect(db_path) as conn:
        with db.write_txn(conn):
            conn.execute(
                f"UPDATE reports SET {assignments} WHERE run_id = ?",
                (*columns.values(), run_id),
            )


@pytest.fixture()
def ledger(tmp_path: Path) -> Path:
    return tmp_path / "ledger.sqlite"


# ── 合格的那一個：必須挑得中（正向保護，修復前後都該綠）────────────────


def test_complete_approval_is_selected_as_baseline(ledger: Path):
    complete_approval(ledger, "RUN-OK-1", 1, 100)

    baseline = get_exact_approved_baseline(EVENT, 2, db_path=ledger)

    assert baseline is not None, "完整核准的第 1 報必須能當第 2 報的基準"
    assert baseline["run_id"] == "RUN-OK-1"
    assert [value["value"] for value in baseline["values"]] == [100]


def test_complete_approval_still_publishable_end_to_end(ledger: Path):
    """加守門不能把承辦人的正常路徑一起擋掉（反向全綠不代表流程還走得通）。"""
    complete_approval(ledger, "RUN-OK-1", 1, 100)

    second = _validate(ledger, "RUN-OK-2", 2, 120)

    assert second["baseline"]["runId"] == "RUN-OK-1"
    assert second["publicationAllowed"] is True


# ── 四個不合格的：一個都不准被挑中 ────────────────────────────────


def test_approved_without_approved_at_is_not_baseline(ledger: Path):
    """核准交易沒走完：`human_decision='approved'` 但 `approved_at IS NULL`。

    這正是 `_safe_finalize_report` 提前代寫、後續 audit 或 `approve_report()`
    失敗之後留下的那一列。發布閘會拒絕它，基準查詢在修復前會接受它。
    """
    complete_approval(ledger, "RUN-HALF-1", 1, 100)
    _force(ledger, "RUN-HALF-1", approved_at=None)
    assert _columns(ledger, "RUN-HALF-1")["human_decision"] == "approved"

    assert get_exact_approved_baseline(EVENT, 2, db_path=ledger) is None


def test_approved_without_bound_artifact_is_not_baseline(ledger: Path):
    """核可了「一個 run_id」但沒綁定「一份內容」——發布閘的 NO_APPROVED_ARTIFACT。

    `approve_report(..., content=None)` 仍允許（舊 CLI 相容），但那種核可
    無法證明發出去的是被核可的東西，同樣不能拿來當下一報的比對基準。
    """
    _validate(ledger, "RUN-NOART-1", 1, 100)
    approve_report("RUN-NOART-1", actor="tester", db_path=ledger)
    columns = _columns(ledger, "RUN-NOART-1")
    assert columns["approved_at"] is not None
    assert columns["approved_content_sha256"] is None

    assert get_exact_approved_baseline(EVENT, 2, db_path=ledger) is None


def test_null_publication_blocked_is_not_baseline(ledger: Path):
    """`publication_blocked IS NULL` ＝ 從來沒跑過數值檢核，不是「沒有被阻擋」。"""
    complete_approval(ledger, "RUN-NULLBLK-1", 1, 100)
    _force(ledger, "RUN-NULLBLK-1", publication_blocked=None)

    assert get_exact_approved_baseline(EVENT, 2, db_path=ledger) is None


def test_modified_decision_is_not_baseline(ledger: Path):
    """人工修改版不是正式發布版（階段 5 政策），自然也不能當基準。"""
    complete_approval(ledger, "RUN-MOD-1", 1, 100)
    _force(ledger, "RUN-MOD-1", human_decision="modified")

    assert get_exact_approved_baseline(EVENT, 2, db_path=ledger) is None


def test_blocked_report_is_not_baseline(ledger: Path):
    complete_approval(ledger, "RUN-BLOCKED-1", 1, 100)
    _force(ledger, "RUN-BLOCKED-1", publication_blocked=1)

    assert get_exact_approved_baseline(EVENT, 2, db_path=ledger) is None


# ── 挑不中的時候，下一報要怎麼辦 ──────────────────────────────────


def test_polluted_baseline_does_not_silently_pass_next_report(ledger: Path):
    """被污染的那一列排除後，第 2 報必須落成「找不到基準」而不是「比對通過」。

    如果只斷言 `get_exact_approved_baseline()` 回 None，很容易漏掉真正的風險：
    下一報有沒有因此**安靜地**通過。
    """
    complete_approval(ledger, "RUN-HALF-1", 1, 100)
    _force(ledger, "RUN-HALF-1", approved_at=None)

    # 累計數字倒退（100 → 80）。若誤把半成品當基準，這裡會抓到 NV-X001；
    # 正確行為是根本沒有基準可比，落 NV-B001。
    second = _validate(ledger, "RUN-HALF-2", 2, 80)

    rule_ids = {check["rule_id"] for check in second["checks"]}
    assert "NV-B001" in rule_ids
    assert second["baseline"]["status"] == "missing"
    assert second["baseline"]["requiredReportSeq"] == 1


# ── 誰有資格寫 approved ──────────────────────────────────────────


def test_record_runtime_decision_refuses_approved(ledger: Path):
    from backend.services.report_store import record_runtime_decision

    _validate(ledger, "RUN-RD-1", 1, 100)

    with pytest.raises(ValueError, match="approve_report"):
        record_runtime_decision("RUN-RD-1", "approved", db_path=ledger)

    assert _columns(ledger, "RUN-RD-1")["human_decision"] is None


def test_record_runtime_decision_writes_other_decisions(ledger: Path):
    from backend.services.report_store import record_runtime_decision

    _validate(ledger, "RUN-RD-2", 1, 100)
    record_runtime_decision("RUN-RD-2", "changes_requested", db_path=ledger)

    columns = _columns(ledger, "RUN-RD-2")
    assert columns["human_decision"] == "changes_requested"
    assert columns["approved_at"] is None


def test_finalize_does_not_write_approved_before_the_approval_txn(
    ledger: Path, monkeypatch: pytest.MonkeyPatch,
):
    """核准的那一刻只能是 `approve_report()`，不能是 runtime finalize。

    這是 W0 的缺陷本體：finalize 跑在核可鏈的第二步，它寫下的 `approved`
    在第五步失敗時會變成孤兒（`approved_at IS NULL`）。
    """
    from backend.services import workflow_runtime

    monkeypatch.setenv("EOC_SQLITE_PATH", str(ledger))
    body = _draft_body(100)
    _validate(ledger, "RUN-FIN-1", 1, 100)
    draft_manifest.record_draft(
        "RUN-FIN-1", body, report_seq=1, event=EVENT, db_path=ledger)

    workflow_runtime._safe_finalize_report(
        {"runId": "RUN-FIN-1", "status": "completed",
         "completedAt": "2026-09-15T10:00:00+08:00", "stateSnapshot": {}},
        {"nextNode": "__end__", "workflowUpdate": {"human_decision": "approved"}},
        "approved",
    )

    # finalize 之後：核可鏈還沒走完，欄位不准是 approved。
    assert _columns(ledger, "RUN-FIN-1")["human_decision"] != "approved"
    assert get_exact_approved_baseline(EVENT, 2, db_path=ledger) is None

    # 走完最後一步才算數。
    approve_report("RUN-FIN-1", actor="tester", content=body, db_path=ledger)
    assert _columns(ledger, "RUN-FIN-1")["human_decision"] == "approved"
    assert get_exact_approved_baseline(EVENT, 2, db_path=ledger) is not None


def test_finalize_still_records_rejection(ledger: Path, monkeypatch: pytest.MonkeyPatch):
    """收緊 approved 不能順手把「退回也不記了」一起帶進來。"""
    from backend.services import workflow_runtime

    monkeypatch.setenv("EOC_SQLITE_PATH", str(ledger))
    _validate(ledger, "RUN-FIN-2", 1, 100)

    workflow_runtime._safe_finalize_report(
        {"runId": "RUN-FIN-2", "status": "completed",
         "completedAt": "2026-09-15T10:00:00+08:00", "stateSnapshot": {}},
        {"nextNode": "__end__", "workflowUpdate": {"human_decision": "rejected"}},
        "rejected",
    )

    assert _columns(ledger, "RUN-FIN-2")["human_decision"] == "rejected"


def test_upsert_without_payload_keeps_the_numeric_validation_summary(ledger: Path):
    """W0 順修：沒傳 payload 的 upsert 不得把既有 payload 洗成 `{}`。

    數值檢核把摘要寫進 `reports.payload`，而 finalize／start 都會再 upsert 一次。
    修復前那兩次會把摘要抹掉，帳本上只剩一個空物件。
    """
    import json

    from backend.services.report_store import upsert_report

    _validate(ledger, "RUN-PL-1", 1, 100)
    with db.connect(ledger) as conn:
        before = conn.execute(
            "SELECT payload FROM reports WHERE run_id = ?", ("RUN-PL-1",)).fetchone()[0]
    assert "numeric_validation" in json.loads(before)

    upsert_report("RUN-PL-1", status="completed", db_path=ledger)

    with db.connect(ledger) as conn:
        after = conn.execute(
            "SELECT payload FROM reports WHERE run_id = ?", ("RUN-PL-1",)).fetchone()[0]
    assert "numeric_validation" in json.loads(after)
