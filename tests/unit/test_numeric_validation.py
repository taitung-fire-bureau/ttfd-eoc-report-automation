import sqlite3
from pathlib import Path

from backend.services import draft_manifest
from backend.services.numeric_validation import validate_numeric_report
from backend.services.report_store import approve_report, get_exact_approved_baseline


SOURCE = {
    "source_system": "TTFD_BOARD_DB",
    "source_mode": "primary",
    "source_locator": "mysql://board/evacuation",
    "source_field": "evacuation.total",
    "source_record_id": "evacuation#42",
}


def _record(value, *, key="evacuation_rows:太麻里鄉/香蘭村:累計撤離",
            field_class="cumulative_strict"):
    return {
        "provenance_id": "VP-0001", "rendered": str(value), "value": value,
        "status": "sourced", "chapter": "撤離及收容情形", "section": "撤離人數",
        "line_no": 12, "start": 20, "end": 23, "location_id": "L12:C21-23",
        "matches": [{
            "canonical_key": key, "field_class": field_class,
            "table_id": "evacuation_rows", "row_key": "太麻里鄉/香蘭村",
            "row_label": "太麻里鄉", "column": "累計撤離", "source": SOURCE,
            "row_index": 0, "column_index": 5, "docx_bookmark": "vp_test",
        }],
    }


def _draft_body(value: int) -> str:
    return f"累計撤離 {value} 人"


def _validate(db_path: Path, run_id: str, seq: int, value: int):
    return validate_numeric_report(
        run_id=run_id, event="測試颱風", report_seq=seq,
        provenance_records=[_record(value)],
        value_summary={"total": 1, "unsourced_count": 0},
        draft_body=_draft_body(value), db_path=db_path,
    )


def _approve(db_path: Path, run_id: str, value: int, *, seq: int = 1):
    """走一次**完整**的核准：草稿進 manifest → 核可時綁定那份內容。

    W0（2026-09-15）起，N-1 基準要求 `approved_at` 與 `approved_content_sha256`
    都在——沒有綁定內容的核可，發布閘本來就以 `NO_APPROVED_ARTIFACT` 拒絕放行，
    基準查詢現在用同一把尺。原本這裡寫的是 `approve_report(run_id, actor=...)`，
    那建出來的是一份「核可了 run_id、沒核可內容」的報：拿它當基準等於在測
    一個不該存在的狀態，測到的也不是真正的跨報比對。
    """
    body = _draft_body(value)
    draft_manifest.record_draft(run_id, body, report_seq=seq, event="測試颱風", db_path=db_path)
    approve_report(run_id, actor="tester", content=body, db_path=db_path)


def test_first_report_baseline_not_applicable_and_can_publish(tmp_path):
    result = _validate(tmp_path / "ledger.sqlite", "RUN-1", 1, 100)
    assert result["publicationAllowed"] is True
    assert result["baseline"]["status"] == "not_applicable"


def test_second_report_without_exact_approved_n_minus_one_is_marked_not_blocked(tmp_path):
    """W3（裁示 3）：查無合格 N-1 由「P2 擋」改成「P3 標示」。

    原本這裡斷言 `publicationAllowed is False`。改的理由是它造成死結：
    第一報沒被核可，第二報就永遠發不出去——跨報比對是「比得了就比」的檢核，
    不該當成發布的前提。**但不擋不等於不說**，所以標示要求一併釘在這裡，
    只驗「不擋」會讓日後有人順手把這條 check 刪掉還全綠。
    """
    result = _validate(tmp_path / "ledger.sqlite", "RUN-2", 2, 100)
    assert result["publicationAllowed"] is True
    assert result["baseline"]["requiredReportSeq"] == 1
    assert result["baseline"]["status"] == "missing"
    check = next(c for c in result["checks"] if c["rule_id"] == "NV-B001")
    assert check["severity"] == "P3" and check["status"] == "missing_baseline"
    assert any(item.get("rule_id") == "NV-B001" for item in result["alerts"])


def test_exact_approved_baseline_detects_cumulative_regression(tmp_path):
    db_path = tmp_path / "ledger.sqlite"
    assert _validate(db_path, "RUN-1", 1, 100)["publicationAllowed"] is True
    _approve(db_path, "RUN-1", 100)

    result = _validate(db_path, "RUN-2", 2, 80)
    assert result["baseline"]["runId"] == "RUN-1"
    assert result["publicationAllowed"] is False
    failed = next(check for check in result["checks"] if check["rule_id"] == "NV-X001")
    assert failed["previous"] == 100
    assert failed["current"] == 80
    assert failed["report_location"]["line_no"] == 12
    assert failed["source_location"]["source_record_id"] == "evacuation#42"


def test_approved_report_values_are_immutable(tmp_path):
    db_path = tmp_path / "ledger.sqlite"
    _validate(db_path, "RUN-1", 1, 100)
    _approve(db_path, "RUN-1", 100)

    attempted = _validate(db_path, "RUN-1", 1, 999)
    assert attempted["publicationAllowed"] is False
    assert any(check["rule_id"] == "NV-P001" for check in attempted["checks"])

    baseline = get_exact_approved_baseline("測試颱風", 2, db_path=db_path)
    assert baseline is not None
    assert [value["value"] for value in baseline["values"]] == [100]


def test_does_not_fallback_to_older_approved_report(tmp_path):
    db_path = tmp_path / "ledger.sqlite"
    _validate(db_path, "RUN-1", 1, 100)
    _approve(db_path, "RUN-1", 100)
    # 第 3 報需要精確第 2 報；只有第 1 報不可以拿來替代。
    result = _validate(db_path, "RUN-3", 3, 100)
    assert result["baseline"]["status"] == "missing"
    assert result["baseline"]["runId"] is None, "不得退回更舊的已核准報當基準"
    assert get_exact_approved_baseline("測試颱風", 3, db_path=db_path) is None
    # W3：查無合格基準改為 P3 標示、不阻擋發布（見
    # test_second_report_without_exact_approved_n_minus_one_is_marked_not_blocked）。
    # 這一條要守的是「不退回更舊報次」，不是「查無基準就擋」——原本用
    # publicationAllowed 當代理指標，改了政策就會連帶失去本來要守的東西。
    assert result["publicationAllowed"] is True


def test_unverified_current_value_blocks_even_on_first_report(tmp_path):
    result = validate_numeric_report(
        run_id="RUN-U", event="測試颱風", report_seq=1,
        provenance_records=[], value_summary={"total": 1, "unsourced_count": 1},
        db_path=tmp_path / "ledger.sqlite",
    )
    assert result["publicationAllowed"] is False
    assert result["checks"][0]["rule_id"] == "NV-S001"


def test_identical_content_in_different_runs_keeps_separate_snapshots(tmp_path):
    db_path = tmp_path / "ledger.sqlite"
    first = _validate(db_path, "RUN-A", 1, 100)
    second = _validate(db_path, "RUN-B", 1, 100)

    assert first["sourceDigest"] == second["sourceDigest"]
    assert first["sourceSnapshotId"] != second["sourceSnapshotId"]
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT snapshot_id, run_id FROM source_snapshots ORDER BY run_id"
        ).fetchall()
    assert rows == [
        (first["sourceSnapshotId"], "RUN-A"),
        (second["sourceSnapshotId"], "RUN-B"),
    ]
