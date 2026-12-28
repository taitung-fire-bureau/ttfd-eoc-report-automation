"""
稽核帳本完整性驗證 CLI（DEVLOG-005）。

用途：資安可稽核頁 / 值班交接時，一鍵確認 append-only 帳本沒被竄改。
讀落盤帳本 → 走一遍 hash chain → 把結果以 JSON 印到 stdout。

執行：
    python -m backend.scripts.audit_ledger_verify
回傳碼：帳本完好(OK/EMPTY) → 0；偵測到竄改(BROKEN) → 2。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.services.audit_ledger import (  # noqa: E402
    LEDGER_BROKEN,
    get_ledger_store_path,
    verify_persisted_ledger,
)
from backend.utils.logging_config import configure_logging  # noqa: E402


def main() -> int:
    configure_logging()  # 日誌→stderr（不影響 stdout 的 JSON 結果契約）
    try:
        result = verify_persisted_ledger()
        result["store_path"] = str(get_ledger_store_path())
        sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        return 2 if result.get("status") == LEDGER_BROKEN else 0
    except Exception as exc:  # pragma: no cover - script boundary
        sys.stderr.write(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
