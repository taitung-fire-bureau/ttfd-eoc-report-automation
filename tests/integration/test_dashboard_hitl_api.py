import base64
import hashlib
import hmac
import json
import os
import platform
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = ROOT / "dashboard"

# 測試用 JWT 簽章金鑰：每次執行隨機產生，原始碼不留任何寫死的金鑰。
# 伺服器（env JWT_SECRET）與測試簽發 token 共用同一個值。
TEST_JWT_SIGNING_KEY = secrets.token_urlsafe(32)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _jwt_token(payload: dict, secret: str) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    header_segment = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_segment = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_segment}.{payload_segment}".encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_segment}.{payload_segment}.{_b64url(signature)}"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_for_server(process: subprocess.Popen, base_url: str, timeout: float = 45.0) -> None:
    started = time.time()
    while time.time() - started < timeout:
        if process.poll() is not None:
            output = process.stdout.read() if process.stdout else ""
            raise RuntimeError(f"Next server exited early:\n{output}")
        try:
            req = urllib.request.Request(f"{base_url}/api/auth/me")
            with urllib.request.urlopen(req, timeout=2) as resp:
                # /api/auth/me 未登入現回 200（whoami 語意）；200/401 皆代表 server 已就緒
                if resp.status in (200, 401):
                    return
        except urllib.error.HTTPError as exc:
            if exc.code in (200, 401):
                return
        except Exception:
            time.sleep(0.5)
            continue
        time.sleep(0.5)
    raise TimeoutError("Next server did not start in time")


def _request_json(method: str, url: str, payload: dict | None = None, token: str | None = None) -> dict:
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {url} failed with {exc.code}: {detail}") from exc


def _dashboard_source_fingerprint() -> str:
    """dashboard 原始碼的指紋：只要有一個檔案變了，指紋就變。

    code review M-04：原本的 fixture 只看 `.next/BUILD_ID` 存不存在，存在就重用，
    **完全不管那個 build 是從哪一版原始碼建出來的**。結果是改完 dashboard 直接跑
    整合測試，測到的是舊 bundle——這正是階段 5 的 fail-closed 守門一直沒有在 HTTP
    層被真正驗到的原因（技術文件裡的人工提醒解決不了這件事，因為它不會失敗，
    只會靜靜地測錯東西）。

    改成把指紋寫進 build 目錄；不符就重建。指紋只涵蓋會被打包進 server bundle 的
    來源（pages / lib / components / features / schemas / package.json），
    不含 `.next` 自身與測試檔。
    """
    digest = hashlib.sha256()
    roots = ["pages", "lib", "components", "features", "schemas"]
    files: list[Path] = []
    for root in roots:
        base = DASHBOARD / root
        if base.exists():
            files.extend(sorted(base.rglob("*.js")) + sorted(base.rglob("*.jsx")))
    package_json = DASHBOARD / "package.json"
    if package_json.exists():
        files.append(package_json)
    for file in sorted(files):
        digest.update(str(file.relative_to(DASHBOARD)).replace("\\", "/").encode("utf-8"))
        digest.update(file.read_bytes())
    return digest.hexdigest()


