"""一次性遷移：tickets.json → sqlite（R2 #2，Python 端試點）。

用法：
    python backend/scripts/migrate_json_to_sqlite.py           # dry-run（只報告）
    python backend/scripts/migrate_json_to_sqlite.py --apply   # 實際寫入

冪等（INSERT OR IGNORE，不覆蓋既有）。--apply 完成後把舊 json 改名為 .bak（不刪、可回溯）。
其餘 store（sessions/audit/...）待 JS driver 環境具備後比照擴充。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.scripts._safe_paths import safe_child  # noqa: E402
from backend.services import db  # noqa: E402
from backend.utils.safe_path import safe_path  # noqa: E402


def migrate_tickets(json_path: Path, db_path: Path, apply: bool = False) -> int:
    safe_json_path = safe_path(json_path, "tickets JSON path")
    safe_db_path = safe_path(db_path, "SQLite path")
    if safe_json_path.suffix.lower() != ".json":
        raise ValueError("tickets JSON path must have a .json extension")
    if safe_db_path.suffix.lower() not in {".sqlite", ".sqlite3", ".db"}:
        raise ValueError("SQLite path must have a .sqlite, .sqlite3, or .db extension")
    if not safe_json_path.exists():
        print(f"[migrate] {safe_json_path} 不存在，略過")
        return 0
    tickets = json.loads(safe_json_path.read_text(encoding="utf-8"))
    print(f"[migrate] tickets.json 讀到 {len(tickets)} 筆")
    if not apply:
        print("[migrate] dry-run —— 加 --apply 才實際寫入")
        return len(tickets)

    with db.connect(safe_db_path) as conn:
        db.init_tickets_schema(conn)
        with db.write_txn(conn):
            for d in tickets:
                conn.execute(
                    "INSERT OR IGNORE INTO tickets "
                    "(id,status,severity,class_,source,run_id,created_at,updated_at,payload)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (d.get("id"), d.get("status"), d.get("severity"), d.get("class_"),
                     d.get("source"), d.get("run_id"), d.get("created_at"),
                     d.get("updated_at"), json.dumps(d, ensure_ascii=False)),
                )
    backup = safe_child(safe_json_path.parent, safe_json_path.with_suffix(".json.bak").name,
                        label="tickets backup filename")
    safe_json_path.rename(backup)
    print(f"[migrate] 完成 → {safe_db_path}；舊檔備份為 {backup}")
    return len(tickets)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="實際寫入（預設 dry-run）")
    parser.add_argument("--json", default=str(ROOT / "dashboard" / "data" / "tickets.json"))
    parser.add_argument("--db", default=str(db.get_db_path()))
    args = parser.parse_args()
    migrate_tickets(Path(args.json), Path(args.db), apply=args.apply)
    return 0


if __name__ == "__main__":
    sys.exit(main())
