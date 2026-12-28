"""DB 驅動回溯產報 CLI（災情看板匯出 → 處置報告 Markdown）。

從 `backend/data/board_export/*.tsv`（災情看板資料庫匯出）讀取某事件的某報次，組成
report_composer 吃得下的 state，呼叫 compose_markdown() 產出 AI 版處置報告 Markdown，
並另存中介 state JSON 供稽核 / 重跑。

與 `backend/scripts/replay_generate.py` 的差別：
    - replay_generate：來源是「人工版抽出的 golden xlsx」（常抽不完整）。
    - 本腳本：來源是「資料庫原始匯出」，內容 100% 來自 DB（報次=statusheader、災情=eventdetail、
      天氣=rain/wind），不需碰人工版報告。

用法：
    python -m backend.scripts.board_replay_generate --event 山陀兒 --seq 1
    python -m backend.scripts.board_replay_generate --event 山陀兒 --all
    python -m backend.scripts.board_replay_generate --event 山陀兒 --seq 21 --from-db
        （直讀看板 MySQL；連線字串取 EOC_BOARD_DB_URL 或 --db-url，見遠端設定說明）
    python -m backend.scripts.board_replay_generate --event 山陀兒 --seq 21 --from-db --docx
        （md 產完順手套 Word 範本，輸出 seq_NN.docx 到同一個 _db_output 資料夾）

⚠ 信任邊界（階段 6 code review H-05）
--------------------------------------
本腳本是**維運／開發工具**，直接呼叫 renderer，**不經發布閘**
（`backend/services/publication_gate.py`），因此可以產出與正式公文同格式的 DOCX。

這是刻意的：它需要 DB 憑證、由人在主機上執行，屬於受信任邊界。但這個邊界只有在
下列條件成立時才站得住，部署時必須確認：

1. **dashboard／服務帳號不得有執行本腳本的權限**（不可從 HTTP 端點、排程或
   任何自動化流程間接呼叫）。
2. 它的產出目錄**不得**被當成正式公文的交付來源——正式交付只走
   `/api/report-docx` 的發布閘＋`/api/board/download` 的交付憑證。

要在網頁上產報，請走 `/api/board/generate`（一律加浮水印、存隔離目錄的草稿）
或 `/api/report-docx`（人工核可後的正式版）。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.scripts._safe_paths import (  # noqa: E402
    explicit_output_dir,
    resolve_under,
    safe_child,
    sequence_filename,
    validate_component,
)
from backend.services import board_export  # noqa: E402
from backend.services.report_composer import (  # noqa: E402
    collect_report_sources,
    compose_markdown,
)
from backend.utils.public_errors import public_reason  # noqa: E402

EVENT_DIR = ROOT / "歷年處置報告_依事件"


def _find_event_dir(event: str) -> Path:
    """找事件輸出資料夾（名稱含 event）；找不到則用「<event>」。"""
    event_name = validate_component(event, label="event")
    if EVENT_DIR.exists():
        for d in EVENT_DIR.iterdir():
            if d.is_dir() and event_name in d.name:
                return resolve_under(d, EVENT_DIR, label="event directory")
    return safe_child(EVENT_DIR, event_name, label="event")


def _build_narrative(state: dict, event: str):
    """壹開頭概述段。**預設＝B 版規則式開頭**（board_export.build_opening_narrative，
    確定性、與本文同數字、不杜撰）；僅在明確設 `LLM_PROVIDER`（如 gemini）時才改走 LLM 潤飾，
    LLM 失敗（配額/逾時/不可用）亦 fallback 回 B 版規則開頭（不中斷、確定性數字不受影響）。

    LLM 路徑重用 a5_drafting_specialist._generate_narrative（含不杜撰護欄、交通/重要即時訊息
    去優先、cap 10 事件）；provider/key 由既有 LLM_PROVIDER + GEMINI_API_KEY 機制決定。
    """
    if not os.getenv("LLM_PROVIDER"):
        return board_export.build_opening_narrative(state)
    try:
        from backend.agents.a5_drafting_specialist import _generate_narrative
        # DEVLOG-051 起回傳 (narrative, opening_source)；本腳本只需 narrative，行為不變
        narrative, _ = _generate_narrative(state.get("raw_evidence") or [], event)
        return narrative
    except Exception as exc:  # LLM 不可用/配額/逾時 → B 版規則開頭
        print(f"[warn] 壹開頭潤飾段產生失敗，改 B 版規則開頭：{exc}", file=sys.stderr)
        return board_export.build_opening_narrative(state)


def _source_label(failover_meta: dict | None) -> str:
    """依資料載入來源給檔名用的中文標籤：看板DB 直連 vs 離線快照（TSV）。"""
    if failover_meta and failover_meta.get("source_used") == "db":
        return "看板DB"
    return "離線快照"


def _sanitize(part: str) -> str:
    """去掉 Windows/POSIX 檔名不允許或易出錯的字元（\\ / : * ? " < > | 及空白）。"""
    return re.sub(r'[\\/:*?"<>|\s]+', "", (part or "").strip())