@pytest.fixture(scope="module")
def dashboard_build():
    # 已有 build 且**指紋相符**才重用（CI e2e job 會先 build；本機亦避免重複建置）。
    fingerprint = _dashboard_source_fingerprint()
    stamp_path = DASHBOARD / ".next" / "SOURCE_FINGERPRINT"
    if (DASHBOARD / ".next" / "BUILD_ID").exists():
        try:
            if stamp_path.read_text(encoding="utf-8").strip() == fingerprint:
                return True
        except OSError:
            pass  # 沒有指紋檔＝來路不明的舊 build，重建。
    env = os.environ.copy()
    env["JWT_SECRET"] = TEST_JWT_SIGNING_KEY
    env["PYTHON"] = sys.executable  # 跨平台：用執行測試的 python（含 backend 依賴）
    # 跨平台 build：Windows 經 cmd 跑 rebuild:safe（含 clean）；其他平台直接 next build
    build_cmd = (
        ["cmd", "/c", "npm", "run", "rebuild:safe"]
        if platform.system() == "Windows"
        else ["npm", "run", "build"]
    )
    try:
        subprocess.run(
            build_cmd,
            cwd=str(DASHBOARD),
            env=env,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.CalledProcessError:
        # 建置失敗但已有可用 build（如 Windows .next 鎖）→ 沿用既有 build
        if not (DASHBOARD / ".next" / "BUILD_ID").exists():
            raise
        # 沿用的 build 與現在的原始碼不一定相符，所以**不寫指紋**——
        # 下次仍會嘗試重建，不會把「建不起來」默默變成「永遠用舊的」。
        return True
    stamp_path.write_text(fingerprint, encoding="utf-8")
    return True


@contextmanager
def _dashboard_server(tmp_path, secret: str):
    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"

    env = os.environ.copy()
    env["JWT_SECRET"] = secret
    env["LANGGRAPH_CHECKPOINTER"] = "sqlite"
    env["LANGGRAPH_SQLITE_PATH"] = str(tmp_path / "langgraph.sqlite")
    env["WORKFLOW_RUNTIME_STORE_PATH"] = str(tmp_path / "workflow-runs.json")
    env["HITL_SESSION_PATH"] = str(tmp_path / "hitl-sessions.json")
    # 階段 6：報告帳本與稽核帳本一併導向 tmp。核准會經 `approve_numeric_report.py`
    # 查 DB，發布會寫稽核帳本——不導開的話測試會去動開發機的 `data/eoc.sqlite`。
    env["EOC_SQLITE_PATH"] = str(tmp_path / "eoc.sqlite")
    env["AUDIT_LEDGER_STORE_PATH"] = str(tmp_path / "audit-ledger.json")
    env["PYTHON"] = sys.executable

    process = subprocess.Popen(
        [
            "node",
            str(DASHBOARD / "node_modules" / "next" / "dist" / "bin" / "next"),
            "start",
            "-p",
            str(port),
        ],
        cwd=str(DASHBOARD),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    try:
        _wait_for_server(process, base_url)
        yield base_url
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


#: 一份「數值檢核已通過」的結果。真實 session 由 `run_pipeline` 建立時一定帶著它；
#: 階段 5 起 `review.js` 是 fail-closed——缺這個欄位一律不得核准。
_PASSING_NUMERIC_VALIDATION = {
    "status": "passed",
    "validationStatus": "passed",
    "publicationAllowed": True,
    "summary": {"checked": 3, "unverified": 0, "failed": 0, "warnings": 0},
}


# `_create_session` 送出的草稿正文。補登 manifest 與核可時比對的都是這一份，
# 兩邊只能有一個來源——寫死兩次的話，改了其中一個就會變成「守門沒跑」而測試照樣綠。
SESSION_DRAFT_BODY = "待人工審核草稿"


def _seed_ledger_report(tmp_path, run_id: str, *, passed: bool = True) -> None:
    """在報告帳本補上這一報，並補登這一報的草稿 manifest。

    核准時 `review.js` 會呼叫 `approve_numeric_report.py` 直接查 DB
    （不只信 session JSON），帳本沒有這一列就會被擋下。整合測試的 session 是
    直接 POST 建的、沒跑過 `run_pipeline`，所以要自己補這一列。

    ⚠ 階段 7 的 P0-A 之後**還要補草稿 manifest**：核可時提交的正文必須雜湊命中
    伺服器端某一版草稿，否則 `DraftMismatch`。這裡補的是「pipeline 產過這份草稿」
    這個事實，**不是**放寬守門——正文與 `_create_session` 送出的那一份完全相同，
    測試要驗的其他守門（角色、terminal state、發布閘）才跑得到。
    送不同正文仍會被擋，見 `TestPublicationGate` 的換文測試。
    """
    from backend.services import draft_manifest, report_store

    db_path = tmp_path / "eoc.sqlite"
    report_store.upsert_report(
        run_id,
        event="整合測試事件",
        event_key="整合測試事件",
        report_seq=1,
        status="awaiting_review",
        validation_status="passed" if passed else "blocked",
        publication_blocked=not passed,
        db_path=db_path,
    )
    draft_manifest.record_draft(
        run_id,
        SESSION_DRAFT_BODY,
        report_seq=1,
        event="整合測試事件",
        db_path=db_path,
    )


def _create_session(
    base_url: str,
    token: str,
    run_id: str,
    *,
    tmp_path=None,
    numeric_validation: dict | None = _PASSING_NUMERIC_VALIDATION,
    auto_start_workflow: bool = True,
) -> dict:
    logic_check: dict = {"requiresHumanReview": True}
    if numeric_validation is not None:
        logic_check["numericValidation"] = numeric_validation
    if tmp_path is not None:
        _seed_ledger_report(tmp_path, run_id)
    created = _request_json(
        "POST",
        f"{base_url}/api/hitl/sessions",
        {
            "runId": run_id,
            "source": "integration-test",
            "reviewType": "human_review",
            "draftReport": {
                "title": "災害應變中心處置報告",
                "body": SESSION_DRAFT_BODY,
                "sources": [],
                "generated_at": "2026-04-14T10:00:00+08:00",
            },
            "logicCheck": logic_check,
            "scorecard": {"overall_weighted_score": 0.88, "redo_flag": False},
            "metadata": {"retryCount": 0},
            "autoStartWorkflow": auto_start_workflow,
        },
        token=token,
    )
    assert created["success"] is True
    if auto_start_workflow:
        assert created["workflowRuntime"]["status"] == "interrupted"
    return created


def _make_token(secret: str, role: str, user_id: str, username: str) -> str:
    return _jwt_token(
        {
            "id": user_id,
            "username": username,
            "displayName": f"Test {role}",
            "role": role,
        },
        secret,
    )


def test_dashboard_hitl_api_round_trip(tmp_path, dashboard_build):
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret, "admin", "admin-1", "admin")

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_session(base_url, token, "RUN-DASHBOARD-001", tmp_path=tmp_path)

        reviewed = _request_json(
            "POST",
            f"{base_url}/api/hitl/review",
            {
                "sessionId": created["session"]["id"],
                "decision": "approved",
                "notes": "integration test approval",
            },
            token=token,
        )

        assert reviewed["success"] is True
        assert reviewed["workflowBridge"]["nextNode"] == "__end__"
        assert reviewed["workflowRuntime"]["status"] == "completed"
        assert reviewed["legacyFallbackUsed"] is False
        assert reviewed["workflowSource"] == "runtime"
        # D5（2026-05-15）：新欄位 `lastResumeSummary` 應同步寫入並等於 workflowBridge
        assert "lastResumeSummary" in reviewed
        assert reviewed["lastResumeSummary"] == reviewed["workflowBridge"]
        assert reviewed["session"].get("lastResumeSummary") is not None
        assert reviewed["session"]["lastResumeSummary"] == reviewed["session"]["workflowBridge"]

        # 階段 6：重複核可在 API 層就被擋（409），不必等 spawn Python runtime 才報錯。
        # 訊息也從工程師語言換成承辦人看得懂的白話，並帶出上一次是誰、判了什麼。
        with pytest.raises(RuntimeError, match="409: .*不可重複審核"):
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {
                    "sessionId": created["session"]["id"],
                    "decision": "approved",
                    "notes": "should not re-review completed runtime",
                },
                token=token,
            )


