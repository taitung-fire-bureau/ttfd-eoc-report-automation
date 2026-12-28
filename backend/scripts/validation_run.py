"""人工×AI 平行驗證 CLI（階段 9）。

把 `backend/services/parallel_validation.py` 的能力接成可重複執行的指令。
**所有數量都由現場的檔案算出來**，本檔沒有任何預期報數／表數／筆數的常數。

## 常用

    # 一次完整的歷史回溯（建 run → 鎖截止時間 → 登錄雙版本 → 比對 → 產報告）
    python backend/scripts/validation_run.py historical-replay --event 巴威

    # 人工版事後補到手時，同一個指令重跑即可把人工那一邊補進去
    python backend/scripts/validation_run.py historical-replay --event 巴威 \
        --manual-dir "路徑/人工版"

    # 個別動作
    python backend/scripts/validation_run.py create --mode drill --event 演練A \
        --data-cutoff 2026-09-01T12:00:00+08:00 --cutoff-source manual
    python backend/scripts/validation_run.py register --run VAL-… --side manual \
        --variant handwritten --file 人工版.md --author-kind human \
        --started-at … --completed-at …
    python backend/scripts/validation_run.py compare --run VAL-… \
        --baseline VAL-…::manual::handwritten --candidate VAL-…::ai::pipeline
    python backend/scripts/validation_run.py report --run VAL-…
    python backend/scripts/validation_run.py check --run VAL-…

## 為什麼 `historical-replay` 是一個指令而不是一份操作手冊

「可重現」的意思是別人在別台機器上跑同一行指令，會得到同一份結論。拆成六個手動
步驟就做不到——中間任何一步的參數打錯都不會被發現。所以整段流程是程式，
輸入指紋（`snapshot_digest`）進 manifest，任何人都能比對自己手上那份是不是同一份。
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.services import (  # noqa: E402
    board_export,
    validation_drill,
    validation_report,
)
from backend.services import parallel_validation as pv  # noqa: E402
from backend.services.runtime_persistence import iso_now  # noqa: E402

DEFAULT_SNAPSHOT_ROOT = ROOT / "tests" / "fixtures" / "board_replay"
DEFAULT_PRESERVED_ROOT = ROOT / "歷年處置報告_依事件"


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _resolve_event_dir(root: Path, event: str) -> Optional[Path]:
    """事件名（含關鍵字）→ 資料夾。多筆相符取字典序第一個並印出來，不靜默挑。"""
    if not root.exists():
        return None
    matches = sorted(d for d in root.iterdir() if d.is_dir() and event in d.name)
    if not matches:
        return None
    if len(matches) > 1:
        print(
            f"[warn] {root.name} 底下有多個含「{event}」的資料夾，採用 {matches[0].name}："
            + "、".join(d.name for d in matches),
            file=sys.stderr,
        )
    return matches[0]


def _snapshot_seq(path: Path) -> Optional[int]:
    """檔名 seq_NN.json → NN。認不出來回 None（呼叫端會略過並說出來）。"""
    stem = path.stem
    if not stem.startswith("seq_"):
        return None
    try:
        return int(stem[4:])
    except ValueError:
        return None


def _cutoff_of(snapshot: dict) -> tuple[Optional[str], str]:
    """快照 → （資料截止時間, 這個時間取自哪個欄位）。

    優先 `compiled_time`（`board_export.build_state` 寫入的統計截止時間），
    其次 `report_time`。兩者皆無時回 `None`，由呼叫端當場失敗——
    **沒有截止時間就不該建立驗證**。
    """
    for field in ("compiled_time", "report_time"):
        value = snapshot.get(field)
        if value:
            return str(value), f"snapshot.{field}"
    return None, "unavailable"


def _regenerate(snapshot: dict, event: str) -> str:
    """以今日程式碼、鎖定同一份快照重跑 composer。

    刻意走 `board_export.build_opening_narrative`（規則式開頭）而不是 LLM 潤飾：
    回溯驗證要的是**可重現**，同一份輸入每次必須得到同一份輸出。LLM 開頭段每次
    都不一樣，會讓「差異」失去意義。這個選擇會在比較報告上以差異的形式被看見，
    不是被藏起來。
    """
    from backend.services import board_export
    from backend.services.report_composer import compose_markdown

    return compose_markdown(
        snapshot, narrative=board_export.build_opening_narrative(snapshot)
    )


def cmd_historical_replay(args: argparse.Namespace) -> int:
    """以既有保存資料跑一次歷史回溯驗證。

    每個報次一個 `validation_run_id`，因為「鎖定的資料截止時間」是逐報不同的，
    而截止時間是本階段要求 2 的主體——一個 run 掛多個截止時間就等於沒鎖。
    """
    snapshot_dir = (
        Path(args.snapshot_dir)
        if args.snapshot_dir
        else _resolve_event_dir(DEFAULT_SNAPSHOT_ROOT, args.event)
    )
    if snapshot_dir is None or not snapshot_dir.exists():
        print(
            f"找不到事件「{args.event}」的快照資料夾（預設在 {DEFAULT_SNAPSHOT_ROOT}）。",
            file=sys.stderr,
        )
        return 2

    preserved_dir: Optional[Path]
    if args.preserved_dir:
        preserved_dir = Path(args.preserved_dir)
    else:
        event_dir = _resolve_event_dir(DEFAULT_PRESERVED_ROOT, args.event)
        preserved_dir = (event_dir / "_db_output") if event_dir else None

    manual_dir = Path(args.manual_dir) if args.manual_dir else None

    snapshots = sorted(snapshot_dir.glob("seq_*.json"))
    if not snapshots:
        print(f"{snapshot_dir} 底下沒有 seq_*.json 快照。", file=sys.stderr)
        return 2

    results: list[dict] = []
    for snapshot_path in snapshots:
        seq = _snapshot_seq(snapshot_path)
        if seq is None:
            print(f"[skip] 檔名認不出報次：{snapshot_path.name}", file=sys.stderr)
            continue
        if args.seq and seq not in args.seq:
            continue
        result = _replay_one(
            args, snapshot_path, seq, preserved_dir, manual_dir
        )
        if result is not None:
            results.append(result)

    if not results:
        print("沒有任何報次完成回溯。", file=sys.stderr)
        return 1

    print(
        f"完成 {len(results)} 個報次的{pv.MODE_LABELS[pv.MODE_HISTORICAL_REPLAY]}"
        f"（事件：{args.event}；快照來源：{snapshot_dir}）。"
    )
    for item in results:
        print(f"  - 第{item['report_seq']:02d}報 {item['validation_run_id']} → {item['out_dir']}")
    print(
        "\n⚠ 本次結果只能標示為「"
        + pv.MODE_LABELS[pv.MODE_HISTORICAL_REPLAY]
        + "」。"
        + pv.MODE_DISCLAIMERS[pv.MODE_HISTORICAL_REPLAY]
    )
    return 0


def _replay_one(
    args: argparse.Namespace,
    snapshot_path: Path,
    seq: int,
    preserved_dir: Optional[Path],
    manual_dir: Optional[Path],
) -> Optional[dict]:
    snapshot = json.loads(_read_text(snapshot_path))
    data_cutoff, cutoff_source = _cutoff_of(snapshot)
    if data_cutoff is None:
        print(
            f"[skip] {snapshot_path.name} 沒有 compiled_time／report_time，"
            "無法鎖定資料截止時間。",
            file=sys.stderr,
        )
        return None

    digest = pv.digest_files([snapshot_path])
    validation_run_id = args.run_id_template.format(
        event=args.event, seq=seq
    )
    pv.create_run(
        validation_run_id,
        mode=pv.MODE_HISTORICAL_REPLAY,
        event_key=args.event,
        report_seq=seq,
        data_cutoff=data_cutoff,
        cutoff_source=f"{cutoff_source}（{snapshot_path.name}）",
        snapshot_digest=digest["digest"],
        snapshot_ref=json.dumps(digest["files"], ensure_ascii=False),
        notes=args.notes,
        db_path=args.db,
    )

    # ① 事件當時保存下來的系統版（若有）。當時的產出時間沒有被記錄下來，
    #    所以 started_at／completed_at 留空——填一個檔案 mtime 冒充「產報耗時」
    #    才是造假。
    preserved_path = (
        (preserved_dir / f"seq_{seq:02d}.md") if preserved_dir else None
    )
    if preserved_path and preserved_path.exists():
        pv.register_version(
            validation_run_id,
            side=pv.SIDE_AI,
            variant="preserved",
            label="事件當時保存的系統產出版",
            author_kind=pv.AUTHOR_SYSTEM,
            content=_read_text(preserved_path),
            source_ref=preserved_path.as_posix(),
            event_key=args.event, report_seq=seq,
            data_cutoff=data_cutoff, snapshot_digest=digest["digest"],
            db_path=args.db,
        )
        preserved_version = f"{validation_run_id}::{pv.SIDE_AI}::preserved"
    else:
        pv.register_version(
            validation_run_id,
            side=pv.SIDE_AI,
            variant="preserved",
            presence=pv.PRESENCE_ABSENT,
            absent_reason=(
                f"事件當時的系統產出版未保存於 {preserved_path}"
                if preserved_path
                else "未指定保存版目錄"
            ),
            author_kind=pv.AUTHOR_SYSTEM,
            event_key=args.event, report_seq=seq,
            data_cutoff=data_cutoff, snapshot_digest=digest["digest"],
            db_path=args.db,
        )
        preserved_version = f"{validation_run_id}::{pv.SIDE_AI}::preserved"

    # ② 以今日程式碼、鎖同一份快照重新產出。這一邊的起訖時間是**真的量到的**。
    started_at = iso_now()
    reproduced = _regenerate(snapshot, args.event)
    completed_at = iso_now()
    pv.register_version(
        validation_run_id,
        side=pv.SIDE_AI,
        variant="reproduced",
        label="以現行程式碼重跑同一份快照",
        author_kind=pv.AUTHOR_SYSTEM,
        content=reproduced,
        started_at=started_at,
        completed_at=completed_at,
        source_ref=snapshot_path.as_posix(),
        event_key=args.event, report_seq=seq,
        data_cutoff=data_cutoff, snapshot_digest=digest["digest"],
        db_path=args.db,
    )
    reproduced_version = f"{validation_run_id}::{pv.SIDE_AI}::reproduced"

    # ③ 人工版。有就登錄，沒有就明確標缺席並寫下為什麼——
    #    「沒有人工版」是本階段最重要的一項事實，不能用空白帶過。
    manual_path = (manual_dir / f"seq_{seq:02d}.md") if manual_dir else None
    manual_version: Optional[str] = None
    if manual_path and manual_path.exists():
        # 事後補件要用**新的 variant**。第一次回溯已經把 `handwritten` 登錄成
        # 「缺席」，而版本是 append-only——同一個 version id 換內容會被拒絕，
        # 於是文件寫的「人工版補到手時同一行指令補上」原本根本跑不動
        # （階段 9 外部程式審查 M-12）。缺席那筆保留不動：它是「當時真的沒有」
        # 這個事實本身，不該被後來的補件抹掉。
        variant = "handwritten"
        for existing in pv.list_versions(validation_run_id, db_path=args.db):
            if (
                existing["side"] == pv.SIDE_MANUAL
                and existing["variant"] == "handwritten"
                and existing["presence"] == pv.PRESENCE_ABSENT
            ):
                variant = "handwritten-backfill"
                break
        manual_version = pv.register_version(
            validation_run_id,
            side=pv.SIDE_MANUAL,
            variant=variant,
            label="承辦人人工版",
            author_kind=pv.AUTHOR_HUMAN,
            author=args.manual_author,
            content=_read_text(manual_path),
            started_at=args.manual_started_at,
            completed_at=args.manual_completed_at,
            source_ref=manual_path.as_posix(),
            event_key=args.event, report_seq=seq,
            data_cutoff=data_cutoff, snapshot_digest=digest["digest"],
            db_path=args.db,
        )
    else:
        manual_version = pv.register_version(
            validation_run_id,
            side=pv.SIDE_MANUAL,
            variant="handwritten",
            presence=pv.PRESENCE_ABSENT,
            absent_reason=(
                args.manual_absent_reason
                or (
                    "本專案未保存本事件的人工版處置報告與人工端作業計時；"
                    "因此人工×AI 的逐欄比對本次不成立，只能做系統端回溯。"
                )
            ),
            author_kind=pv.AUTHOR_HUMAN,
            event_key=args.event, report_seq=seq,
            data_cutoff=data_cutoff, snapshot_digest=digest["digest"],
            db_path=args.db,
        )

    # ④ 比對。人工版缺席時仍然要跑一次——那一次會落成 `comparable=0`
    #    並寫下理由，讓「不可比」本身成為證據，而不是一片空白。
    pv.run_comparison(
        validation_run_id,
        baseline_version_id=preserved_version,
        candidate_version_id=reproduced_version,
        db_path=args.db,
    )
    pv.run_comparison(
        validation_run_id,
        baseline_version_id=manual_version,
        candidate_version_id=reproduced_version,
        db_path=args.db,
    )

    # ⑤ 最終核可結果。正式簽核流程尚未上線，所以誠實記 `not_submitted`。
    pv.record_decision(
        validation_run_id,
        decision=args.decision,
        decided_by=args.decided_by,
        reason=args.decision_reason,
        db_path=args.db,
    )

    written = validation_report.write_report(
        validation_run_id, out_root=Path(args.out_root), db_path=args.db
    )
    return {
        "validation_run_id": validation_run_id,
        "report_seq": seq,
        "out_dir": written["out_dir_display"],
    }


# ── 平行演練（階段 10）─────────────────────────────────────────
#
# 與 `historical-replay` 的差別：回溯是「一行指令跑完」，因為兩邊的成品都已經存在；
# 演練**必須停下來等人**，所以拆成五個步驟，每一步跑完都告訴你下一個動作是誰的。


def _drill_run(args: argparse.Namespace) -> dict:
    run = pv.get_run(args.run, db_path=args.db)
    if run is None:
        raise pv.ValidationError(f"查無演練 {args.run}；請先跑 drill-prepare。")
    if run["mode"] not in pv.PARALLEL_MODES:
        raise pv.ValidationError(
            f"{args.run} 的模式是 {run['mode']!r}，不是平行演練場次"
            f"（{'、'.join(pv.PARALLEL_MODES)}）。"
        )
    return run


def _print_next_action(args: argparse.Namespace) -> None:
    from backend.services import validation_drill as vd

    status = vd.drill_status(
        args.run,
        work_root=args.work_root,
        out_root=args.out_root,
        db_path=args.db,
    )
    print()
    print(vd.render_status_text(status))


def cmd_drill_prepare(args: argparse.Namespace) -> int:
    """備場：凍結輸入、鎖定截止時間、產出題目本／紀錄表／操作清單。"""
    from backend.services import validation_drill as vd

    validation_run_id = args.run or f"VAL-DRILL-{args.event}-{args.report_seq:02d}"
    result = vd.prepare_drill(
        validation_run_id=validation_run_id,
        mode=args.mode,
        event=args.event,
        report_seq=args.report_seq,
        export_dir=args.export_dir,
        work_root=args.work_root,
        notes=args.notes,
        db_path=args.db,
    )
    print(f"已備妥演練 {result['validation_run_id']}（{result['mode_label']}）")
    print(f"  事件／報次：{result['event']} 第 {result['report_seq']} 報")
    print(f"  鎖定資料截止時間：{result['data_cutoff']}")
    print(f"  截止時間取自：{result['cutoff_source']}")
    print(f"  凍結輸入：{result['frozen_file_count']} 檔，指紋 {result['snapshot_digest']}")
    for name in ("runbook", "brief", "manual_record", "ai"):
        print(f"  {name}: {result['paths'][name]}")
    args.run = result["validation_run_id"]
    _print_next_action(args)
    return 0


def cmd_drill_ai(args: argparse.Namespace) -> int:
    """以凍結輸入跑正式的看板 DB 回溯產報，把產物登錄成 AI 版並封存。

    產物**導到演練目錄**：這條路徑預設會覆寫版控中的測試 fixture 與事件當時保存
    的系統版，而後者正是歷史回溯的基準（見 `board_replay_generate.generate` 的說明）。
    """
    from backend.scripts import board_replay_generate
    from backend.services import board_export
    from backend.services import validation_drill as vd

    run = _drill_run(args)
    event = run["event_key"]
    seq = int(run["report_seq"])
    paths = vd.drill_paths(args.run, work_root=args.work_root, report_seq=seq)

    problems = vd.verify_input_digest(paths["input_digest"], paths["frozen_tables"])
    if problems:
        print(
            "凍結輸入與指紋不符，拒絕產出 AI 版"
            "（用被改過的輸入產報，比對結論就不成立）：",
            file=sys.stderr,
        )
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 2

    tables = board_export.load_tables(paths["frozen_tables"])
    state_path, md_path, docx_path = board_replay_generate.generate(
        tables,
        event,
        seq,
        docx=args.docx,
        cutoff_iso=run.get("data_cutoff"),
        source_label="演練凍結看板快照",
        validation_run_id=args.run,
        state_dir=paths["ai"],
        output_dir=paths["ai"],
        # 量測列自己一個 id：沿用 `BOARD-<event>-<seq>` 會蓋掉先前回溯那一次的
        # 耗時與 fallback 紀錄，兩場就分不開了。
        workflow_run_id=f"BOARD-{event}-{seq:02d}-{args.run}",
    )

    registered = [
        version
        for version in pv.list_versions(args.run, db_path=args.db)
        if version["side"] == pv.SIDE_AI
        and version["presence"] == pv.PRESENCE_PRESENT
    ]
    if not registered:
        print(
            "產報完成，但 AI 版沒有登錄成功（帳上應留有一筆缺席版本與原因）。"
            "請看上面的 [warn] 訊息。",
            file=sys.stderr,
        )
        return 1

    print(f"AI 版已產出並封存：{vd._rel_to_root(md_path)}")
    print(f"  中介狀態：{vd._rel_to_root(state_path)}")
    if docx_path:
        print(f"  docx：{vd._rel_to_root(docx_path)}")
    print(f"  登錄版本：{'、'.join(v['version_id'] for v in registered)}")
    print("  ⚠ 演練期間**不得**把這份產物提供給人工組。")
    _print_next_action(args)
    return 0


def cmd_drill_manual(args: argparse.Namespace) -> int:
    """登錄人工組交回的報告與紀錄表。

    **人工端的時間一律來自紀錄表**。這支指令沒有任何一個參數可以指定開始／完成
    時間，也不會去讀檔案的 mtime——那兩個時間只有動手的人知道。
    """
    from backend.services import validation_drill as vd

    run = _drill_run(args)
    seq = int(run["report_seq"])
    paths = vd.drill_paths(args.run, work_root=args.work_root, report_seq=seq)
    record_path = Path(args.record) if args.record else paths["manual_record"]
    report_path = Path(args.report) if args.report else paths["manual_report"]

    if not record_path.exists():
        print(f"找不到人工紀錄表：{record_path}", file=sys.stderr)
        return 2
    if not report_path.exists():
        print(
            f"找不到人工版報告：{report_path}\n"
            "（人工組尚未交卷時本來就不該執行這一步。）",
            file=sys.stderr,
        )
        return 2

    record = vd.load_manual_record(record_path)
    body = _read_text(report_path)
    if not body.strip():
        print(f"人工版報告是空的：{report_path}", file=sys.stderr)
        return 2

    # 紀錄表宣告的場次必須與這一場逐項相符（階段 10 外部程式審查 H-03）。
    # 原本只比 `validation_run_id`，而且**有填才比**：刪掉那一行，別場的作者與
    # 時間就能整份掛過來，報告照樣宣稱是本場次的人工作業。
    mismatches = []
    for declared, expected, label in (
        (record.get("validation_run_id"), args.run, "驗證編號"),
        (record.get("event"), run.get("event_key"), "事件"),
        (record.get("report_seq"), seq, "報次"),
    ):
        if str(declared).strip() != str(expected).strip():
            mismatches.append(f"{label}：紀錄表寫 {declared!r}，本場次是 {expected!r}")
    declared_cutoff = record.get("data_cutoff")
    if declared_cutoff and str(declared_cutoff).strip() != str(
        run.get("data_cutoff") or ""
    ).strip():
        mismatches.append(
            f"資料截止時間：紀錄表寫 {declared_cutoff!r}，"
            f"本場次鎖定 {run.get('data_cutoff')!r}"
        )
    if mismatches:
        print(
            "人工紀錄表與本場次對不上，拒絕登錄（很可能拿錯了場次的表單）：\n  - "
            + "\n  - ".join(mismatches),
            file=sys.stderr,
        )
        return 2

    version_id = pv.register_version(
        args.run,
        side=pv.SIDE_MANUAL,
        variant=args.variant,
        label="人工組演練作業版",
        author_kind=pv.AUTHOR_HUMAN,
        author=record["author"],
        content=body,
        started_at=record["started_at"],
        completed_at=record["completed_at"],
        source_ref=report_path.as_posix(),
        event_key=run.get("event_key"),
        report_seq=seq,
        # 這兩個欄位是「這份人工版真的走過人工紀錄表」的證據。
        # 少了它們，通用的 register 指令就能偽造一份人工版（H-01）。
        registration_kind=pv.REGISTRATION_DRILL_MANUAL,
        record_sha256=record["record_sha256"],
        db_path=args.db,
    )

    # 介入紀錄要冪等：重跑這支指令不該讓筆數翻倍（同一份表單重登錄是常見操作）。
    existing = {
        (item.get("intervention_type"), item.get("reason"), item.get("target"))
        for item in pv.list_interventions(args.run, db_path=args.db)
    }
    added = 0
    for item in record["interventions"]:
        key = (item["intervention_type"], item["reason"], item["target"])
        if key in existing:
            continue
        pv.record_intervention(
            args.run,
            intervention_type=item["intervention_type"],
            reason=item["reason"],
            actor=item["actor"],
            target=item["target"],
            detail=item["detail"],
            occurred_at=item["occurred_at"],
            db_path=args.db,
        )
        existing.add(key)
        added += 1

    hours, remainder = divmod(record["duration_seconds"], 3600)
    print(f"人工版已登錄：{version_id}")
    print(f"  作業人員：{record['author']}")
    print(f"  起訖：{record['started_at']} → {record['completed_at']}")
    print(f"  人工端耗時：{hours} 小時 {remainder // 60} 分（由紀錄表計算，非系統推估）")
    print(f"  人工介入：紀錄表 {len(record['interventions'])} 筆，本次新增 {added} 筆")
    if record["references"]:
        print(f"  參考資料：{'、'.join(record['references'])}")
    _print_next_action(args)
    return 0


def cmd_drill_status(args: argparse.Namespace) -> int:
    from backend.services import validation_drill as vd

    status = vd.drill_status(
        args.run, work_root=args.work_root, out_root=args.out_root, db_path=args.db
    )
    if args.json:
        with io.open(sys.stdout.fileno(), "w", encoding="utf-8", closefd=False) as out:
            json.dump(status, out, ensure_ascii=False, indent=2)
            out.write("\n")
    else:
        print(vd.render_status_text(status))
    return 0


def cmd_drill_finalize(args: argparse.Namespace) -> int:
    """人工版與 AI 版都在了 → 比對 → 產出比較報告。

    比對方向固定 **基準＝人工版、受測＝AI 版**，所以 `missing` 讀作「AI 漏填」、
    `extra` 讀作「AI 額外生成」。方向反過來會讓同一份結果講出相反的故事。
    """

    run = _drill_run(args)
    versions = pv.list_versions(args.run, db_path=args.db)
    present = {
        side: [
            version
            for version in versions
            if version["side"] == side
            and version["presence"] == pv.PRESENCE_PRESENT
        ]
        for side in pv.SIDES
    }
    missing_sides = [side for side, items in present.items() if not items]
    if missing_sides:
        print(
            "尚不能結案：缺少 " + "、".join(missing_sides) + " 版。\n"
            "（人工版缺席時**不得**產出比較報告——那會變成一份標著「平行演練」"
            "卻沒有人工那一邊的報告。）",
            file=sys.stderr,
        )
        _print_next_action(args)
        return 1

    def _pick(side: str, override: Optional[str]) -> dict:
        items = present[side]
        if override:
            for item in items:
                if item["version_id"] == override:
                    return item
            raise pv.ValidationError(f"{side} 沒有這個版本：{override}")
        if len(items) > 1:
            raise pv.ValidationError(
                f"{side} 有多份版本（{'、'.join(i['version_id'] for i in items)}），"
                f"請用 --{side}-version 指定要比哪一份。"
            )
        return items[0]

    baseline = _pick(pv.SIDE_MANUAL, args.manual_version)
    candidate = _pick(pv.SIDE_AI, args.ai_version)

    record = pv.run_comparison(
        args.run,
        baseline_version_id=baseline["version_id"],
        candidate_version_id=candidate["version_id"],
        db_path=args.db,
    )
    if not record["comparable"]:
        print(f"不可比：{record['not_comparable_reason']}", file=sys.stderr)
        return 1
    print(
        f"比對完成 {record['comparison_id']}："
        f"相同 {record['same_count']}、不同 {record['different_count']}、"
        f"缺漏（AI 漏填）{record['missing_count']}、"
        f"額外生成 {record['extra_count']}、"
        f"不可比 {record['not_comparable_count']}"
    )

    written = validation_report.write_report(
        args.run, out_root=Path(args.out_root), db_path=args.db
    )
    print(f"已產出 {written['out_dir_display']}（{written['finding_rows']} 筆逐欄判定）")
    for name in written["files"]:
        print(f"  - {name}")
    print(
        "\n⚠ 本次結果只能標示為「"
        + pv.MODE_LABELS[run["mode"]]
        + "」。"
        + pv.MODE_DISCLAIMERS[run["mode"]]
    )
    _print_next_action(args)
    return 0


# ── 個別動作 ────────────────────────────────────────────────────


def cmd_create(args: argparse.Namespace) -> int:
    digest = pv.digest_files(args.snapshot or [])
    run_id = pv.create_run(
        args.run,
        mode=args.mode,
        event_key=args.event,
        report_seq=args.report_seq,
        data_cutoff=args.data_cutoff,
        cutoff_source=args.cutoff_source,
        snapshot_digest=digest["digest"] if args.snapshot else None,
        snapshot_ref=(
            json.dumps(digest["files"], ensure_ascii=False) if args.snapshot else None
        ),
        notes=args.notes,
        db_path=args.db,
    )
    print(run_id)
    return 0


def cmd_register(args: argparse.Namespace) -> int:
    content = None
    if args.file:
        content = _read_text(Path(args.file))
    version_id = pv.register_version(
        args.run,
        side=args.side,
        variant=args.variant,
        content=content,
        presence=(pv.PRESENCE_ABSENT if args.absent else pv.PRESENCE_PRESENT),
        absent_reason=args.absent_reason,
        label=args.label,
        author_kind=args.author_kind,
        author=args.author,
        started_at=args.started_at,
        completed_at=args.completed_at,
        run_id=args.pipeline_run_id,
        source_ref=args.file,
        event_key=args.event,
        report_seq=args.report_seq,
        data_cutoff=args.data_cutoff,
        snapshot_digest=args.snapshot_digest,
        db_path=args.db,
    )
    print(version_id)
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    record = pv.run_comparison(
        args.run,
        baseline_version_id=args.baseline,
        candidate_version_id=args.candidate,
        db_path=args.db,
    )
    if not record["comparable"]:
        print(f"不可比：{record['not_comparable_reason']}")
        return 0
    print(
        f"{record['comparison_id']}："
        f"相同 {record['same_count']}、不同 {record['different_count']}、"
        f"缺漏 {record['missing_count']}、額外生成 {record['extra_count']}"
    )
    return 0


def cmd_intervene(args: argparse.Namespace) -> int:
    intervention_id = pv.record_intervention(
        args.run,
        intervention_type=args.type,
        reason=args.reason,
        actor=args.actor,
        target=args.target,
        detail=args.detail,
        db_path=args.db,
    )
    print(intervention_id)
    return 0


def cmd_decide(args: argparse.Namespace) -> int:
    record = pv.record_decision(
        args.run,
        decision=args.decision,
        decided_by=args.decided_by,
        reason=args.reason,
        db_path=args.db,
    )
    print(json.dumps(record, ensure_ascii=False))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    written = validation_report.write_report(
        args.run, out_root=Path(args.out_root), db_path=args.db
    )
    print(f"已產出 {written['out_dir_display']}／（{written['finding_rows']} 筆逐欄判定）")
    for name in written["files"]:
        print(f"  - {name}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_root) / args.run if args.run else Path(args.dir)
    problems = validation_report.check_report(out_dir)
    if problems:
        print(f"{out_dir} 檢查未通過：", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print(f"OK：{out_dir} 自洽（checksums 相符、逐欄筆數與 manifest 一致、模式標籤未被改）。")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    summary = validation_report.summarize_all(
        out_root=Path(args.out_root), db_path=args.db
    )
    with io.open(sys.stdout.fileno(), "w", encoding="utf-8", closefd=False) as out:
        json.dump(summary, out, ensure_ascii=False, indent=2)
        out.write("\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="人工×AI 平行驗證工具（階段 9）")
    parser.add_argument("--db", default=None, help="sqlite 路徑（預設同報告帳本）")
    parser.add_argument(
        "--out-root",
        default=str(validation_report.DEFAULT_OUT_ROOT),
        help="比較報告輸出根目錄",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    replay = sub.add_parser(
        "historical-replay",
        help="以既有保存資料跑一次歷史回溯驗證（建 run→鎖截止→雙版本→比對→產報告）",
    )
    replay.add_argument("--event", required=True, help="事件名關鍵字，如 巴威")
    replay.add_argument("--snapshot-dir", default=None, help="seq_NN.json 快照資料夾")
    replay.add_argument("--preserved-dir", default=None, help="當時保存的系統版 md 資料夾")
    replay.add_argument("--manual-dir", default=None, help="人工版 md 資料夾（有才給）")
    replay.add_argument("--manual-author", default=None)
    replay.add_argument("--manual-started-at", default=None)
    replay.add_argument("--manual-completed-at", default=None)
    replay.add_argument("--manual-absent-reason", default=None)
    replay.add_argument("--seq", type=int, nargs="*", default=None, help="只跑這幾報")
    replay.add_argument(
        "--run-id-template", default="VAL-REPLAY-{event}-{seq:02d}",
        help="validation_run_id 樣板（可用 {event} 與 {seq}）",
    )
    # 回溯**不得**在這裡直接核可：核可是對比對結果的人工判斷，不是一支批次
    # 指令的副作用（階段 9 外部程式審查 H-11）。要記核可請跑完再用 `decide`
    # 子命令，那裡有完整守門（須已比對、有可比結果、有決定者與理由）。
    replay.add_argument(
        "--decision", default="not_submitted",
        choices=[d for d in pv.DECISIONS if d != "approved"],
    )
    replay.add_argument("--decided-by", default=None)
    replay.add_argument("--decision-reason", default=None)
    replay.add_argument("--notes", default=None)
    replay.set_defaults(func=cmd_historical_replay)

    # ── 平行演練（階段 10）──────────────────────────────────────
    def _with_work_root(parser_obj):
        parser_obj.add_argument("--run", required=True)
        parser_obj.add_argument(
            "--work-root", default=None,
            help=f"演練工作目錄根（預設 {validation_drill.DEFAULT_WORK_ROOT}）",
        )
        return parser_obj

    prepare = sub.add_parser(
        "drill-prepare",
        help="備一場人工×AI 平行演練（凍結輸入、鎖截止時間、產出題目本與紀錄表）",
    )
    prepare.add_argument("--run", default=None, help="不給則用 VAL-DRILL-<事件>-<報次>")
    prepare.add_argument(
        "--mode", default=pv.MODE_DRILL, choices=list(pv.PARALLEL_MODES),
        help="drill＝模擬演練（用既有看板快照當題目）；live_parallel＝真實事件當下",
    )
    prepare.add_argument("--event", required=True, help="看板事件名（含此字串即可）")
    prepare.add_argument("--report-seq", type=int, required=True)
    prepare.add_argument(
        "--export-dir", default=str(board_export.DEFAULT_EXPORT_DIR),
        help="看板 41 表 TSV 來源目錄（會被位元凍結一份到演練目錄）",
    )
    prepare.add_argument("--work-root", default=None)
    prepare.add_argument("--notes", default=None)
    prepare.set_defaults(func=cmd_drill_prepare)

    drill_ai = _with_work_root(
        sub.add_parser("drill-ai", help="以凍結輸入跑正式產報，登錄並封存 AI 版")
    )
    drill_ai.add_argument("--docx", action="store_true")
    drill_ai.set_defaults(func=cmd_drill_ai)

    drill_manual = _with_work_root(
        sub.add_parser("drill-manual", help="登錄人工組交回的報告與紀錄表")
    )
    drill_manual.add_argument("--record", default=None, help="人工紀錄表路徑（預設演練目錄內）")
    drill_manual.add_argument("--report", default=None, help="人工版報告路徑（預設演練目錄內）")
    drill_manual.add_argument(
        "--variant", default="handwritten",
        help="同一場演練若有第二位作業人員，用不同的 variant 分開",
    )
    drill_manual.set_defaults(func=cmd_drill_manual)

    drill_status = _with_work_root(
        sub.add_parser("drill-status", help="這場演練走到哪了、下一個動作是誰要做什麼")
    )
    drill_status.add_argument("--json", action="store_true")
    drill_status.set_defaults(func=cmd_drill_status)

    finalize = _with_work_root(
        sub.add_parser("drill-finalize", help="比對人工版↔AI 版並產出比較報告")
    )
    finalize.add_argument("--manual-version", default=None)
    finalize.add_argument("--ai-version", default=None)
    finalize.set_defaults(func=cmd_drill_finalize)

    create = sub.add_parser("create", help="建立一次驗證並鎖定資料截止時間")
    create.add_argument("--run", default=None, help="指定 validation_run_id（不給則自動產生）")
    create.add_argument("--mode", required=True, choices=pv.MODES)
    create.add_argument("--event", default=None)
    create.add_argument("--report-seq", type=int, default=None)
    create.add_argument("--data-cutoff", required=True)
    create.add_argument("--cutoff-source", default=None)
    create.add_argument("--snapshot", nargs="*", default=None, help="輸入快照檔（算指紋）")
    create.add_argument("--notes", default=None)
    create.set_defaults(func=cmd_create)

    register = sub.add_parser("register", help="登錄一份版本（人工版或 AI 版）")
    register.add_argument("--run", required=True)
    register.add_argument("--side", required=True, choices=pv.SIDES)
    register.add_argument("--variant", required=True)
    register.add_argument("--file", default=None, help="版本內容檔（Markdown）")
    register.add_argument("--absent", action="store_true", help="這一份不存在")
    register.add_argument("--absent-reason", default=None)
    register.add_argument("--label", default=None)
    register.add_argument(
        "--author-kind", default=None, choices=[pv.AUTHOR_HUMAN, pv.AUTHOR_SYSTEM]
    )
    register.add_argument("--author", default=None)
    register.add_argument("--started-at", default=None)
    register.add_argument("--completed-at", default=None)
    register.add_argument("--pipeline-run-id", default=None, help="對應的正式產報 run_id")
    register.add_argument("--event", default=None, help="宣告此版本屬於哪個事件")
    register.add_argument("--report-seq", type=int, default=None, help="宣告報次")
    register.add_argument("--data-cutoff", default=None, help="宣告資料截止時間")
    register.add_argument("--snapshot-digest", default=None, help="宣告輸入快照指紋")
    register.set_defaults(func=cmd_register)

    compare = sub.add_parser("compare", help="比對兩份版本")
    compare.add_argument("--run", required=True)
    compare.add_argument("--baseline", required=True)
    compare.add_argument("--candidate", required=True)
    compare.set_defaults(func=cmd_compare)

    intervene = sub.add_parser("intervene", help="記錄一次人工介入與原因")
    intervene.add_argument("--run", required=True)
    intervene.add_argument("--type", required=True, choices=pv.INTERVENTION_TYPES)
    intervene.add_argument("--reason", required=True)
    intervene.add_argument("--actor", default=None)
    intervene.add_argument("--target", default=None)
    intervene.add_argument("--detail", default=None)
    intervene.set_defaults(func=cmd_intervene)

    decide = sub.add_parser("decide", help="記錄最終核可結果")
    decide.add_argument("--run", required=True)
    decide.add_argument("--decision", required=True, choices=pv.DECISIONS)
    decide.add_argument("--decided-by", default=None)
    decide.add_argument("--reason", default=None)
    decide.set_defaults(func=cmd_decide)

    report = sub.add_parser("report", help="產出比較報告與 evidence manifest")
    report.add_argument("--run", required=True)
    report.set_defaults(func=cmd_report)

    check = sub.add_parser("check", help="驗證產物是否自洽（CI 用，不碰活資料）")
    check.add_argument("--run", default=None)
    check.add_argument("--dir", default=None)
    check.set_defaults(func=cmd_check)

    listing = sub.add_parser("list", help="列出所有驗證（依模式分組統計）")
    listing.set_defaults(func=cmd_list)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "check" and not (args.run or args.dir):
        parser.error("check 需要 --run 或 --dir")
    try:
        return int(args.func(args))
    except validation_drill.DrillError as exc:
        print(f"演練場次不成立：{exc}", file=sys.stderr)
        return 2
    except pv.ValidationError as exc:
        print(f"驗證資料不合法：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
