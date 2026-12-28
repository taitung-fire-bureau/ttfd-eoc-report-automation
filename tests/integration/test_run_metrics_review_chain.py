"""人工審核端的成效量測整合測試（階段 8）。

跑真正的 `workflow_runtime.start_workflow_run` / `resume_workflow_run`（路徑甲，
承辦人按「送審」與「核可／退回」時實際走的那條），驗四件事：

1. 審核開始與結束時間有記到，歷時算得出來。
2. **退回次數與核可分開計數**——既有的 `resumeCount` 把所有 resume 混在一起數。
3. 審核端不會把「開始審核」誤記成「第二次產報嘗試」（要求 1 的反面）。
4. 成效量測與 append-only 稽核帳本對同一次決策的說法一致。
"""
from __future__ import annotations

import pytest

from backend.services import run_metrics


@pytest.fixture()
def review_env(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(tmp_path / "workflow-runs.json"))
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    monkeypatch.setenv("LANGGRAPH_CHECKPOINTER", "sqlite")
    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(tmp_path / "langgraph.sqlite"))
    monkeypatch.setenv("EOC_SQLITE_PATH", str(tmp_path / "eoc.sqlite"))
    monkeypatch.setenv("EOC_RUN_METRICS", "on")
    return tmp_path / "eoc.sqlite"


DRAFT_BODY = "壹、災情概況\n本轄累計淹水 12 處，傷亡 0 人。\n"


def _start(run_id: str, *, source: str = "real", body: str = DRAFT_BODY):
    """從 Python 這一側啟動——`source` 放在 `metadata` 裡，那是 workflow start 的契約。

    ⚠ 這**不涵蓋**「Node 端有沒有把 request 的 top-level `source` 放進 metadata」。
    那是另一層的問題，而且真的曾經漏掉（階段 8 code review M-03：首頁把 source 放在
    POST 的 top level，`sessions.js` 只展開原 metadata，於是所有走人工審核入口的 run
    都被分到 unknown）。那一層由
    `dashboard/__tests__/sessionRunKindMetadata.test.js` 打真 handler、真 request 形狀。
    """
    from backend.services.workflow_runtime import start_workflow_run

    return start_workflow_run(
        run_id,
        trigger_type="manual",
        metadata={
            "source": source,
            "event": "測試颱風",
            "reportSeq": 1,
            "draftReport": {
                "title": "災害應變中心處置報告",
                "body": body,
                "sources": [],
                "generated_at": "2026-09-01T10:00:00+08:00",
            },
        },
    )


def test_review_start_and_end_are_measured(review_env):
    from backend.services.workflow_runtime import resume_workflow_run

    started = _start("RM-REVIEW-1")
    row = run_metrics.get_run_metric("RM-REVIEW-1", db_path=review_env)
    assert row is not None
    assert row["review_started_at"], "建立審核就是把報告交到承辦人手上，時間必須記下"
    assert row["review_ended_at"] is None

    resume_workflow_run(thread_id=started["threadId"], decision="approved")

    row = run_metrics.get_run_metric("RM-REVIEW-1", db_path=review_env)
    assert row["review_ended_at"]
    assert isinstance(row["review_duration_ms"], int) and row["review_duration_ms"] >= 0
    assert row["final_decision"] == "approved"
    assert row["human_rejection_count"] == 0     # 核可不是退回


def test_rejection_is_counted_separately_from_approval(review_env):
    from backend.services.workflow_runtime import resume_workflow_run

    started = _start("RM-REVIEW-2")
    resume_workflow_run(thread_id=started["threadId"], decision="rejected")

    row = run_metrics.get_run_metric("RM-REVIEW-2", db_path=review_env)
    assert row["human_rejection_count"] == 1
    assert row["final_decision"] == "rejected"