def test_new_runtime_session_has_no_last_resume_timestamp_before_review(tmp_path, dashboard_build):
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret, "admin", "admin-1", "admin")

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_session(base_url, token, "RUN-DASHBOARD-NO-RESUME-YET")

        session_lookup = _request_json(
            "GET",
            f"{base_url}/api/hitl/sessions?id={created['session']['id']}",
            token=token,
        )

        runtime = session_lookup["session"]["workflowRuntime"]
        assert runtime["status"] == "interrupted"
        assert runtime["threadId"]
        assert runtime["lastResumeResult"] is None
        assert runtime["lastResumedAt"] is None


@pytest.mark.parametrize(
    (
        "decision",
        "modified_report",
        "expected_session_status",
        "expected_runtime_status",
        "expected_next_node",
        "expected_body",
    ),
    [
        # 階段 5 起 `modified` 一律 409（人工改內容會使報告座標與來源快照失效），
        # 故從本參數表移除，改由 test_human_modification_is_refused 專測。
        ("rejected", None, "resolved", "completed", "__end__", "待人工審核草稿"),
        ("changes_requested", None, "resolved", "completed", "__end__", "待人工審核草稿"),
        ("pending", None, "pending", "interrupted", "a6_human_coordinator", "待人工審核草稿"),
    ],
)
def test_dashboard_hitl_api_supports_all_a6_outcomes(
    tmp_path,
    dashboard_build,
    decision,
    modified_report,
    expected_session_status,
    expected_runtime_status,
    expected_next_node,
    expected_body,
):
    secret = TEST_JWT_SIGNING_KEY
    token = _jwt_token(
        {"id": "admin-1", "username": "admin", "displayName": "Test Admin", "role": "admin"},
        secret,
    )

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_session(base_url, token, f"RUN-DASHBOARD-{decision.upper()}",
                                  tmp_path=tmp_path)

        reviewed = _request_json(
            "POST",
            f"{base_url}/api/hitl/review",
            {
                "sessionId": created["session"]["id"],
                "decision": decision,
                "notes": f"integration test {decision}",
                "modifiedReport": modified_report,
            },
            token=token,
        )

        assert reviewed["success"] is True
        assert reviewed["session"]["status"] == expected_session_status
        assert reviewed["workflowBridge"]["nextNode"] == expected_next_node
        assert reviewed["workflowBridge"]["humanDecision"] == decision
        assert reviewed["session"]["workflowRuntime"]["status"] == expected_runtime_status
        assert reviewed["legacyFallbackUsed"] is False
        assert reviewed["workflowSource"] == "runtime"

        session_lookup = _request_json(
            "GET",
            f"{base_url}/api/hitl/sessions?id={created['session']['id']}",
            token=token,
        )
        assert session_lookup["session"]["workflowBridge"]["nextNode"] == expected_next_node

        draft = session_lookup["session"]["draftReport"]
        if isinstance(draft, dict):
            assert draft["body"] == expected_body