def _build_docx_name(event: str, seq: int, cutoff_iso: str | None,
                     source_label: str) -> str:
    """組出承辦友善檔名：YYYYMMDD_HHMM_事件名_第NN報_來源.docx。

    cutoff_iso 取自 report_cutoffs 的統計截止時間（如 2024-10-02T14:00:00+08:00）。
    缺時間時退回只帶事件/報次/來源，仍可產出（不因缺時間而中斷）。
    """
    stamp = ""
    if cutoff_iso:
        date_part = cutoff_iso[:10].replace("-", "")          # 20241002
        time_part = cutoff_iso[11:16].replace(":", "")        # 1400
        stamp = f"{date_part}_{time_part}_" if (date_part and time_part) else (
            f"{date_part}_" if date_part else "")
    return f"{stamp}{_sanitize(event)}_第{seq:02d}報_{_sanitize(source_label)}.docx"


def _render_docx(
    md_path: Path,
    docx_name: str | None = None,
    *,
    workflow_run_id: str | None = None,
    sources: list | None = None,
    quick_layout: bool = False,
) -> Path:
    """把已產出的 Markdown 套 Word 範本（範本A_自動編號）輸出 .docx，存同資料夾。

    docx_name 給定時用該友善檔名；未給時沿用舊行為（與 md 同名換副檔名）。
    延遲 import：未加 --docx 時不需載入 python-docx 相依。
    """
    from backend.services.report_renderer import render_markdown_to_docx

    out_path = (
        safe_child(md_path.parent, docx_name, label="docx filename")
        if docx_name else md_path.with_suffix(".docx")
    )
    with io.open(md_path, "r", encoding="utf-8") as f:
        render_markdown_to_docx(
            f.read(),
            str(out_path),
            workflow_run_id=workflow_run_id,
            sources=sources,
            quick_layout=quick_layout,
        )
    return out_path


# code review H-05：未經人工核可的輸出必須一眼看得出來。
# 這段字會置於正文最前面（Markdown 與 DOCX 都會帶到），配合隔離目錄與檔名前綴，
# 讓這條路徑產出的檔案不可能被誤認為正式公文。
DRAFT_WATERMARK = (
    "> ⚠ **未經人工核可之草稿，不得作為正式發布版本**\n"
    ">\n"
    "> 本文件由災情看板資料庫直接回溯統計產生，未經 A6 人工審核與核可流程，"
    "僅供內部查閱與分析。正式格式處置報告須經人工核可後由系統發布。\n"
)