def test_review_start_does_not_inflate_production_attempts(review_env):
    """審核端用 `ensure_run`，不得把「開始審核」記成第二次產報嘗試。"""
    run_metrics.start_run(
        "RM-REVIEW-3", run_kind=run_metrics.RUN_KIND_LIVE, db_path=review_env
    )
    _start("RM-REVIEW-3")

    row = run_metrics.get_run_metric("RM-REVIEW-3", db_path=review_env)
    assert row["attempt_no"] == 1
    # 產報端已經定過分類，審核端不得覆寫掉
    assert row["run_kind"] == run_metrics.RUN_KIND_LIVE


def test_review_only_run_still_gets_a_row_classified_as_unknown(review_env):
    """只走過審核、沒走過產報的 run（例如 hard gate 直接開單）也要有一列。

    分類是 `unknown` 而不是 `live`：這一報的資料來源這條路徑並不知道，
    猜成實戰就是灌水。
    """
    _start("RM-REVIEW-4", source="")
    row = run_metrics.get_run_metric("RM-REVIEW-4", db_path=review_env)
    assert row is not None
    assert row["run_kind"] == run_metrics.RUN_KIND_UNKNOWN


def test_metrics_and_audit_ledger_agree_on_the_decision(review_env):
    """成效量測與 append-only 稽核帳本對同一次決策必須說同一件事。

    兩邊資料重疊是刻意的冗餘（一個可查詢、一個防竄改）。冗餘的價值就在於
    對得起來——對不起來時代表其中一邊漏寫了。
    """
    from backend.services.audit_ledger import read_ledger
    from backend.services.workflow_runtime import resume_workflow_run

    started = _start("RM-REVIEW-5")
    resume_workflow_run(thread_id=started["threadId"], decision="approved")

    row = run_metrics.get_run_metric("RM-REVIEW-5", db_path=review_env)
    approvals = [
        entry["event"] for entry in read_ledger()
        # ⚠ 稽核事件的鍵是 `runId`（駝峰），不是 DB 欄位的 run_id
        if entry["event"].get("runId") == "RM-REVIEW-5"
        and entry["event"].get("event_class") == "final_approval"
    ]
    assert len(approvals) == 1
    assert approvals[0]["decision"] == row["final_decision"] == "approved"


def test_review_timing_survives_a_second_resume_attempt(review_env):
    """第一次退回、之後另開一輪審核：開始時間保留第一次，結束時間更新到最後一次。"""
    from backend.services.workflow_runtime import resume_workflow_run

    started = _start("RM-REVIEW-6")
    resume_workflow_run(thread_id=started["threadId"], decision="rejected")
    first = run_metrics.get_run_metric("RM-REVIEW-6", db_path=review_env)

    # 同一報再開一次審核（實務上是承辦人退回後重新送審）
    run_metrics.record_review_started("RM-REVIEW-6", db_path=review_env)
    run_metrics.record_review_ended(
        "RM-REVIEW-6", decision="approved", rejected=False, db_path=review_env
    )

    second = run_metrics.get_run_metric("RM-REVIEW-6", db_path=review_env)
    assert second["review_started_at"] == first["review_started_at"]
    assert second["review_ended_at"] >= first["review_ended_at"]
    assert second["human_rejection_count"] == 1
    assert second["final_decision"] == "approved"


def test_approval_without_a_modified_report_records_zero_not_null(review_env):
    """一般核可沒有修改稿＝**確定沒改任何欄位**，要記 0 並註明算法（H-03）。

    留 NULL 會讓 `modified_fields` 的樣本數永遠是 0，統計上看起來像從來沒量過這件事。
    """
    from backend.services.workflow_runtime import resume_workflow_run

    started = _start("RM-REVIEW-7")
    resume_workflow_run(thread_id=started["threadId"], decision="approved")

    row = run_metrics.get_run_metric("RM-REVIEW-7", db_path=review_env)
    assert row["modified_field_count"] == 0
    assert row["modified_field_method"] == "no_modified_report"
