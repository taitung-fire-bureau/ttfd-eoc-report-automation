"""發布閘（階段 6）：正式發布版本的必要條件與失敗路徑。

code review 後補了兩組：H-01（核可必須綁定一份具體內容）與 H-06（未知狀態一律
不當成安全）。因此凡是「應該可發布」的情境，`approve_report()` 都必須帶 `content`。

每個測試都導向 tmp DB——`data/eoc.sqlite` 在開發機上有真實資料，絕不能碰。
"""
from __future__ import annotations

import pytest

from backend.services import approved_artifacts, db, draft_manifest, report_store
from backend.services.publication_gate import (
    PublicationDenied,
    assert_publishable,
    evaluate_publication,
    is_publishable,
)


DRAFT = "# 處置報告\n\n壹、災情概況\n\n本轄計 12 件。\n"
OTHER = "# 處置報告\n\n壹、災情概況\n\n無災情。\n"


@pytest.fixture()
def db_path(tmp_path):
    return tmp_path / "ledger.sqlite"


def _seed(db_path, run_id="RUN-1", draft=DRAFT, **overrides):
    """建一份「已通過檢核但尚未核可」的報，測試再各自往上疊。

    同時登記一筆草稿清單：階段 7 P0-A 之後，核可必須能證明「要蓋章的這份內容
    是本系統為這一報產出的」，而正式流程裡那筆是 `run_pipeline` 寫的。這裡補上
    等效的一步，測的才是發布閘本身，不是缺了前置資料。
    `OTHER` 刻意**不**登記——它在測試裡的角色就是「不是系統產出的另一份內容」。
    """
    fields = {
        "event": "測試事件",
        "event_key": "測試事件",
        "report_seq": 1,
        "status": "awaiting_review",
        "validation_status": "passed",
        "publication_blocked": False,
    }
    fields.update(overrides)
    report_store.upsert_report(run_id, db_path=db_path, **fields)
    if draft is not None:
        draft_manifest.record_draft(run_id, draft, db_path=db_path)
    return run_id


class TestPublishableConditions:
    def test_approved_and_validated_report_is_publishable(self, db_path):
        run_id = _seed(db_path)
        report_store.approve_report(
            run_id, actor="reviewer1", content=DRAFT, db_path=db_path,
        )

        verdict = evaluate_publication(run_id, db_path=db_path)

        assert verdict["publishable"] is True
        assert verdict["reasonCode"] is None
        assert verdict["report"]["humanDecision"] == "approved"
        assert verdict["report"]["approvedAt"]
        assert is_publishable(run_id, db_path=db_path) is True

    def test_validated_but_not_yet_approved_is_not_publishable(self, db_path):
        """階段 6 的核心條件：檢核過 ≠ 可發布，還要人簽字。"""
        run_id = _seed(db_path)

        verdict = evaluate_publication(run_id, db_path=db_path)

        assert verdict["publishable"] is False
        assert verdict["reasonCode"] == "NOT_APPROVED"
        assert "尚未經人工核可" in verdict["message"]

    def test_human_decision_approved_without_timestamp_is_not_publishable(self, db_path):
        """只把 human_decision 寫成 approved、沒有 approved_at → 仍不放行。

        「有人把欄位設成 approved」不等於「走過核可流程」。兩個欄位都要求，
        才擋得住繞過 `approve_report()` 的寫法。

        W0（2026-09-15）後，正式路徑已經產不出這種列了——runtime finalize 改走
        `record_runtime_decision()`，它收到 `approved` 會 raise。但這道守門要留著：
        帳本裡仍可能有舊資料或直接以 SQL 寫進來的列，發布閘不該假設上游都守規矩。
        同一組條件現在也長在 `get_exact_approved_baseline()` 上（見
        `tests/unit/test_baseline_integrity.py`），兩處用同一把尺。
        """
        run_id = _seed(db_path, human_decision="approved")

        verdict = evaluate_publication(run_id, db_path=db_path)

        assert verdict["publishable"] is False
        assert verdict["reasonCode"] == "NOT_APPROVED"


