"""補完中斷的人工審核決策**帳本步驟**（需求 2，2026-09-16）。

## 什麼時候會用到

承辦人按「退回修正」時，系統做三件事：讓 LangGraph checkpoint 前進、寫報告帳本
四表、寫防竄改稽核帳本。跨兩個 SQLite 檔沒有原子交易，所以改用 outbox：
`review_operations` 那一列在 resume **之前**就寫下（`state='intent'`），
之後逐階段推進到 `ledger_written`、`complete`。

任何一步中斷（行程被殺、磁碟滿、DB 被鎖），那一列會停在中間狀態。
這支 CLI 就是把它補完。

## 這支 CLI **不會**做的事

- **不重跑 runtime resume。** 那個決策在工作流上早就生效了（checkpoint 已前進），
  重跑等於把同一個人工決策套用兩次。本工具只補帳本。
- **不批量重簽。** 沒有 `--all` 之類的旗標；每次要指名 `--operation-id`，
  一個一個補。理由：補寫的是稽核證據，「我按了一下就全部補好了」本身就不該存在。
- **不覆蓋不同內容。** 稽核帳本已有同一個 operation_id 的事件、但內容指紋不同時，
  當場失敗（`ReviewOperationConflict`）。撞到同一個 key 不代表是同一個決策。

## 用法

    python backend/scripts/reconcile_review_decisions.py --list
    python backend/scripts/reconcile_review_decisions.py --operation-id OP-...
    python backend/scripts/reconcile_review_decisions.py --operation-id OP-... --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.services import review_persistence  # noqa: E402

_LIST_FIELDS = (
    "operation_id", "run_id", "decision", "disposition", "state",
    "actor", "created_at", "ledger_written_at", "last_error",
)


def _print_table(rows: list[dict]) -> None:
    if not rows:
        print("沒有待補的審核操作（review_operations 全部是 state=complete）。")
        return
    print(f"待補的審核操作：{len(rows)} 筆")
    for row in rows:
        print("-" * 72)
        for field in _LIST_FIELDS:
            value = row.get(field)
            if value not in (None, ""):
                print(f"  {field:<18}{value}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="補完中斷的人工審核決策帳本步驟（不重跑 runtime resume）"
    )
    parser.add_argument("--list", action="store_true", help="列出所有待補的操作")
    parser.add_argument("--operation-id", help="要補完的操作 ID")
    parser.add_argument(
        "--runtime-after",
        help="補寫 reports 時要記的 runtime 狀態；省略時沿用該列已記的值",
    )
    parser.add_argument("--db-path", help="報告帳本路徑（預設用環境設定）")
    parser.add_argument("--json", action="store_true", help="以 JSON 輸出")
    args = parser.parse_args(argv)

    if not args.list and not args.operation_id:
        parser.error("請指定 --list 或 --operation-id")

    if args.list:
        rows = review_persistence.list_incomplete_operations(db_path=args.db_path)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            _print_table(rows)
        if not args.operation_id:
            return 0

    try:
        result = review_persistence.reconcile_operation(
            args.operation_id,
            runtime_after=args.runtime_after,
            db_path=args.db_path,
        )
    except LookupError as exc:
        print(f"找不到這個操作：{exc}", file=sys.stderr)
        return 2
    except review_persistence.ReviewOperationConflict as exc:
        # 這是「同一個代號、不同的決策」，不是可以重試的暫時性錯誤。
        print(f"內容指紋不符，拒絕補寫：{exc}", file=sys.stderr)
        return 3

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"操作 {result['operation_id']} 現在的狀態：{result['state']}")
        if result["state"] != review_persistence.STATE_COMPLETE:
            print("⚠ 尚未補完，請看 last_error。", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
