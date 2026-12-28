"""階段 6 端到端（真實 HTTP + Next server + Python 子程序）：
人工核可、發布權限與稽核鏈。

驗的是「守門有沒有真的裝在正式入口上」，不是單元層的規則本身——規則本身由
`dashboard/__tests__/reviewGuards.test.js` 與 `tests/unit/test_publication_gate.py` 守。

共用 `test_dashboard_hitl_api` 的伺服器起停與 session 建立 helper，避免第二套 fixture
與它漂移（那會讓兩邊的環境變數設定悄悄長歪）。
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from tests.integration.test_dashboard_hitl_api import (  # noqa: F401 — fixture 需被 pytest 看到
    _create_session,
    SESSION_DRAFT_BODY,
    _dashboard_server,
    _make_token,
    _request_json,
    TEST_JWT_SIGNING_KEY,
    dashboard_build,
)

SECRET = TEST_JWT_SIGNING_KEY


def _read_audit_ledger(tmp_path) -> list:
    """讀這次測試的稽核帳本。

    ⚠ 階段 7 P0-D 把帳本從 JSON 改成 sqlite append-only table；`AUDIT_LEDGER_STORE_PATH`
    指到 `<tmp>/audit-ledger.json` 時，實際落盤的是同目錄的 `audit-ledger.sqlite`
    （見 `audit_ledger.get_ledger_db_path`）。這裡直接開那個檔，**不呼叫
    `audit_ledger.read_ledger()`**——它讀的是「本測試行程」的環境變數，而 env 只設在
    dashboard server 子行程上，會打到開發機的正式帳本。
    """
    path = tmp_path / "audit-ledger.sqlite"
    if not path.exists():
        return []
    conn = sqlite3.connect(str(path))
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT seq, recorded_at, event, prev_hash, entry_hash "
            "FROM audit_ledger ORDER BY seq"
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "seq": int(row["seq"]),
            "recorded_at": row["recorded_at"],
            "event": json.loads(row["event"]),
            "prev_hash": row["prev_hash"],
            "entry_hash": row["entry_hash"],
        }
        for row in rows
    ]


def _ledger_events(tmp_path, event_class: str, run_id: str | None = None) -> list:
    out = []
    for entry in _read_audit_ledger(tmp_path):
        event = entry.get("event") or {}
        if event.get("event_class") != event_class:
            continue
        if run_id and event.get("runId") != run_id:
            continue
        out.append(event)
    return out


class TestAuthorizedAndUnauthorizedApproval:
    def test_approval_records_actor_role_reason_and_status_transition(
        self, tmp_path, dashboard_build,
    ):
        """授權核可：留下操作者、角色、時間、run_id、前後狀態、理由（要求 4）。"""
        token = _make_token(SECRET, "reviewer", "reviewer-9", "reviewer9")

        with _dashboard_server(tmp_path, SECRET) as base_url:
            created = _create_session(base_url, token, "RUN-STAGE6-APPROVE", tmp_path=tmp_path)

            reviewed = _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {
                    "sessionId": created["session"]["id"],
                    "decision": "approved",
                    "notes": "已逐項核對災情看板來源列",
                },
                token=token,
            )
            assert reviewed["success"] is True

            approvals = _ledger_events(tmp_path, "final_approval", "RUN-STAGE6-APPROVE")
            assert len(approvals) == 1
            event = approvals[0]
            assert event["decision"] == "approved"
            assert event["actor"] == "reviewer-9"
            assert event["actorRole"] == "reviewer"
            assert event["reason"] == "已逐項核對災情看板來源列"
            assert event["beforeStatus"] and event["afterStatus"]

            # 帳本仍須驗得過章（append-only hash chain 未被破壞）
            verify = _request_json("GET", f"{base_url}/api/audit-ledger-verify", token=token)
            assert verify["status"] == "OK"

    def test_unauthorized_roles_cannot_approve(self, tmp_path, dashboard_build):
        """未授權核可：editor 與未登入都不得送決策，且不得留下任何核可事件。"""
        editor_token = _make_token(SECRET, "editor", "editor-9", "editor9")

        with _dashboard_server(tmp_path, SECRET) as base_url:
            created = _create_session(
                base_url, editor_token, "RUN-STAGE6-FORBIDDEN", tmp_path=tmp_path,
            )
            payload = {
                "sessionId": created["session"]["id"],
                "decision": "approved",
                "notes": "editor 不該能核可",
            }

            with pytest.raises(RuntimeError, match="403"):
                _request_json("POST", f"{base_url}/api/hitl/review", payload, token=editor_token)
            with pytest.raises(RuntimeError, match="401"):
                _request_json("POST", f"{base_url}/api/hitl/review", payload)

            assert _ledger_events(tmp_path, "final_approval", "RUN-STAGE6-FORBIDDEN") == []

    def test_approval_is_blocked_without_numeric_validation(self, tmp_path, dashboard_build):
        """缺數值檢核紀錄一律不得核准（fail-closed，不是 fail-open）。"""
        token = _make_token(SECRET, "reviewer", "reviewer-9", "reviewer9")

        with _dashboard_server(tmp_path, SECRET) as base_url:
            created = _create_session(
                base_url, token, "RUN-STAGE6-NONUMERIC",
                tmp_path=tmp_path, numeric_validation=None,
            )

            with pytest.raises(RuntimeError, match="409"):
                _request_json(
                    "POST",
                    f"{base_url}/api/hitl/review",
                    {"sessionId": created["session"]["id"], "decision": "approved",
                     "notes": "應被擋"},
                    token=token,
                )
            assert _ledger_events(tmp_path, "final_approval", "RUN-STAGE6-NONUMERIC") == []


class TestRejectAndRequestChanges:
    def test_changes_requested_requires_a_reason(self, tmp_path, dashboard_build):
        """要求修正必須寫明要改什麼，否則承辦人收到一張沒有指示的退件。"""
        token = _make_token(SECRET, "reviewer", "reviewer-9", "reviewer9")

        with _dashboard_server(tmp_path, SECRET) as base_url:
            created = _create_session(base_url, token, "RUN-STAGE6-CHANGES", tmp_path=tmp_path)

            with pytest.raises(RuntimeError, match="400"):
                _request_json(
                    "POST",
                    f"{base_url}/api/hitl/review",
                    {"sessionId": created["session"]["id"], "decision": "changes_requested"},
                    token=token,
                )

            reviewed = _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {
                    "sessionId": created["session"]["id"],
                    "decision": "changes_requested",
                    "notes": "第捌章收容人數與看板不符，請訂正來源後重新產報",
                },
                token=token,
            )
            assert reviewed["success"] is True
            assert reviewed["lastResumeSummary"]["humanDecision"] == "changes_requested"

            events = _ledger_events(tmp_path, "final_approval", "RUN-STAGE6-CHANGES")
            assert [event["decision"] for event in events] == ["changes_requested"]

    def test_human_modification_is_refused(self, tmp_path, dashboard_build):
        """階段 5 起承辦人不得直接改草稿內容（會使報告座標與來源快照失效）。"""
        token = _make_token(SECRET, "reviewer", "reviewer-9", "reviewer9")

        with _dashboard_server(tmp_path, SECRET) as base_url:
            created = _create_session(base_url, token, "RUN-STAGE6-MODIFY", tmp_path=tmp_path)

            with pytest.raises(RuntimeError, match="409"):
                _request_json(
                    "POST",
                    f"{base_url}/api/hitl/review",
                    {
                        "sessionId": created["session"]["id"],
                        "decision": "modified",
                        "modifiedReport": "承辦人改過的內容",
                        "notes": "手動補數字",
                    },
                    token=token,
                )


class TestNoBypassOfHumanReview:
    def test_workflow_resume_endpoint_cannot_bypass_review_guards(
        self, tmp_path, dashboard_build,
    ):
        """/api/workflow/resume 不再是核可守門的旁路。

        這個端點原本能用同樣的 reviewer 權限送 approved，卻跳過數值檢核守門、
        不寫審核紀錄、不留稽核 log，而且零測試覆蓋。
        """
        token = _make_token(SECRET, "reviewer", "reviewer-9", "reviewer9")

        with _dashboard_server(tmp_path, SECRET) as base_url:
            created = _create_session(
                base_url, token, "RUN-STAGE6-BYPASS",
                tmp_path=tmp_path, numeric_validation=None,
            )
            thread_id = created["workflowRuntime"]["threadId"]
            session_id = created["session"]["id"]

            # ① 不帶 sessionId 直接 resume → 擋（沒有案件就無從守門與留紀錄）
            with pytest.raises(RuntimeError, match="400"):
                _request_json(
                    "POST", f"{base_url}/api/workflow/resume",
                    {"threadId": thread_id, "decision": "approved"}, token=token,
                )

            # ② 帶了 sessionId，但數值檢核紀錄缺席 → 與 review.js 同樣 409
            with pytest.raises(RuntimeError, match="409"):
                _request_json(
                    "POST", f"{base_url}/api/workflow/resume",
                    {"threadId": thread_id, "sessionId": session_id, "decision": "approved"},
                    token=token,
                )

            # ③ 沒有任何一筆核可事件被寫進帳本
            assert _ledger_events(tmp_path, "final_approval", "RUN-STAGE6-BYPASS") == []

            # ④ 案件仍停在待審，工作流沒有被推進
            lookup = _request_json(
                "GET", f"{base_url}/api/hitl/sessions?id={session_id}", token=token,
            )
            assert lookup["session"]["status"] == "pending"
            assert lookup["session"]["workflowRuntime"]["status"] == "interrupted"

    def test_workflow_resume_endpoint_records_audit_when_allowed(
        self, tmp_path, dashboard_build,
    ):
        """守門通過時，這個端點也必須留下審核紀錄與稽核事件。"""
        token = _make_token(SECRET, "admin", "admin-9", "admin9")

        with _dashboard_server(tmp_path, SECRET) as base_url:
            created = _create_session(base_url, token, "RUN-STAGE6-RESUME-OK", tmp_path=tmp_path)

            result = _request_json(
                "POST",
                f"{base_url}/api/workflow/resume",
                {
                    "threadId": created["workflowRuntime"]["threadId"],
                    "sessionId": created["session"]["id"],
                    "decision": "approved",
                    "notes": "管理員核可",
                },
                token=token,
            )
            assert result["success"] is True

            # 決策寫進 session（原本這個端點完全不寫，歷史查不到誰審的）
            lookup = _request_json(
                "GET", f"{base_url}/api/hitl/sessions?id={created['session']['id']}", token=token,
            )
            assert lookup["session"]["review"]["decision"] == "approved"
            assert lookup["session"]["review"]["reviewedBy"]["role"] == "admin"

            events = _ledger_events(tmp_path, "final_approval", "RUN-STAGE6-RESUME-OK")
            assert len(events) == 1
            assert events[0]["actorRole"] == "admin"
            assert events[0]["reason"] == "管理員核可"


class TestTerminalStateProtection:
    def test_completed_thread_cannot_be_resumed_from_either_entry_point(
        self, tmp_path, dashboard_build,
    ):
        """重複核可／completed 保護：兩個入口都不得再送決策，帳本也只留一筆核可。"""
        token = _make_token(SECRET, "admin", "admin-9", "admin9")

        with _dashboard_server(tmp_path, SECRET) as base_url:
            created = _create_session(base_url, token, "RUN-STAGE6-TERMINAL", tmp_path=tmp_path)
            thread_id = created["workflowRuntime"]["threadId"]
            session_id = created["session"]["id"]

            approved = _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {"sessionId": session_id, "decision": "approved", "notes": "第一次核可"},
                token=token,
            )
            assert approved["workflowRuntime"]["status"] == "completed"

            for endpoint, payload in (
                ("/api/hitl/review",
                 {"sessionId": session_id, "decision": "approved", "notes": "重複核可"}),
                ("/api/workflow/resume",
                 {"threadId": thread_id, "sessionId": session_id,
                  "decision": "approved", "notes": "重複核可"}),
            ):
                with pytest.raises(RuntimeError, match="409"):
                    _request_json("POST", f"{base_url}{endpoint}", payload, token=token)

            assert len(_ledger_events(tmp_path, "final_approval", "RUN-STAGE6-TERMINAL")) == 1


# `_create_session` 建立的草稿正文；核可時綁定的就是這一份，發布時也只能是這一份。
# 由 test_dashboard_hitl_api 單一來源提供（補登 manifest 用的也是它）。
APPROVED_DRAFT_BODY = SESSION_DRAFT_BODY


class TestPublicationGate:
    def test_docx_publication_requires_prior_human_approval(self, tmp_path, dashboard_build):
        """正式格式 DOCX 匯出必須先經人工核可（要求 2／7）。"""
        token = _make_token(SECRET, "reviewer", "reviewer-9", "reviewer9")
        editor_token = _make_token(SECRET, "editor", "editor-9", "editor9")

        with _dashboard_server(tmp_path, SECRET) as base_url:
            created = _create_session(base_url, token, "RUN-STAGE6-DOCX", tmp_path=tmp_path)
            docx_body = {
                "md": APPROVED_DRAFT_BODY,
                "workflowRunId": "RUN-STAGE6-DOCX",
            }

            # ① editor 沒有發布權限（原本 canCreateHitlSession 讓它過得去）
            with pytest.raises(RuntimeError, match="403"):
                _request_json(
                    "POST", f"{base_url}/api/report-docx", docx_body, token=editor_token,
                )

            # ② 尚未核可 → 409，且沒有發布事件
            with pytest.raises(RuntimeError, match="409"):
                _request_json("POST", f"{base_url}/api/report-docx", docx_body, token=token)
            assert _ledger_events(tmp_path, "publication", "RUN-STAGE6-DOCX") == []

            # ③ 沒有 runId 的內容一律不得輸出正式格式
            with pytest.raises(RuntimeError, match="400"):
                _request_json(
                    "POST", f"{base_url}/api/report-docx",
                    {"md": "# 隨手貼上的內容"}, token=token,
                )

            # ④ 核可之後才放行，並留下發布稽核事件
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {"sessionId": created["session"]["id"], "decision": "approved", "notes": "核可"},
                token=token,
            )
            published = _request_json(
                "POST", f"{base_url}/api/report-docx", docx_body, token=token,
            )
            assert published["ok"] is True
            assert published["docxPath"]
            # H-05：交付要憑證，不再把伺服器路徑丟回去當下載參數。
            assert published["downloadToken"]
            # H-01：回應要能證明「發的是哪一版內容」。
            assert published["contentSha256"]
            assert published["approvedVersion"] == 1

            publications = _ledger_events(tmp_path, "publication", "RUN-STAGE6-DOCX")
            assert len(publications) == 1
            assert publications[0]["actor"] == "reviewer9"
            assert publications[0]["actorRole"] == "reviewer"
            # 稽核事件要記內容指紋與檔案指紋，事後才能證明拿到的檔就是當時發的。
            assert publications[0]["contentSha256"] == published["contentSha256"]
            assert publications[0]["artifactPath"]
            assert publications[0]["artifactSha256"]

    def test_approved_run_cannot_publish_a_different_document(self, tmp_path, dashboard_build):
        """code review H-01：已核可的 run 不是「任意內容的通行證」。

        這是整份 review 裡最嚴重的一條，而且**階段 6 自己的整合測試原本正好把它
        測成預期行為**——核可的是「待人工審核草稿」，發布時送的是另一份
        「無災情」的 Markdown，卻斷言 `ok is True`。等於用測試把漏洞釘住。

        現在：核可綁定一份不可變內容，發布只 render 那一份；送別的內容一律 409。
        """
        token = _make_token(SECRET, "reviewer", "reviewer-9", "reviewer9")

        with _dashboard_server(tmp_path, SECRET) as base_url:
            created = _create_session(base_url, token, "RUN-STAGE6-SWAP", tmp_path=tmp_path)
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {"sessionId": created["session"]["id"], "decision": "approved", "notes": "核可"},
                token=token,
            )

            # 用已核可的 run_id 搭配**完全不同的內容**——必須被擋，
            # 而且理由要精確是「內容與核可版本不符」，不能是碰巧的其他 409。
            with pytest.raises(RuntimeError, match="409") as excinfo:
                _request_json(
                    "POST", f"{base_url}/api/report-docx",
                    {
                        "md": "# 處置報告\n\n壹、災情簡要\n本轄無災情，人車均未出動。",
                        "workflowRunId": "RUN-STAGE6-SWAP",
                    },
                    token=token,
                )
            assert "CONTENT_MISMATCH" in str(excinfo.value)
            # 被擋下就不能留下發布紀錄（否則帳本會說「發過了」）。
            assert _ledger_events(tmp_path, "publication", "RUN-STAGE6-SWAP") == []

            # 送核可過的那一份才放行。
            published = _request_json(
                "POST", f"{base_url}/api/report-docx",
                {"md": APPROVED_DRAFT_BODY, "workflowRunId": "RUN-STAGE6-SWAP"},
                token=token,
            )
            assert published["ok"] is True
            assert len(_ledger_events(tmp_path, "publication", "RUN-STAGE6-SWAP")) == 1

    def test_resume_entrypoint_approval_also_satisfies_the_publication_gate(
        self, tmp_path, dashboard_build,
    ):
        """code review H-02：兩個入口核可出來的結果必須等價。

        原本從 `/api/workflow/resume` 核可，`reports.approved_at` 永遠是 NULL，
        所以那筆「最終核可」過不了發布閘——session 說已核可、DB 說沒有。
        """
        token = _make_token(SECRET, "reviewer", "reviewer-9", "reviewer9")

        with _dashboard_server(tmp_path, SECRET) as base_url:
            created = _create_session(base_url, token, "RUN-STAGE6-RESUME-PUB", tmp_path=tmp_path)
            thread_id = created["workflowRuntime"]["threadId"]

            _request_json(
                "POST",
                f"{base_url}/api/workflow/resume",
                {
                    "sessionId": created["session"]["id"],
                    "threadId": thread_id,
                    "decision": "approved",
                    "notes": "由 resume 入口核可",
                },
                token=token,
            )

            published = _request_json(
                "POST", f"{base_url}/api/report-docx",
                {"md": APPROVED_DRAFT_BODY, "workflowRunId": "RUN-STAGE6-RESUME-PUB"},
                token=token,
            )
            assert published["ok"] is True
            assert published["contentSha256"]

    def test_download_requires_the_issued_token(self, tmp_path, dashboard_build):
        """code review H-05：交付端點不再接受任意伺服器路徑。"""
        import urllib.parse
        import urllib.request
        import hashlib
        import io
        import zipfile

        token = _make_token(SECRET, "reviewer", "reviewer-9", "reviewer9")

        with _dashboard_server(tmp_path, SECRET) as base_url:
            created = _create_session(base_url, token, "RUN-STAGE6-DL", tmp_path=tmp_path)
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {"sessionId": created["session"]["id"], "decision": "approved", "notes": "核可"},
                token=token,
            )
            published = _request_json(
                "POST", f"{base_url}/api/report-docx",
                {"md": APPROVED_DRAFT_BODY, "workflowRunId": "RUN-STAGE6-DL"},
                token=token,
            )

            # Exercise the actual delivery, not only the rejected legacy path.
            request = urllib.request.Request(
                f"{base_url}/api/board/download?token={urllib.parse.quote(published['downloadToken'])}",
                headers={"Authorization": f"Bearer {token}"},
            )
            with urllib.request.urlopen(request, timeout=15) as response:
                artifact = response.read()
                assert "attachment" in response.headers["Content-Disposition"]
            with zipfile.ZipFile(io.BytesIO(artifact)) as document:
                assert "word/document.xml" in document.namelist()
            event = _ledger_events(tmp_path, "publication", "RUN-STAGE6-DL")[-1]
            assert hashlib.sha256(artifact).hexdigest() == event["artifactSha256"]

            # 直接給路徑（舊的越權讀取方式）→ 400
            path_query = urllib.parse.quote(published["docxPath"])
            with pytest.raises(RuntimeError, match="400"):
                _request_json(
                    "GET", f"{base_url}/api/board/download?path={path_query}",
                    None, token=token,
                )
