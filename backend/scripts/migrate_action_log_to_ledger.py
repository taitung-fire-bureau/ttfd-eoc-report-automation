"""一次性遷移：dashboard 的 action-log.json → 報告帳本 action_log 表（冪等）。

把儀表板既有的操作 log（JSON 檔）回填進 SQLite 帳本，讓「資料庫查得到每一筆
操作 log」這件事也涵蓋歷史資料（不只新跑的報次）。

冪等：以「整筆紀錄的內容雜湊」去重，重跑零新增——不可用前端 id（同毫秒兩筆動作
會撞 id）。預設 **dry-run** 只報數；要實際寫入請加 `--apply`。

用法：
    python -m backend.scripts.migrate_action_log_to_ledger            # dry-run，看會匯入幾筆
    python -m backend.scripts.migrate_action_log_to_ledger --apply    # 實際寫入
    python -m backend.scripts.migrate_action_log_to_ledger --apply \\
        --source dashboard/data/action-log.json --db data/eoc.sqlite
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.services import report_store  # noqa: E402

DEFAULT_SOURCE = ROOT / "dashboard" / "data" / "action-log.json"


def _load_records(source: Path) -> list[dict]:
    with source.open(encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError(f"{source} 不是 JSON 陣列（得到 {type(data).__name__}）")
    return data


def main() -> int:
    ap = argparse.ArgumentParser(
        description="action-log.json → 報告帳本 action_log 表（一次性冪等遷移）"
    )
    ap.add_argument(
        "--source",
        type=Path,
        default=DEFAULT_SOURCE,
        help="來源 JSON（預設 dashboard/data/action-log.json）",
    )
    ap.add_argument(
        "--db",
        type=Path,
        default=None,
        help="目標 sqlite（預設 data/eoc.sqlite，同 report_store）",
    )
    ap.add_argument(
        "--apply",
        action="store_true",
        help="實際寫入；不加則為 dry-run（只報數，不動資料）",
    )
    args = ap.parse_args()

    if not args.source.exists():
        print(f"找不到來源檔：{args.source}")
        return 1

    records = _load_records(args.source)
    stats = report_store.import_actions(
        records, db_path=args.db, dry_run=not args.apply
    )

    mode = "實際寫入" if args.apply else "DRY-RUN（未寫入，加 --apply 才會寫）"
    print(f"來源：{args.source}（{stats['total']} 筆）")
    print(f"模式：{mode}")
    if args.apply:
        print(f"  新增 {stats['inserted']} 筆，跳過（已存在/重複）{stats['skipped']} 筆。")
    else:
        print(f"  將新增 {stats['would_insert']} 筆，跳過（已存在/重複）{stats['skipped']} 筆。")
    if stats.get("skipped_invalid"):
        print(f"  略過（格式不符：非物件/缺 action）{stats['skipped_invalid']} 筆。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