def test_dashboard_hitl_api_rejects_session_without_runtime_thread(tmp_path, dashboard_build):
    """Legacy bridge has been retired — sessions without a runtime threadId must be rejected."""
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret, "admin", "admin-1", "admin")

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_session(
            base_url, token, "RUN-DASHBOARD-NO-RUNTIME",
            tmp_path=tmp_path, auto_start_workflow=False,
        )

        assert created["workflowRuntime"] is None

        with pytest.raises(RuntimeError, match="Legacy bridge has been retired"):
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {
                    "sessionId": created["session"]["id"],
                    "decision": "approved",
                    "notes": "should be rejected without runtime",
                },
                token=token,
            )


def test_dashboard_hitl_api_rejects_missing_session_id_or_decision(tmp_path, dashboard_build):
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret, "admin", "admin-1", "admin")

    with _dashboard_server(tmp_path, secret) as base_url:
        with pytest.raises(RuntimeError, match="Missing sessionId or decision"):
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {
                    "sessionId": "",
                    "decision": "",
                },
                token=token,
            )


def test_dashboard_hitl_api_rejects_invalid_decision(tmp_path, dashboard_build):
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret, "admin", "admin-1", "admin")

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_session(base_url, token, "RUN-DASHBOARD-INVALID-DECISION")

        with pytest.raises(RuntimeError, match="Invalid decision"):
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {
                    "sessionId": created["session"]["id"],
                    "decision": "hold",
                    "notes": "should be rejected",
                },
                token=token,
            )


def test_dashboard_hitl_api_requires_modified_report_for_modified_decision(tmp_path, dashboard_build):
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret, "admin", "admin-1", "admin")

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_session(base_url, token, "RUN-DASHBOARD-MODIFIED-REQUIRES-BODY")

        with pytest.raises(RuntimeError, match="modifiedReport is required for modified decision"):
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {
                    "sessionId": created["session"]["id"],
                    "decision": "modified",
                    "notes": "missing modified content",
                    "modifiedReport": "   ",
                },
                token=token,
            )


