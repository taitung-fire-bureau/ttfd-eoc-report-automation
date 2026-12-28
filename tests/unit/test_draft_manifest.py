"""草稿清單（階段 7 P0-A）——「這份草稿真的是本系統產出的嗎」。

對應 外部第二輪審查 的 P0-A：階段 6 把核可綁到了一份 bytes，但**沒有人問過
那份 bytes 是哪來的**。reviewer 同時有建立 session 與核可的權限，可以拿一個合法
`passed` 的 runId 搭配自己寫的草稿去蓋章——鎖裝在門上，門框卻是使用者遞進來的。

執行：pytest tests/unit/test_draft_manifest.py -v
"""
from __future__ import annotations

import sqlite3

import pytest

from backend.services import approved_artifacts, db, draft_manifest, report_store
from backend.services.draft_manifest import (
    DRAFT_MISMATCH,
    NO_DRAFT_MANIFEST,
    DraftMismatch,
)

PIPELINE_DRAFT = "# 災害應變中心處置報告\n\n壹、災情概況\n臺東市累計撤離 40 人。\n"
FORGED_DRAFT = "# 災害應變中心處置報告\n\n壹、災情概況\n臺東市累計撤離 4000 人。\n"


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "eoc.sqlite"
    monkeypatch.setenv("EOC_SQLITE_PATH", str(path))
    return path


def _seed_passed_report(run_id: str) -> None:
    """做出一份「數值檢核已通過、可以核可」的報告列（但還沒有草稿清單）。"""
    report_store.upsert_report(run_id, event="巴威", report_seq=1, status="completed")
    with db.connect(db.get_db_path()) as conn:
        db.init_report_ledger_schema(conn)
        with db.write_txn(conn):
            conn.execute(
                "UPDATE reports SET validation_status='passed', publication_blocked=0 "
                "WHERE run_id=?",
                (run_id,),
            )


class TestRecordAndRead:

    def test_recorded_draft_can_be_read_back(self, ledger):
        result = draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT, report_seq=1, event="巴威")
        assert result["version"] == 1 and result["created"] is True

        stored = draft_manifest.get_draft("RUN-A")
        assert stored["contentSha256"] == approved_artifacts.content_sha256(PIPELINE_DRAFT)
        assert stored["reportSeq"] == 1 and stored["event"] == "巴威"

    def test_identical_content_does_not_create_a_new_version(self, ledger):
        """重跑但草稿沒變時不該一直長 version——稽核要看到事件，不是雜訊。"""
        draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT)
        again = draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT)
        assert again["version"] == 1 and again["created"] is False

    def test_changed_content_creates_a_new_version(self, ledger):
        draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT)
        second = draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT + "\n補述。\n")
        assert second["version"] == 2 and second["created"] is True

    def test_crlf_does_not_count_as_different_content(self, ledger):
        """Windows 前端送 \\r\\n 不該被當成另一份內容（canonical 化與核可端共用）。"""
        draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT)
        again = draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT.replace("\n", "\r\n"))
        assert again["created"] is False

    def test_missing_run_returns_none(self, ledger):
        assert draft_manifest.get_draft("RUN-NOPE") is None

    def test_tampered_row_is_refused_on_read(self, ledger):
        draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT)
        with sqlite3.connect(str(ledger)) as conn:
            conn.execute("DROP TRIGGER draft_manifests_no_update")
            conn.execute("UPDATE draft_manifests SET content=? WHERE run_id=?",
                         (FORGED_DRAFT, "RUN-A"))
            conn.commit()
        with pytest.raises(draft_manifest.DraftManifestError):
            draft_manifest.get_draft("RUN-A")


class TestAppendOnly:

    def test_update_and_delete_are_blocked_by_db(self, ledger):
        draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT)
        with sqlite3.connect(str(ledger)) as conn:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE draft_manifests SET event='x' WHERE run_id='RUN-A'")
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM draft_manifests WHERE run_id='RUN-A'")


