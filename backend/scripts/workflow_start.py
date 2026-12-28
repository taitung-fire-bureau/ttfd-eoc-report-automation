from __future__ import annotations

import json
import locale
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.services.workflow_runtime import start_workflow_run  # noqa: E402
from backend.utils.logging_config import configure_logging  # noqa: E402


def _read_json() -> dict:
    raw = sys.stdin.buffer.read()
    for encoding in ("utf-8", locale.getpreferredencoding(False), "cp950"):
        try:
            return json.loads(raw.decode(encoding))
        except (UnicodeDecodeError, LookupError):
            continue
    raise UnicodeDecodeError("utf-8", raw, 0, len(raw), "unable to decode stdin payload")


def _write_json(payload: dict) -> None:
    sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def main() -> int:
    configure_logging()  # 日誌→stderr（不影響 stdout 的 JSON 結果契約）
    try:
        payload = _read_json()
        result = start_workflow_run(
            run_id=payload["runId"],
            trigger_type=payload.get("triggerType", "manual"),
            metadata=payload.get("metadata"),
            session_id=payload.get("sessionId"),
        )
        _write_json(result)
        return 0
    except Exception as exc:  # pragma: no cover - script boundary
        sys.stderr.write(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