def test_dashboard_hitl_api_returns_500_when_runtime_resume_fails(tmp_path, dashboard_build):
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret, "admin", "admin-1", "admin")

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_session(base_url, token, "RUN-DASHBOARD-BROKEN-RUNTIME",
                                  tmp_path=tmp_path)
        sqlite_path = tmp_path / "langgraph.sqlite"
        assert sqlite_path.exists()
        sqlite_path.unlink()

        # 例外原文只進伺服器日誌；HTTP 回應與 runtime 紀錄只有固定錯誤碼與白話說明。
        with pytest.raises(RuntimeError, match=r"failed with 500: .*INTERNAL_ERROR") as excinfo:
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {
                    "sessionId": created["session"]["id"],
                    "decision": "approved",
                    "notes": "runtime should fail after checkpoint removal",
                },
                token=token,
            )
        assert "workflow checkpoint not found" not in str(excinfo.value)

        session_lookup = _request_json(
            "GET",
            f"{base_url}/api/hitl/sessions?id={created['session']['id']}",
            token=token,
        )
        runtime = session_lookup["session"]["workflowRuntime"]
        assert runtime["status"] == "error"
        assert runtime["lastRuntimeError"].startswith("[INTERNAL_ERROR]")
        assert "workflow checkpoint not found" not in runtime["lastRuntimeError"]


def test_dashboard_hitl_api_rejects_thread_session_run_id_mismatch(tmp_path, dashboard_build):
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret, "admin", "admin-1", "admin")

    with _dashboard_server(tmp_path, secret) as base_url:
        created_a = _create_session(base_url, token, "RUN-DASHBOARD-MISMATCH-A", tmp_path=tmp_path)
        created_b = _create_session(base_url, token, "RUN-DASHBOARD-MISMATCH-B", tmp_path=tmp_path)

        session_file = tmp_path / "hitl-sessions.json"
        sessions = json.loads(session_file.read_text(encoding="utf-8"))
        for session in sessions:
            if session["id"] == created_a["session"]["id"]:
                session["workflowRuntime"]["threadId"] = created_b["workflowRuntime"]["threadId"]
                break
        session_file.write_text(json.dumps(sessions, ensure_ascii=False, indent=2), encoding="utf-8")

        with pytest.raises(RuntimeError, match=r"failed with 500: .*INTERNAL_ERROR") as excinfo:
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {
                    "sessionId": created_a["session"]["id"],
                    "decision": "approved",
                    "notes": "mismatch should be rejected",
                },
                token=token,
            )
        assert "session run_id does not match workflow thread" not in str(excinfo.value)

        session_lookup = _request_json(
            "GET",
            f"{base_url}/api/hitl/sessions?id={created_a['session']['id']}",
            token=token,
        )
        runtime = session_lookup["session"]["workflowRuntime"]
        assert runtime["threadId"] == created_b["workflowRuntime"]["threadId"]


def test_editor_can_create_hitl_session_but_cannot_review(tmp_path, dashboard_build):
    secret = TEST_JWT_SIGNING_KEY
    editor_token = _make_token(secret, "editor", "editor-1", "editor")

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_session(base_url, editor_token, "RUN-DASHBOARD-EDITOR-001")
        assert created["session"]["createdBy"]["role"] == "editor"

        with pytest.raises(RuntimeError, match="403: .*Forbidden"):
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {
                    "sessionId": created["session"]["id"],
                    "decision": "approved",
                    "notes": "editor should not approve",
                },
                token=editor_token,
            )