# 首頁「採集資料 → 產稿」那條路徑的草稿浮水印。
#
# 與 `DRAFT_WATERMARK` 分開寫，是因為兩者的來歷不同、承辦人要做的查證也不同：
# 上面那段是「看板資料庫直接統計」，這段是「AI 產稿但尚未經人工審核」。共用一段
# 文字會讓其中一邊說謊，而浮水印說謊比沒有浮水印更糟。
DRAFT_WATERMARK_AI = (
    "> ⚠ **未經人工核可之 AI 草稿，不得作為正式發布版本**\n"
    ">\n"
    "> 本文件由首頁採集資料後的 AI 產稿流程產生，尚未通過 A6 人工審核與核可，"
    "僅供內部檢視。正式格式處置報告須經人工核可後由系統發布。\n"
)
DRAFT_DIR_NAME = "_未核可草稿"
DRAFT_FILE_PREFIX = "未核可草稿_"


def _register_validation_version(
    validation_run_id: str | None, workflow_run_id: str, body: str,
    *, started_at: str, completed_at: str, source_ref: str,
    event_key: str | None = None, report_seq: int | None = None,
) -> str | None:
    """把回溯產報的產物登錄成平行驗證的 AI 版（階段 9）。

    只有明確帶 `validation_run_id` 時才動作。與 `run_pipeline` 的同名函式是同一個
    設計：**平行驗證的 AI 那一邊，必須是正式產報路徑真正產出來的那份**，
    不能另外跑一支腳本產一份「長得很像」的。

    失敗不擋產報（記 stderr），但**要在帳上留下缺席這件事**：補登一筆
    `presence='absent'` 的版本並附上失敗原因。只寫 stderr 就回 `None` 的話，
    那次驗證會「沒有 AI 版、沒有比對」，摘要卻仍列出它——`run_pipeline` 的同名
    函式在階段 9 已經修過這一條（外部程式審查 H-05），這一支當時漏了。
    """
    if not validation_run_id or not (body or "").strip():
        return None
    try:
        from backend.services import parallel_validation

        return parallel_validation.register_version(
            validation_run_id,
            side=parallel_validation.SIDE_AI,
            variant="board_replay",
            label="看板 DB 回溯產報（board_replay_generate）產出",
            author_kind=parallel_validation.AUTHOR_SYSTEM,
            content=body,
            started_at=started_at,
            completed_at=completed_at,
            run_id=workflow_run_id,
            source_ref=source_ref,
            # 階段 9 外部程式審查 H-03：宣告這份產出屬於哪一事件／報次，
            # 由 register_version 與驗證鎖定的值核對。
            event_key=event_key,
            report_seq=report_seq,
        )
    except Exception as exc:  # noqa: BLE001 — 驗證登錄失敗不得讓產報中斷
        sys.stderr.write(
            f"[warn] 平行驗證版本登錄失敗（不擋產報）：{exc}\n"
        )
        try:
            from backend.services import parallel_validation

            parallel_validation.register_version(
                validation_run_id,
                side=parallel_validation.SIDE_AI,
                variant="board_replay-failed",
                presence=parallel_validation.PRESENCE_ABSENT,
                absent_reason=(
                    public_reason(exc)
                ),
                author_kind=parallel_validation.AUTHOR_SYSTEM,
                run_id=workflow_run_id,
                source_ref=source_ref,
                event_key=event_key,
                report_seq=report_seq,
            )
        except Exception as inner:  # noqa: BLE001
            sys.stderr.write(
                f"[warn] 連缺席版本都登錄不進去（該次驗證帳上將完全沒有這次產報的"
                f"痕跡）：{inner}\n"
            )
        return None


