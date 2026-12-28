"""報告帳本查詢 CLI（demo：查每一報 / 每一步驟 / 操作 log）。

唯讀 `data/eoc.sqlite`，把 report_store 的資料以表格印出，用來展示
「資料庫查得到每一報、每一步驟、每筆 log」。

用法：
    python -m backend.scripts.report_history                 # 列出所有報次
    python -m backend.scripts.report_history --event 山陀兒   # 篩事件
    python -m backend.scripts.report_history --run BOARD-山陀兒-21   # 看單報逐步驟 + log
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.services import report_store  # noqa: E402


def _fmt(value, width: int) -> str:
    text = "" if value is None else str(value)
    return text[:width].ljust(width)


#: 業務處置狀態的中文標示（值由 `backend/services/review_persistence.py` 定義）。
_DISPOSITION_LABELS = {
    "pending_correction": "待訂正重產",
    "not_adopted": "不採用",
    "manually_modified": "人工修改後送出",
    "awaiting_decision": "待決策",
}


def _disposition_label(value) -> str:
    if not value:
        return "-"
    return _DISPOSITION_LABELS.get(str(value), str(value))


def _print_reports(event: str | None) -> None:
    reports = report_store.list_reports(event)
    if not reports:
        print("（帳本中尚無報次。請以 EOC_RUN_LEDGER=on 跑產報後再查。）")
        return
    print(f"共 {len(reports)} 報" + (f"（事件={event}）" if event else "") + "：\n")
    # 需求 2：多印一欄「處置」。`決策`（按了哪顆按鈕）與 `狀態`（runtime 跑完了沒）
    # 都回答不了「這個案子現在該怎麼辦」——退回修正與不採用在這張表上本來長一樣。
    header = (
        _fmt("run_id", 22) + _fmt("事件", 10) + _fmt("報次", 5)
        + _fmt("狀態", 11) + _fmt("分數", 7) + _fmt("決策", 10)
        + _fmt("處置", 20) + "發布時間"
    )
    print(header)
    print("-" * len(header))
    for r in reports:
        print(
            _fmt(r.get("run_id"), 22)
            + _fmt(r.get("event"), 10)
            + _fmt(r.get("report_seq"), 5)
            + _fmt(r.get("status"), 11)
            + _fmt(r.get("overall_score"), 7)
            + _fmt(r.get("human_decision"), 10)
            + _fmt(_disposition_label(r.get("disposition")), 20)
            + _fmt(r.get("report_time"), 25)
        )


def _print_run(run_id: str) -> None:
    report = report_store.get_report(run_id)
    if not report:
        print(f"找不到報次：{run_id}")
        return
    print(f"報次 {run_id}")
    print(f"  事件={report.get('event')}  報次={report.get('report_seq')}  "
          f"狀態={report.get('status')}  分數={report.get('overall_score')}  "
          f"決策={report.get('human_decision')}")
    if report.get("disposition"):
        print(f"  處置={_disposition_label(report.get('disposition'))}"
              f"  操作 ID={report.get('review_operation_id') or '（無）'}")
    print()

    steps = report_store.get_steps(run_id)
    print(f"── 步驟軌跡（{len(steps)} 步）──")
    for s in steps:
        line = f"  {s.get('seq_no'):>2}. {_fmt(s.get('step_name'), 26)} {_fmt(s.get('status'), 6)}"
        if s.get("error_code"):
            line += f" [err={s['error_code']}]"
        if s.get("ended_at"):
            line += f"  {s['ended_at']}"
        print(line)

    alarms = report_store.get_alarms(run_id)
    if alarms:
        print(f"\n── 警示 alarm（{len(alarms)} 筆）──")
        for al in alarms:
            line = (
                f"  {_fmt(al.get('step_name'), 26)} {_fmt(al.get('alarm_type'), 14)} "
                f"{_fmt(al.get('code'), 16)} {_fmt(al.get('severity'), 4)}"
            )
            if al.get("detail"):
                line += f" {al['detail']}"
            print(line)

    actions = report_store.get_actions(run_id)
    if actions:
        print(f"\n── 操作 log（{len(actions)} 筆）──")
        for a in actions:
            line = f"  {_fmt(a.get('timestamp'), 25)} {_fmt(a.get('username'), 12)} {a.get('action')}"
            mod = a.get("payload", {}).get("modification") if isinstance(a.get("payload"), dict) else None
            if isinstance(mod, dict):
                line += (
                    f"  [改 {mod.get('original_len')}→{mod.get('modified_len')} 字"
                    f" sha={str(mod.get('modified_sha'))[:8]}]"
                )
            print(line)


def _print_values(run_id: str, status: str | None = None) -> None:
    """列出某報逐一數值的來源（第 7 項要求的回查入口）。"""
    rows = report_store.get_values(run_id, status=status)
    if not rows:
        print("（帳本中查無此報的數值來源。請以 EOC_RUN_LEDGER=on 跑產報後再查。）")
        return
    print(f"── {run_id} 數值來源（{len(rows)} 筆"
          + (f"，僅列 {status}" if status else "") + "）──")
    print(f"{'識別碼':<10}{'數值':>10}  {'狀態':<12}{'章節':<16}{'來源'}")
    for row in rows:
        origin = " / ".join(str(x) for x in (
            row.get("source_system") or row.get("source_ref"),
            row.get("table_id"), row.get("column_name"), row.get("row_label"),
        ) if x)
        if row.get("derivation"):
            origin = f"（推導）{row['derivation']}"
        elif row.get("admin_category"):
            origin = f"（行政數值）{row['admin_category']}"
        elif row.get("actor"):
            origin = (f"（人工補入）{row['actor']}／{row.get('reason')}"
                      f"／{row.get('recorded_at')}")
        print(f"{str(row.get('provenance_id') or ''):<10}"
              f"{str(row.get('rendered') or ''):>10}  "
              f"{str(row.get('status') or ''):<12}"
              f"{str(row.get('chapter') or '')[:14]:<16}{origin or '—'}")


def main() -> int:
    ap = argparse.ArgumentParser(description="報告帳本查詢（每報 / 每步驟 / log）")
    ap.add_argument("--event", help="只列出某事件的報次")
    ap.add_argument("--run", help="看單一報次的逐步驟軌跡與操作 log")
    ap.add_argument("--values", metavar="RUN_ID",
                    help="回查某報每個數字是從哪張表哪一欄來的（DEVLOG-061）")
    ap.add_argument("--value-status", metavar="STATUS",
                    help="搭配 --values 使用：只列某一種狀態（例：unsourced）")
    args = ap.parse_args()

    if args.values:
        _print_values(args.values, args.value_status)
    elif args.run:
        _print_run(args.run)
    else:
        _print_reports(args.event)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