class TestFailurePaths:
    def test_unknown_run_id_is_not_publishable(self, db_path):
        verdict = evaluate_publication("RUN-NOT-EXIST", db_path=db_path)

        assert verdict["publishable"] is False
        assert verdict["reasonCode"] == "NOT_IN_LEDGER"
        assert verdict["report"] is None

    def test_empty_run_id_is_not_publishable(self, db_path):
        verdict = evaluate_publication("", db_path=db_path)

        assert verdict["publishable"] is False
        assert verdict["reasonCode"] == "NOT_IN_LEDGER"

    def test_validation_not_passed_blocks_even_when_approved_flag_set(self, db_path):
        """數值檢核沒過的話，就算欄位上寫著 approved 也不放行——且理由要指向數值，
        不能回報成「未核可」，否則承辦人會去按核可而不是去訂正來源。"""
        run_id = _seed(
            db_path, validation_status="blocked",
            human_decision="approved", approved_at="2026-08-30T10:00:00+08:00",
        )

        verdict = evaluate_publication(run_id, db_path=db_path)

        assert verdict["publishable"] is False
        assert verdict["reasonCode"] == "VALIDATION_NOT_PASSED"

    def test_publication_blocked_flag_denies(self, db_path):
        run_id = _seed(
            db_path, publication_blocked=True,
            human_decision="approved", approved_at="2026-08-30T10:00:00+08:00",
        )

        verdict = evaluate_publication(run_id, db_path=db_path)

        assert verdict["publishable"] is False
        assert verdict["reasonCode"] == "PUBLICATION_BLOCKED"

    def test_rejected_report_is_not_publishable(self, db_path):
        run_id = _seed(db_path, human_decision="rejected")

        assert evaluate_publication(run_id, db_path=db_path)["reasonCode"] == "NOT_APPROVED"

    def test_changes_requested_report_is_not_publishable(self, db_path):
        run_id = _seed(db_path, human_decision="changes_requested")

        assert evaluate_publication(run_id, db_path=db_path)["reasonCode"] == "NOT_APPROVED"


class TestAssertPublishable:
    def test_assert_raises_with_reason_code(self, db_path):
        run_id = _seed(db_path)

        with pytest.raises(PublicationDenied) as excinfo:
            assert_publishable(run_id, db_path=db_path)

        assert excinfo.value.reason_code == "NOT_APPROVED"
        assert "人工核可" in excinfo.value.message

    def test_assert_returns_verdict_when_allowed(self, db_path):
        run_id = _seed(db_path)
        report_store.approve_report(
            run_id, actor="reviewer1", content=DRAFT, db_path=db_path,
        )

        assert assert_publishable(run_id, db_path=db_path)["publishable"] is True


class TestNoBypass:
    def test_approve_report_still_refuses_blocked_report(self, db_path):
        """發布閘不是唯一防線：核可那一步本身也擋（階段 5 既有行為，這裡釘住不退化）。"""
        run_id = _seed(db_path, validation_status="blocked", publication_blocked=True)

        with pytest.raises(ValueError, match="publication is blocked"):
            report_store.approve_report(run_id, actor="reviewer1", db_path=db_path)

        assert evaluate_publication(run_id, db_path=db_path)["publishable"] is False

    def test_approved_report_is_frozen_against_rewriting_validation_status(self, db_path):
        """核可後不得回頭改寫檢核結果（否則可以先核可再把 blocked 洗成 passed）。"""
        run_id = _seed(db_path)
        report_store.approve_report(
            run_id, actor="reviewer1", content=DRAFT, db_path=db_path,
        )

        with pytest.raises(ValueError, match="immutable"):
            report_store.upsert_report(
                run_id, validation_status="blocked", db_path=db_path,
            )