def generate(tables: dict, event: str, seq: int, *, dedup_latest: bool = True,
             docx: bool = False, cutoff_iso: str | None = None,
             source_label: str | None = None, draft_watermark: bool = False,
             validation_run_id: str | None = None,
             state_dir: Path | str | None = None,
             output_dir: Path | str | None = None,
             workflow_run_id: str | None = None, live_dispatch_sheet: bool = False):
    """以看板資料產一份處置報告。三個 `None` 預設維持原行為，只有平行演練會傳。

    ## 為什麼要能改輸出位置（階段 10）

    平行演練必須用**凍結**的輸入重跑這條正式路徑，但這支函式原本把兩份產物寫死在

    - `tests/fixtures/board_replay/<event>/seq_NN.json`（版控中的測試 fixture），以及
    - `歷年處置報告_依事件/<event>/_db_output/seq_NN.md`（事件當時保存的系統版）

    ——後者正是階段 9 歷史回溯拿來當基準的那一份。演練跑一次就會把基準覆蓋掉，
    而覆蓋是靜默的：檔案還在、內容變了、比對結果從此對照的是新檔。
    所以演練把兩份產物導到自己的工作目錄，**產報邏輯一行未改**。

    `workflow_run_id` 同理：原本固定是 `BOARD-<event>-<seq>`，同一報再跑一次會蓋掉
    上一次的量測列，於是演練與先前回溯的耗時／fallback 分不開。
    """
    from backend.services import run_metrics

    event_name = validate_component(event, label="event")
    sequence_filename(seq, ".json")

    state = board_export.build_state(tables, event_name, seq, dedup_latest=dedup_latest)
    workflow_run_id = workflow_run_id or f"BOARD-{event_name}-{seq:02d}"
    if live_dispatch_sheet:
        from backend.services.dispatch_sheet import enrich_dispatch
        state["run_id"] = workflow_run_id
        enrich_dispatch(state)

    # 階段 8 成效量測：回溯產報自成一類（`replay`）。歷史回溯的耗時與失敗率跟正式
    # 實戰不可比——資料是現成的、沒有網路來源、沒有人在等——合併統計會讓實戰數字失真。
    collection_started_at = run_metrics.iso_now()
    run_metrics.start_run(
        workflow_run_id,
        run_kind=run_metrics.RUN_KIND_REPLAY,
        trigger_type="board_replay",
        event=event_name,
        report_seq=seq,
        collection_started_at=collection_started_at,
    )

    # 中介 state JSON（稽核/重跑）
    fixture_root = resolve_under(ROOT / "tests" / "fixtures" / "board_replay", ROOT,
                                 label="board replay fixture root")
    fixture_dir = (
        explicit_output_dir(state_dir, label="state output directory")
        if state_dir else safe_child(fixture_root, event_name, label="event")
    )
    fixture_dir.mkdir(parents=True, exist_ok=True)
    state_path = safe_child(fixture_dir, sequence_filename(seq, ".json"), label="state filename")
    with io.open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

    # AI 版報告 Markdown（與既有 _ai_output 分流，存 _db_output）
    body = compose_markdown(state, narrative=_build_narrative(state, event_name))
    report_sources = collect_report_sources(state.get("raw_evidence") or [])
    report_sources += state.get("report_sources") or []
    if draft_watermark:
        body = f"{DRAFT_WATERMARK}\n{body}"
    base_dir = (
        explicit_output_dir(output_dir, label="report output directory")
        if output_dir else resolve_under(
            _find_event_dir(event_name) / "_db_output", EVENT_DIR,
            label="report output directory",
        )
    )
    out_dir = safe_child(base_dir, DRAFT_DIR_NAME, label="draft output directory") \
        if draft_watermark else base_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = DRAFT_FILE_PREFIX if draft_watermark else ""
    md_path = safe_child(
        out_dir, sequence_filename(seq, ".md", prefix=prefix), label="report filename"
    )
    with io.open(md_path, "w", encoding="utf-8") as f:
        f.write(body)

    # 套 Word 範本（--docx 才做；範本樣式在 report_renderer，本檔不碰版面）
    # 檔名：有給時間/來源 → 承辦友善檔名（日期_時刻_事件_第NN報_來源）；否則沿用 seq_NN.docx。
    docx_name = None
    if docx and (cutoff_iso or source_label):
        # `build_state` 把統計截止時間放在 `compiled_time`，沒有 `report_time` 這個鍵。
        # 原本只讀 `report_time` → 呼叫端沒給 cutoff_iso 時這裡恆為 None，檔名就掉了
        # 日期時刻那一段（`/api/board/generate` 正是這種呼叫）。
        _cut = cutoff_iso or state.get("report_time") or state.get("compiled_time")
        docx_name = _build_docx_name(event_name, seq, _cut, source_label or "離線快照")
    if docx and draft_watermark:
        docx_name = f"{DRAFT_FILE_PREFIX}{docx_name or f'seq_{seq:02d}.docx'}"
    docx_path = (
        _render_docx(
            md_path,
            docx_name,
            workflow_run_id=workflow_run_id,
            sources=report_sources,
        )
        if docx else None
    )

    # 報告帳本（每報一列 + 步驟 + log）；EOC_RUN_LEDGER=on 才寫，失效不阻擋產報。
    if (os.getenv("EOC_RUN_LEDGER") or "off").strip().lower() in {"on", "1", "true", "yes"}:
        try:
            from backend.services import report_store

            run_id = workflow_run_id
            conflicts = state.get("source_conflicts") or []
            report_store.upsert_report(
                run_id,
                event=event_name,
                report_seq=seq,
                # 同上：統計截止時間在 `compiled_time`，只讀 `report_time` 會讓帳本
                # 這一欄永遠是 NULL（正式輸出的檔名也就少掉日期時刻）。
                report_time=state.get("report_time") or state.get("compiled_time"),
                status="completed",
                payload={"source": "board_replay", "md_path": str(md_path),
                         "source_conflict_count": len(conflicts),
                         **({"docx_path": str(docx_path)} if docx_path else {})},
            )
            # 衝突旗標落帳（E008）：雙軌落差每筆一列，後台可查「這報幾筆衝突」
            for c in conflicts:
                report_store.record_alarm(
                    run_id, "board_export.build_state", "source_conflict",
                    code="E008", severity=c.get("severity") or "P2",
                    detail=json.dumps(c, ensure_ascii=False),
                )
            report_store.record_step(run_id, "board_export.build_state", status="ok")
            report_store.record_step(
                run_id,
                "compose_markdown",
                status="ok",
                payload=report_store.build_source_summary(report_sources),
            )
            if docx_path:
                report_store.record_step(run_id, "render_markdown_to_docx", status="ok")
            report_store.append_action(
                "board_replay_generate", run_id=run_id,
                payload={"event": event_name, "seq": seq},
            )
        except Exception as exc:  # noqa: BLE001 — 帳本失效不阻擋產報
            sys.stderr.write(f"[warn] 報告帳本寫入失敗（忽略）：{exc}\n")
    _replay_finished_at = run_metrics.iso_now()
    _register_validation_version(
        validation_run_id, workflow_run_id, body,
        started_at=collection_started_at, completed_at=_replay_finished_at,
        source_ref=str(md_path), event_key=event_name, report_seq=seq,
    )
    run_metrics.finish_draft(
        workflow_run_id,
        collection_started_at=collection_started_at,
        stopped_at="complete",
        degradations=state.get("source_degradations") or [],
        agents=[{
            "agent": "board_replay",
            "started_at": collection_started_at,
            "ended_at": _replay_finished_at,
            "duration_ms": run_metrics.duration_ms(
                collection_started_at, _replay_finished_at),
            "status": "done",
        }],
    )
    return state_path, md_path, docx_path