def test_reviewer_can_query_hitl_session_list_and_review(tmp_path, dashboard_build):
    secret = TEST_JWT_SIGNING_KEY
    editor_token = _make_token(secret, "editor", "editor-1", "editor")
    reviewer_token = _make_token(secret, "reviewer", "reviewer-1", "reviewer")

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_session(base_url, editor_token, "RUN-DASHBOARD-REVIEWER-001",
                                  tmp_path=tmp_path)

        listed = _request_json(
            "GET",
            f"{base_url}/api/hitl/sessions?limit=10",
            token=reviewer_token,
        )
        assert listed["success"] is True
        assert any(session["id"] == created["session"]["id"] for session in listed["sessions"])

        reviewed = _request_json(
            "POST",
            f"{base_url}/api/hitl/review",
            {
                "sessionId": created["session"]["id"],
                "decision": "approved",
                "notes": "reviewer approval",
            },
            token=reviewer_token,
        )
        assert reviewed["success"] is True
        assert reviewed["workflowSource"] == "runtime"


def _create_failed_run_session(base_url: str, token: str, run_id: str) -> dict:
    """W1：沒有草稿、只有失敗原因的卷宗。"""
    created = _request_json(
        "POST",
        f"{base_url}/api/hitl/sessions",
        {
            "runId": run_id,
            "source": "integration-test",
            "reviewType": "failed_run",
            "failureReason": (
                "報告格式檢查未通過，流程在產生草稿前停止。\n- 觀測時間超過 24 小時"
            ),
            "metadata": {"stoppedAt": "format_gate"},
        },
        token=token,
    )
    assert created["success"] is True
    return created


def test_failed_run_session_is_reviewable_end_to_end(tmp_path, dashboard_build):
    """失敗的產報也要留下可審核的卷宗（W1）。

    缺陷本體是首頁在沒有草稿時開了審核視窗卻不建卷宗，承辦人按下的退回
    只寫一筆沒有卷宗編號的 action-log，後台查不到。這裡驗的是修好之後
    的那條路真的走得通：建得起來、查得到、退得掉。
    """
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret, "admin", "admin-1", "admin")

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_failed_run_session(base_url, token, "RUN-FAILED-OK")
        session_id = created["session"]["id"]

        # 卷宗要帶失敗原因，而且**不得**有任何草稿內容。卷宗只存「錯誤碼＋白話說明」
        # （細項由首頁從當次 result 顯示），所以這裡驗錯誤碼而不是逐條原因。
        assert created["session"]["failureReason"].startswith("[FORMAT_GATE_FAILED]")
        assert not created["session"].get("draftReport")
        # runtime 要起得來，否則卷宗建了也送不出決策
        assert created["workflowRuntime"]["status"] == "interrupted"

        listed = _request_json(
            "GET", f"{base_url}/api/hitl/sessions?reviewType=failed_run", token=token,
        )
        assert session_id in {item["id"] for item in listed["sessions"]}

        reviewed = _request_json(
            "POST",
            f"{base_url}/api/hitl/review",
            {
                "sessionId": session_id,
                "decision": "rejected",
                "notes": "看板觀測時間有誤，已請通報人員更正",
            },
            token=token,
        )
        assert reviewed["success"] is True
        assert reviewed["session"]["review"]["decision"] == "rejected"
        assert reviewed["session"]["status"] == "resolved"


def test_failed_run_session_cannot_be_approved(tmp_path, dashboard_build):
    """沒有草稿就沒有可核准的內容——核准必須在 API 層被擋下。"""
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret, "admin", "admin-1", "admin")

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_failed_run_session(base_url, token, "RUN-FAILED-APPROVE")

        with pytest.raises(RuntimeError, match="沒有產出草稿"):
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {
                    "sessionId": created["session"]["id"],
                    "decision": "approved",
                    "notes": "硬要核准",
                },
                token=token,
            )


def test_failed_run_session_requires_a_reason(tmp_path, dashboard_build):
    """空白卷宗等於沒有紀錄：缺 failureReason 一律 400。"""
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret, "admin", "admin-1", "admin")

    with _dashboard_server(tmp_path, secret) as base_url:
        with pytest.raises(RuntimeError, match="failureReason"):
            _request_json(
                "POST",
                f"{base_url}/api/hitl/sessions",
                {
                    "runId": "RUN-FAILED-NOREASON",
                    "reviewType": "failed_run",
                    "source": "integration-test",
                },
                token=token,
            )