class TestContentBinding:
    """code review H-01：核可的是「一份內容」，不是「一個 run_id」。

    最嚴重的一條——原本發布閘只查 run_id 對應的欄位，真正送去 render 的 Markdown
    是另一個由 request body 提供的字串，兩者從未比對。一份已核可的 run_id 因此
    等於一張通行證，可以搭配任意內容產出正式格式公文。
    """

    def test_approval_without_content_is_not_publishable(self, db_path):
        """沒綁內容的核可＝無法證明發出去的是被核可的東西，一律不放行。"""
        run_id = _seed(db_path)
        report_store.approve_report(run_id, actor="reviewer1", db_path=db_path)

        verdict = evaluate_publication(run_id, db_path=db_path)

        assert verdict["publishable"] is False
        assert verdict["reasonCode"] == "NO_APPROVED_ARTIFACT"

    def test_approval_stores_immutable_artifact_and_binds_sha(self, db_path):
        run_id = _seed(db_path)
        result = report_store.approve_report(
            run_id, actor="reviewer1", content=DRAFT, db_path=db_path,
        )

        artifact = approved_artifacts.get_artifact(run_id, db_path=db_path)
        assert artifact["content"] == DRAFT
        assert artifact["version"] == 1
        assert artifact["contentSha256"] == result["contentSha256"]

        verdict = evaluate_publication(run_id, db_path=db_path)
        assert verdict["contentSha256"] == artifact["contentSha256"]
        assert verdict["approvedVersion"] == 1

    def test_different_content_has_different_sha(self, db_path):
        """通行證問題的根：兩份不同內容不可以算出同一個指紋。"""
        assert (approved_artifacts.content_sha256(DRAFT)
                != approved_artifacts.content_sha256(OTHER))

    def test_crlf_normalisation_keeps_sha_stable(self, db_path):
        """換行差異不該被當成「內容被改過」——前端送 CRLF 是常態。"""
        assert (approved_artifacts.content_sha256(DRAFT.replace("\n", "\r\n"))
                == approved_artifacts.content_sha256(DRAFT))

    def test_tampered_artifact_is_refused(self, db_path):
        """有人直接改資料庫裡的內容 → 就地重算 SHA 對不上 → 拒絕發布。"""
        run_id = _seed(db_path)
        report_store.approve_report(
            run_id, actor="reviewer1", content=DRAFT, db_path=db_path,
        )
        with db.connect(db_path) as conn:
            db.init_report_ledger_schema(conn)
            # P1-H 之後 approved_artifacts 有 append-only trigger，要先拔掉才改得動。
            # 這正是我們要模擬的對手：有 DB 權限的人。第一層擋不住他，
            # 第二層（就地重算 SHA）才是真正的防線。
            conn.execute("DROP TRIGGER approved_artifacts_no_update")
            conn.execute(
                "UPDATE approved_artifacts SET content = ? WHERE run_id = ?",
                (OTHER, run_id),
            )
            conn.commit()

        verdict = evaluate_publication(run_id, db_path=db_path)

        assert verdict["publishable"] is False
        assert verdict["reasonCode"] == "ARTIFACT_CORRUPT"

    def test_missing_artifact_row_is_refused(self, db_path):
        """帳本說有核可產物、產物表卻查不到 → 不放行，也不當成「沒核可」。"""
        run_id = _seed(db_path)
        report_store.approve_report(
            run_id, actor="reviewer1", content=DRAFT, db_path=db_path,
        )
        with db.connect(db_path) as conn:
            db.init_report_ledger_schema(conn)
            conn.execute("DROP TRIGGER approved_artifacts_no_delete")
            conn.execute("DELETE FROM approved_artifacts WHERE run_id = ?", (run_id,))
            conn.commit()

        assert evaluate_publication(run_id, db_path=db_path)["reasonCode"] == "ARTIFACT_MISSING"

    def test_empty_content_is_rejected_at_approval(self, db_path):
        run_id = _seed(db_path)

        with pytest.raises(approved_artifacts.ArtifactError):
            report_store.approve_report(
                run_id, actor="reviewer1", content="   \n  ", db_path=db_path,
            )