def main() -> int:
    ap = argparse.ArgumentParser(description="DB 驅動回溯產報（看板 TSV → 處置報告 md）")
    ap.add_argument("--event", required=True, help="事件名（含此字串），如 山陀兒")
    ap.add_argument("--seq", type=int, help="單一報次")
    ap.add_argument("--all", action="store_true", help="產所有報次（依 statusheader）")
    ap.add_argument("--export-dir", default=str(board_export.DEFAULT_EXPORT_DIR),
                    help="TSV 匯出資料夾（預設 backend/data/board_export）")
    ap.add_argument("--from-db", action="store_true",
                    help="改直讀看板 MySQL（連線字串取 --db-url 或 EOC_BOARD_DB_URL）")
    ap.add_argument("--db-url", default=None,
                    help="mysql://db.example.invalid:port/dspost（給了就隱含 --from-db）")
    ap.add_argument("--fallback-tsv", action="store_true",
                    help="DB 直讀連線失敗時自動退 TSV 備援（opt-in；備援是匯出時點快照，"
                         "觸發條件見 docs/technical/data_source_failover_spec.md）")
    ap.add_argument("--keep-all", action="store_true",
                    help="災情保留全部逐筆（預設同 type/unit 取最新一筆）")
    ap.add_argument("--docx", action="store_true",
                    help="md 產完套 Word 範本（範本A_自動編號）輸出承辦友善檔名："
                         "YYYYMMDD_HHMM_事件名_第NN報_來源.docx（來源=看板DB／離線快照）")
    ap.add_argument("--validation-run", default=None,
                    help="把產出登錄為此 validation_run_id 的 AI 版（階段 9 平行驗證）")
    args = ap.parse_args()

    if args.from_db or args.db_url:
        if not (args.db_url or os.getenv("EOC_BOARD_DB_URL")):
            # 只從 .env 取這一把鑰匙——不用 load_dotenv() 整份載入，
            # 以免 LLM_PROVIDER 等其他鍵被順帶設定、改變壹開頭敘述段的走法。
            from dotenv import dotenv_values
            url = (dotenv_values(ROOT / ".env") or {}).get("EOC_BOARD_DB_URL")
            if url:
                os.environ["EOC_BOARD_DB_URL"] = url
        if args.fallback_tsv:
            tables, failover_meta = board_export.load_tables_with_fallback(
                args.db_url, args.export_dir
            )
        else:
            tables = board_export.load_tables_from_db(args.db_url)
            failover_meta = {"source_used": "db", "fallback_reason": None}
    else:
        tables = board_export.load_tables(args.export_dir)
        failover_meta = None
    header_id = board_export.resolve_event(tables, args.event)
    cutoffs = board_export.report_cutoffs(tables, header_id)

    if args.all:
        seqs = [c[0] for c in cutoffs]
    elif args.seq is not None:
        seqs = [args.seq]
    else:
        ap.error("需指定 --seq N 或 --all")

    dedup = not args.keep_all
    ledger_on = (os.getenv("EOC_RUN_LEDGER") or "off").strip().lower() in {"on", "1", "true", "yes"}
    cutoff_map = {seq: iso for (seq, _sid, iso) in cutoffs}
    source_label = _source_label(failover_meta)
    for s in seqs:
        sp, mp, dp = generate(tables, args.event, s, dedup_latest=dedup, docx=args.docx,
                              cutoff_iso=cutoff_map.get(s), source_label=source_label,
                              validation_run_id=args.validation_run)
        extra = f" docx={dp.name}" if dp else ""
        sys.stderr.write(f"[seq {s:02d}] state={sp.name} md={mp.name}{extra}\n")
        # failover 落帳：本報使用了 TSV 備援 → run_alarms 留稽核（切換史可查）
        if ledger_on and failover_meta and failover_meta.get("source_used") == "tsv":
            try:
                from backend.services import report_store

                report_store.record_alarm(
                    f"BOARD-{args.event}-{s:02d}", "load_tables", "source_failover",
                    code="E001", severity="P2",
                    detail=failover_meta.get("fallback_reason"),
                )
            except Exception as exc:  # noqa: BLE001 — 帳本失效不阻擋產報
                sys.stderr.write(f"[warn] failover 落帳失敗（忽略）：{exc}\n")
    sys.stderr.write(f"完成 {len(seqs)} 報（事件 {args.event} / header_id={header_id}）。\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
