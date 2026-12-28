"""發布閘 CLI：Node 端在輸出正式格式文件前呼叫，確認這一報已通過人工核可。

stdin  一行 JSON：{"runId": "...", "action": "check"|"publish",
                   "actor": "...", "actorRole": "...",
                   "artifact": "docx", "artifactPath": "...",
                   "artifactSha256": "..."}
stdout 一行 JSON：{"ok": true, "action": "check", "runId": "...",
                   "publishable": true, "contentSha256": "...", ...}
                  或 {"ok": false, "action": ..., "runId": ...,
                      "reasonCode": "NOT_APPROVED", "message": "..."}

- `check`  只評估，不寫帳本（給 UI 顯示狀態用）。
- `publish` 評估後**必須**寫一筆 `publication` 稽核事件；帳本寫不進去就整個失敗，
  不會回報成功（見 `audit_events` 的 strict 說明）。

## 為什麼每筆回應都要回 `action` 與 `runId`（code review M-01）

Node 端原本只判斷 `if (!gate.ok)`。只要 CLI 因為 regression 或輸出污染回了
`{"ok":"false"}`（字串）或 `{"ok":1}`，`!gate.ok` 就是 false，renderer 照跑——
把**協定型別錯誤**解讀成了**授權成功**。把 `action`／`runId` 一起回去，Node 就能
逐欄嚴格比對「我問的是這個 run 的這個動作，回答的也是」，任何對不上一律當失敗。

exit code 一律 0，成敗看 `ok` 欄位——避免 Node 端把「未核可」誤判成程序崩潰。
真正的程序錯誤才回 1。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.utils.public_errors import public_error
from backend.services import audit_events  # noqa: E402
from backend.services.publication_gate import evaluate_publication  # noqa: E402

_VALID_ACTIONS = {"check", "publish"}


def _emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except json.JSONDecodeError as exc:
        _emit({"ok": False, **public_error(exc)})
        return 1

    run_id = str(payload.get("runId") or "")
    action = str(payload.get("action") or "check")
    if action not in _VALID_ACTIONS:
        _emit({"ok": False, "action": action, "runId": run_id,
               'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', "error": f"unknown action: {action}"})
        return 1

    envelope = {"action": action, "runId": run_id}

    try:
        verdict = evaluate_publication(run_id)
    except Exception as exc:  # noqa: BLE001 — DB 不可用屬真正的程序錯誤
        _emit({"ok": False, **envelope, **public_error(exc)})
        return 1

    if not verdict["publishable"]:
        _emit({"ok": False, **envelope, **verdict, "errorType": "business",
               "errorCode": "VALIDATION_ERROR", "error": verdict["message"]})
        return 0

    if action == "publish":
        try:
            audit_events.record_publication(
                run_id,
                actor=payload.get("actor"),
                actor_role=payload.get("actorRole"),
                artifact=str(payload.get("artifact") or "docx"),
                artifact_path=payload.get("artifactPath"),
                # H-01：稽核事件要能證明「發出去的那份檔案」就是核可的那份內容。
                # 只記路徑不記雜湊，事後看到的檔案無法證明是當時那些 bytes。
                content_sha256=verdict.get("contentSha256"),
                approved_version=verdict.get("approvedVersion"),
                artifact_sha256=payload.get("artifactSha256"),
            )
        except Exception as exc:  # noqa: BLE001 — 稽核鏈斷掉不可回報成功
            _emit({"ok": False, **envelope, "reasonCode": "AUDIT_WRITE_FAILED",
                   **public_error(exc)})
            return 0

    _emit({"ok": True, **envelope, **verdict})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