class TestUnknownIsNotSafe:
    """code review H-06：「不知道」不可以被降級成「安全」。"""

    def _approve(self, db_path, run_id):
        report_store.approve_report(
            run_id, actor="reviewer1", content=DRAFT, db_path=db_path,
        )

    def test_null_publication_blocked_is_refused(self, db_path):
        """舊資料或寫入中斷會留下 NULL。原本 `int(x or 0)` 把它讀成 0＝未阻擋。"""
        run_id = _seed(db_path)
        self._approve(db_path, run_id)
        with db.connect(db_path) as conn:
            db.init_report_ledger_schema(conn)
            conn.execute(
                "UPDATE reports SET publication_blocked = NULL WHERE run_id = ?", (run_id,)
            )
            conn.commit()

        verdict = evaluate_publication(run_id, db_path=db_path)

        assert verdict["publishable"] is False
        assert verdict["reasonCode"] == "BLOCK_FLAG_UNKNOWN"
        assert "空值" in verdict["message"]

    def test_non_integer_publication_blocked_is_refused(self, db_path):
        run_id = _seed(db_path)
        self._approve(db_path, run_id)
        with db.connect(db_path) as conn:
            db.init_report_ledger_schema(conn)
            conn.execute(
                "UPDATE reports SET publication_blocked = 'maybe' WHERE run_id = ?", (run_id,)
            )
            conn.commit()

        assert evaluate_publication(run_id, db_path=db_path)["reasonCode"] == "BLOCK_FLAG_UNKNOWN"

    def test_string_zero_publication_blocked_is_accepted(self, db_path):
        """SQLite 型別寬鬆，'0' 是明確的「沒被擋」，不該誤判成未知。"""
        run_id = _seed(db_path)
        self._approve(db_path, run_id)
        with db.connect(db_path) as conn:
            db.init_report_ledger_schema(conn)
            conn.execute(
                "UPDATE reports SET publication_blocked = '0' WHERE run_id = ?", (run_id,)
            )
            conn.commit()

        assert evaluate_publication(run_id, db_path=db_path)["publishable"] is True

    @pytest.mark.parametrize("value", ["   ", "\t", "昨天下午", "2026-13-45", "not-a-time"])
    def test_unparsable_approved_at_is_refused(self, db_path, value):
        """有值 ≠ 是合法時間。純空白尤其危險：`not row.get(...)` 判不出來。"""
        run_id = _seed(db_path)
        self._approve(db_path, run_id)
        with db.connect(db_path) as conn:
            db.init_report_ledger_schema(conn)
            conn.execute(
                "UPDATE reports SET approved_at = ? WHERE run_id = ?", (value, run_id)
            )
            conn.commit()

        assert evaluate_publication(run_id, db_path=db_path)["publishable"] is False

    def test_blank_approved_at_reports_not_approved_not_data_error(self, db_path):
        """空白要講「尚未核可」，不能講「格式錯誤」——後者會叫人去找管理員。"""
        run_id = _seed(db_path)
        self._approve(db_path, run_id)
        with db.connect(db_path) as conn:
            db.init_report_ledger_schema(conn)
            conn.execute("UPDATE reports SET approved_at = '   ' WHERE run_id = ?", (run_id,))
            conn.commit()

        assert evaluate_publication(run_id, db_path=db_path)["reasonCode"] == "NOT_APPROVED"

    def test_malformed_approved_at_reports_data_error(self, db_path):
        run_id = _seed(db_path)
        self._approve(db_path, run_id)
        with db.connect(db_path) as conn:
            db.init_report_ledger_schema(conn)
            conn.execute("UPDATE reports SET approved_at = '昨天' WHERE run_id = ?", (run_id,))
            conn.commit()

        assert evaluate_publication(run_id, db_path=db_path)["reasonCode"] == "INVALID_APPROVED_AT"
