"""正式輸出 DOCX 的檔名要能分出「第幾報」。

起因：承辦人反映產出的處置報告檔名都一樣、分不出報次。實際有兩個病因：

1. `/api/report-docx`（首頁「下載處置報告」）的檔名是 `EOC_Report_<run_id>_<digest>_v1`
   ——雖然不會互相覆寫，但沒有事件與報次，一次下載多報時人眼分不出誰是誰。
2. `/api/board/generate`（看板 DB 產報草稿）沒有把來源標籤傳給
   `board_replay_generate.generate()`，於是承辦友善檔名整段不生效，
   一律叫 `未核可草稿_seq_NN.docx`。

這份測試守住修法，並守住**不能為了好看而犧牲的兩件事**：
唯一性（不同 run 不得撞檔名）與不編造（帳本沒報次時不寫「第00報」）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.scripts import board_query
from backend.services import report_store


@pytest.fixture()
def ledger(monkeypatch, tmp_path) -> Path:
    db_path = tmp_path / "eoc.sqlite"
    monkeypatch.setenv("EOC_SQLITE_PATH", str(db_path))
    return db_path


def test_basename_carries_event_and_report_seq(ledger):
    report_store.upsert_report(
        "RUN-NAME-001", event="康芮颱風", report_seq=3,
        report_time="2024-10-31T18:00:00+08:00", status="awaiting_review",
        db_path=ledger,
    )

    name = board_query._artifact_basename("RUN-NAME-001", 1)

    assert name.startswith("康芮颱風_第03報_20241031-1800_")
    assert "正式版" in name
    assert "_v1_" in name


def test_basename_stays_unique_across_runs_of_the_same_report_seq(ledger):
    """同事件同報次重產（訂正）會有第二個 run——檔名必須還是不同。

    若檔名只有「事件＋報次」，第二個 run 會撞到第一個 run 已存在的檔案；
    而 render 端「檔名已存在就沿用」的規則會讓後者交付到前者的 bytes，
    磁碟內容與帳本記載從此不一致。
    """
    for run_id in ("RUN-NAME-A", "RUN-NAME-B"):
        report_store.upsert_report(
            run_id, event="康芮颱風", report_seq=3,
            report_time="2024-10-31T18:00:00+08:00", db_path=ledger,
        )

    first = board_query._artifact_basename("RUN-NAME-A", 1)
    second = board_query._artifact_basename("RUN-NAME-B", 1)

    assert first != second
    # 兩者都仍看得出是第 03 報
    assert "_第03報_" in first and "_第03報_" in second


def test_basename_falls_back_without_inventing_a_report_seq(ledger):
    """帳本沒有報次時退回舊檔名，**不得**出現「第00報」這種編出來的報次。"""
    report_store.upsert_report("RUN-NAME-NOSEQ", event="某事件", db_path=ledger)

    name = board_query._artifact_basename("RUN-NAME-NOSEQ", 2)

    assert name == "EOC_Report_RUN-NAME-NOSEQ_" + name.split("_")[-2] + "_v2"
    assert "第00報" not in name
    assert "報" not in name


def test_basename_ignores_report_seq_that_is_not_a_positive_integer(ledger):
    report_store.upsert_report("RUN-NAME-BAD", event="某事件", report_seq=0, db_path=ledger)

    assert "報" not in board_query._artifact_basename("RUN-NAME-BAD", 1)


def test_basename_uses_created_at_when_ledger_has_no_report_time(ledger):
    report_store.upsert_report(
        "RUN-NAME-NOTIME", event="丹娜絲", report_seq=12,
        created_at="2025-07-06T09:30:00+08:00", db_path=ledger,
    )

    name = board_query._artifact_basename("RUN-NAME-NOTIME", 1)

    assert name.startswith("丹娜絲_第12報_20250706-0930_")


def test_basename_drops_unparseable_timestamp_instead_of_guessing(ledger):
    report_store.upsert_report(
        "RUN-NAME-BADTIME", event="楊柳", report_seq=5,
        report_time="not-a-timestamp", created_at="also-not-a-timestamp",
        db_path=ledger,
    )

    name = board_query._artifact_basename("RUN-NAME-BADTIME", 1)

    assert name.startswith("楊柳_第05報_正式版_v1_")


@pytest.mark.parametrize("value,expected", [
    ("2024-10-31T18:00:00+08:00", "20241031-1800"),
    ("2024-10-31 18:00:00", "20241031-1800"),
    ("2024-10-31", ""),
    ("", ""),
    (None, ""),
    ("xxxx-xx-xxTxx:xx", ""),
])
def test_filename_stamp(value, expected):
    assert board_query._filename_stamp(value) == expected


def test_event_name_with_path_separators_cannot_escape_the_output_dir(ledger):
    report_store.upsert_report(
        "RUN-NAME-EVIL", event="../../etc", report_seq=1, db_path=ledger,
    )

    name = board_query._artifact_basename("RUN-NAME-EVIL", 1)

    assert "/" not in name and "\\" not in name and ".." not in name
