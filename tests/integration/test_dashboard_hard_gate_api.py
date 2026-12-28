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


@pytest.fixture(scope="module")
def dashboard_build():
    # 已有 build 則重用（CI e2e job 會先 build；本機亦避免重複建置）
    if (DASHBOARD / ".next" / "BUILD_ID").exists():
        return True
    env = os.environ.copy()
    env["JWT_SECRET"] = TEST_JWT_SIGNING_KEY
    env["PYTHON"] = sys.executable  # 跨平台：用執行測試的 python（含 backend 依賴）
    # 跨平台 build：Windows 經 cmd 跑 build:safe；其他平台直接 next build
    build_cmd = (
        ["cmd", "/c", "npm", "run", "build:safe"]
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


def _make_token(secret: str, role: str = "admin") -> str:
    return _jwt_token(
        {
            "id": f"{role}-1",
            "username": role,
            "displayName": f"Test {role}",
            "role": role,
        },
        secret,
    )


def _create_hard_gate_session(base_url: str, token: str, run_id: str) -> dict:
    payload = {
        "runId": run_id,
        "source": "integration-test",
        "reviewType": "hard_gate",
        "draftReport": {
            "title": "Hard Gate 異常確認",
            "body": "1. [HIGH] 雨量與積淹水描述不一致",
            "sources": [],
            "generated_at": "2026-04-14T10:00:00+08:00",
        },
        "logicCheck": {
            "requiresHumanReview": True,
            "warnings": [
                {
                    "id": "RAIN_FLOOD_MISMATCH",
                    "severity": "high",
                    "message": "雨量與積淹水描述不一致",
                    "suggestion": "請人工確認是否保留淹水描述",
                    "action": "REQUIRE_HUMAN_REVIEW",
                }
            ],
        },
        "metadata": {
            "activeErrors": [
                {
                    "id": "RAIN_FLOOD_MISMATCH",
                    "severity": "high",
                    "message": "雨量與積淹水描述不一致",
                }
            ]
        },
    }
    created = _request_json("POST", f"{base_url}/api/hitl/sessions", payload, token=token)
    assert created["success"] is True
    assert created["workflowRuntime"]["status"] == "interrupted"
    assert created["workflowRuntime"]["triggerType"] == "hard_gate"
    return created


def test_dashboard_hard_gate_approval_routes_back_to_a4(tmp_path, dashboard_build):
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret)

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_hard_gate_session(base_url, token, "RUN-HARD-GATE-API-001")

        reviewed = _request_json(
            "POST",
            f"{base_url}/api/hitl/review",
            {
                "sessionId": created["session"]["id"],
                "decision": "approved",
                "notes": "確認異常後允許流程回到 A4",
            },
            token=token,
        )

        assert reviewed["success"] is True
        assert reviewed["workflowSource"] == "runtime"
        assert reviewed["legacyFallbackUsed"] is False
        assert reviewed["workflowBridge"]["nextNode"] == "a4_context_manager"
        assert reviewed["workflowRuntime"]["status"] == "completed"
        assert reviewed["workflowRuntime"]["lastResumeResult"]["nextNode"] == "a4_context_manager"


def test_dashboard_hard_gate_rejects_modified_decision(tmp_path, dashboard_build):
    secret = TEST_JWT_SIGNING_KEY
    token = _make_token(secret)

    with _dashboard_server(tmp_path, secret) as base_url:
        created = _create_hard_gate_session(base_url, token, "RUN-HARD-GATE-API-INVALID")

        with pytest.raises(RuntimeError, match="Invalid decision"):
            _request_json(
                "POST",
                f"{base_url}/api/hitl/review",
                {
                    "sessionId": created["session"]["id"],
                    "decision": "modified",
                    "notes": "hard gate 不應允許 modified",
                    "modifiedReport": "invalid",
                },
                token=token,
            )