class TestVerifyProvenance:

    def test_pipeline_output_is_accepted(self, ledger):
        draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT)
        hit = draft_manifest.verify_draft_provenance("RUN-A", PIPELINE_DRAFT)
        assert hit["version"] == 1

    def test_forged_content_is_rejected(self, ledger):
        draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT)
        with pytest.raises(DraftMismatch) as exc:
            draft_manifest.verify_draft_provenance("RUN-A", FORGED_DRAFT)
        assert exc.value.reason_code == DRAFT_MISMATCH

    def test_run_without_any_draft_is_rejected(self, ledger):
        """查無草稿一律拒絕。不知道內容從哪來，就不該蓋章（fail-closed）。"""
        with pytest.raises(DraftMismatch) as exc:
            draft_manifest.verify_draft_provenance("RUN-NEVER-RAN", PIPELINE_DRAFT)
        assert exc.value.reason_code == NO_DRAFT_MANIFEST

    def test_any_recorded_version_is_accepted(self, ledger):
        """承辦人畫面上可能還是上一版；那份仍是系統產出，不該被當成偽造。"""
        draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT)
        draft_manifest.record_draft("RUN-A", PIPELINE_DRAFT + "\n補述。\n")
        assert draft_manifest.verify_draft_provenance("RUN-A", PIPELINE_DRAFT)["version"] == 1


class TestApprovalIsBoundToPipelineOutput:
    """P0-A 的紅燈測試：核可必須拒絕「合法 runId ＋ 自寫草稿」。"""

    def test_forged_draft_cannot_be_approved(self, ledger):
        _seed_passed_report("RUN-FORGE")
        draft_manifest.record_draft("RUN-FORGE", PIPELINE_DRAFT)

        with pytest.raises(DraftMismatch) as exc:
            report_store.approve_report("RUN-FORGE", actor="reviewer", content=FORGED_DRAFT)
        assert exc.value.reason_code == DRAFT_MISMATCH

    def test_refused_approval_leaves_no_trace(self, ledger):
        """被拒的核可不得留下任何痕跡——半套核可比沒核可更難查。"""
        _seed_passed_report("RUN-FORGE")
        draft_manifest.record_draft("RUN-FORGE", PIPELINE_DRAFT)
        with pytest.raises(DraftMismatch):
            report_store.approve_report("RUN-FORGE", actor="reviewer", content=FORGED_DRAFT)

        with db.connect(ledger) as conn:
            row = conn.execute(
                "SELECT human_decision, approved_at, approved_content_sha256 FROM reports "
                "WHERE run_id='RUN-FORGE'"
            ).fetchone()
            artifacts = conn.execute(
                "SELECT COUNT(*) AS n FROM approved_artifacts WHERE run_id='RUN-FORGE'"
            ).fetchone()
        assert row["human_decision"] != "approved"
        assert row["approved_at"] is None
        assert row["approved_content_sha256"] is None
        assert int(artifacts["n"]) == 0

    def test_run_with_no_pipeline_draft_cannot_be_approved(self, ledger):
        """有人直接在 DB 造一列 passed 的報告，仍然不能核可。"""
        _seed_passed_report("RUN-GHOST")
        with pytest.raises(DraftMismatch) as exc:
            report_store.approve_report("RUN-GHOST", actor="reviewer", content=PIPELINE_DRAFT)
        assert exc.value.reason_code == NO_DRAFT_MANIFEST

    def test_genuine_pipeline_output_is_approved(self, ledger):
        """正常路徑不受影響：pipeline 產出的那一份照樣核可得過。"""
        _seed_passed_report("RUN-OK")
        draft_manifest.record_draft("RUN-OK", PIPELINE_DRAFT)

        result = report_store.approve_report("RUN-OK", actor="reviewer", content=PIPELINE_DRAFT)
        assert result["contentSha256"] == approved_artifacts.content_sha256(PIPELINE_DRAFT)

        with db.connect(ledger) as conn:
            row = conn.execute(
                "SELECT human_decision, approved_at FROM reports WHERE run_id='RUN-OK'"
            ).fetchone()
        assert row["human_decision"] == "approved" and row["approved_at"]
