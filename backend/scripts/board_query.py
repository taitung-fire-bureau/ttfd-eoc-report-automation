"""Dashboard 看板查詢與產報 CLI。

stdin 讀取一行 JSON，stdout 輸出一行 JSON，讓 Node 端用 ok 欄位分流。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.utils.public_errors import UserFacingError, public_error
from backend.services import board_export  # noqa: E402
from backend.services.board_export import load_tables_with_fallback  # noqa: E402


def _ensure_db_url_from_env_file() -> None:
    """只從 .env 補 EOC_BOARD_DB_URL，避免載入整份環境污染 CLI 行為。"""
    if os.getenv("EOC_BOARD_DB_URL"):
        return
    from dotenv import dotenv_values

    url = (dotenv_values(ROOT / ".env") or {}).get("EOC_BOARD_DB_URL")
    if url:
        os.environ["EOC_BOARD_DB_URL"] = url


def _load_tables(*, only: list[str] | None = None) -> tuple[dict[str, list[dict]], dict]:
    """統一走 DB 優先、TSV 備援載入，並保留來源 meta 給前端顯示。"""
    _ensure_db_url_from_env_file()
    return load_tables_with_fallback(only=only)


def _events() -> dict:
    """列出有標題的看板事件，建立時間由新到舊排序。

    排序鍵取 addtime（'YYYY-MM-DD HH:MM:SS'，字典序＝時間序）而非 begtime——
    begtime 同欄位混雜三種格式（'201807092100'／'10803141200'／'108年7月17日8時'）
    不可比較；addtime 缺值時排最後、以 id 當平手鍵。
    """
    tables, meta = _load_tables(only=["eventheader"])
    events = []
    for row in tables["eventheader"]:
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        addtime = str(row.get("addtime") or "").strip() or None
        events.append({"id": int(row["id"]), "title": title, "addtime": addtime})
    events.sort(key=lambda item: (item["addtime"] or "", item["id"]), reverse=True)
    return {
        "ok": True,
        "events": events,
        "source_used": meta.get("source_used"),
        "fallback_reason": meta.get("fallback_reason"),
    }


def _seqs(payload: dict) -> dict:
    """查詢指定事件的可產報序號與官方 cutoff 時間。"""
    event = str(payload.get("event") or "").strip()
    tables, meta = _load_tables(only=["eventheader", "statusheader"])
    header_id = board_export.resolve_event(tables, event)
    seqs = [
        {"seq": seq, "cutoff": cutoff}
        for seq, _statusheader_id, cutoff in board_export.report_cutoffs(tables, header_id)
    ]
    return {
        "ok": True,
        "seqs": seqs,
        "source_used": meta.get("source_used"),
        "fallback_reason": meta.get("fallback_reason"),
    }


def _disasters() -> dict:
    """最新事件的當前災情清單（正式資料採集 A2 的 DB 主資料源，DEVLOG-044）。"""
    tables, meta = _load_tables(only=["eventheader", "eventdetail", "eventtype", "unit"])
    event_row = board_export._latest_event_row(tables.get("eventheader", []))
    return {
        "ok": True,
        "event": (event_row.get("title") or "").strip() if event_row else None,
        "disasters": board_export.build_current_disasters(tables),
        "source_used": meta.get("source_used"),
        "fallback_reason": meta.get("fallback_reason"),
    }


def _generate(payload: dict) -> dict:
    """以完整看板資料產生 Markdown，必要時同步輸出 docx。"""
    event = str(payload.get("event") or "").strip()
    seq = int(payload.get("seq"))
    docx = bool(payload.get("docx"))
    # code review H-05：這條路徑（看板 DB 回溯產報）不經人工核可，卻沿用了正式範本 A。
    # 「不經 AI」只代表不需要 AI 草稿規則，不代表可以產出與正式公文無法區分的檔案。
    # 一律當草稿輸出：正文加浮水印、隔離目錄、檔名標「未核可草稿」。
    draft = bool(payload.get("draft", True))
    tables, meta = _load_tables()

    from backend.scripts import board_replay_generate

    artifact_id = f"DB-REVIEW-{uuid.uuid4().hex}"
    artifact_dir = ROOT / "歷年處置報告_依事件" / "_db_workspace" / artifact_id

    # 檔名帶事件／報次／時間／來源（`_build_docx_name`）。原本這裡沒傳 source_label，
    # 於是這條路徑的 docx 一律叫 `未核可草稿_seq_NN.docx`——同一事件的不同報次只差
    # 兩位數字，跨事件更是完全同名，承辦人一次下載幾份就分不出誰是誰。
    _state_path, md_path, docx_path = board_replay_generate.generate(
        tables, event, seq, docx=docx, draft_watermark=draft,
        source_label=f"{board_replay_generate._source_label(meta)}_{artifact_id[-8:]}",
        live_dispatch_sheet=True,
        output_dir=artifact_dir,
        state_dir=artifact_dir / "source-state",
        workflow_run_id=artifact_id,
    )
    md_text = Path(md_path).read_text(encoding="utf-8")
    review = None
    review_id = None
    if payload.get("chapter_review"):
        from backend.services.chapter_review import review_chapters
        review = review_chapters(md_text)
        review_id = artifact_id
        # Unique evidence bundle, independent of the replay filenames that can
        # be regenerated. Contains exact reviewed text, never an approval.
        evidence = {"id": review_id, "event": event, "seq": seq, "draft": True,
                    "created_at": datetime.now().astimezone().isoformat(),
                    "source_used": meta.get("source_used"), "body": md_text,
                    "chapter_review": review}
        evidence_dir = Path(md_path).parent / "chapter-reviews"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        with (evidence_dir / f"{review_id}.json").open("x", encoding="utf-8") as stream:
            json.dump(evidence, stream, ensure_ascii=False, indent=2)
    return {
        "ok": True,
        "md": md_text,
        "chapter_review": review,
        "review_id": review_id,
        "md_path": str(md_path),
        "docx_path": str(docx_path) if docx_path else None,
        "source_used": meta.get("source_used"),
        "fallback_reason": meta.get("fallback_reason"),
        "draft": draft,
    }


def _sanitize_name_part(part: str) -> str:
    """去掉檔名不允許或易出錯的字元（\\ / : * ? " < > | 及空白）。"""
    return re.sub(r'[\\/:*?"<>|\s]+', "", (part or "").strip())


def _naming_facts(run_id: str) -> dict:
    """從報告帳本取這一報的事件、報次與時間，只給檔名用。

    刻意**只讀帳本、不讀呼叫端傳來的值**：檔名上的報次會被承辦人當成「這就是第幾
    報」，若由 request body 決定，同一份核可內容可以被輸出成任意報次的檔名。
    帳本裡的 `event` / `report_seq` 是產報當時由伺服器端寫入的（路徑乙走
    `numeric_validation`、路徑甲走 `workflow_runtime`），與核可綁在同一列。

    帳本查不到或沒有這些欄位時回空 dict，由呼叫端退回舊檔名——**不猜報次**，
    不把缺漏寫成「第00報」。
    """
    try:
        from backend.services import report_store

        row = report_store.get_report(run_id) or {}
    except Exception:  # noqa: BLE001 — 檔名好不好看不該擋發布
        return {}
    seq = row.get("report_seq")
    try:
        seq = int(seq) if seq is not None else None
    except (TypeError, ValueError):
        seq = None
    if not seq or seq <= 0:
        return {}
    return {
        "event": (row.get("event") or row.get("event_key") or "").strip(),
        "seq": seq,
        # report_time＝這一報的報告時間（統計截止）；帳本沒有時退用 created_at
        # （產報時間）。兩者都是帳本裡的實際時間，不另行推算。
        "stamp_iso": row.get("report_time") or row.get("created_at"),
        "stamp_kind": "report_time" if row.get("report_time") else "created_at",
    }


def _filename_stamp(value: str | None) -> str:
    """把 ISO 時間轉成檔名用的 `YYYYMMDD-HHMM`；看不懂就回空字串（不硬湊）。"""
    text = str(value or "")
    if len(text) < 16 or text[4] != "-" or text[7] != "-":
        return ""
    date_part = text[:10].replace("-", "")
    time_part = text[11:16].replace(":", "")
    if not (date_part.isdigit() and time_part.isdigit()):
        return ""
    return f"{date_part}-{time_part}"


def _artifact_basename(run_id: str, version: int) -> str:
    """正式輸出的檔名：承辦人看得懂的「事件＋報次＋時間」，且**永不重複**。

    原本未給 basename 時只用日期（`EOC_Report_YYYYMMDD`），同一天輸出第二份就會
    覆寫掉第一份正式公文（code review H-01 附帶指出）。後來改成 run_id＋核可版本，
    覆寫問題解決了，但檔名變成 `EOC_Report_RUN-...docx`——承辦人一次下載多報時
    分不出哪份是第幾報（本次修正的起因）。

    現在的檔名是 `事件_第NN報_YYYYMMDD-HHMM_正式版_vN_<digest8>`：

    - 事件／報次／時間取自**報告帳本**（見 `_naming_facts`），不取自呼叫端。
    - `vN` 是核可版本，`digest8` 是 run_id 的 SHA-256 前 8 碼。這兩段是唯一性的
      來源，**不能拿掉**：同一事件同一報次可能有多個 run（訂正後重產），若檔名只有
      事件＋報次，第二個 run 會撞到第一個 run 的檔案；而磁碟上「檔名已存在就沿用」
      的規則會讓後者交付到前者的 bytes（內容與帳本記載不符）。
    - 帳本查不到事件／報次時退回舊檔名（run_id＋版本），不編造報次。
    """
    facts = _naming_facts(run_id)
    digest = hashlib.sha256(str(run_id or "").encode("utf-8")).hexdigest()[:8]
    if facts:
        # 事件名來自帳本，但帳本裡的事件名可能是任何字串（含 `..` 或路徑符號）。
        # 這段字會變成檔名的一部分，所以去掉路徑字元後再把頭尾的點去掉。
        event = _sanitize_name_part(facts["event"]).strip(".") or "事件未載明"
        stamp = _filename_stamp(facts.get("stamp_iso"))
        parts = [event, f"第{facts['seq']:02d}報"]
        if stamp:
            parts.append(stamp)
        parts += ["正式版", f"v{int(version)}", digest]
        return "_".join(parts)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(run_id or "")).strip("._-") or "run"
    return f"EOC_Report_{safe}_{digest}_v{int(version)}"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()



def _claim_atomically(src: Path, dst: Path) -> bool:
    """把**已寫完**的 `src` 原子搬到 `dst`；`dst` 已存在就回 False，且絕不覆寫。

    ## 為什麼不能用 `os.replace`（階段 6 code review 第二輪 P0-B）

    原本是「先看檔案在不在，不在就 render 再 `os.replace()`」。兩個行程同時看到
    檔案不存在時，兩邊都會 render、都會 replace，**後者靜默覆寫前者**。
    DOCX 的 zip 內含時間戳，兩次 render 的 bytes 不同 → 帳本記的是 A 的 SHA、
    磁碟上卻是 B，持 A 憑證的人下載到的是 B。

    ## 為什麼不用 `O_EXCL` 直接開最終檔名

    那會先建出一個 0 byte 的檔再寫內容；中途崩潰就在正式位置留下一個「存在但是空的」
    檔案，而上面的「存在就沿用」邏輯會把它當成成品——正好是 staging 設計原本要避免的事。
    所以一定要「先寫完，再原子搬」。

    ## 跨平台

    - Windows：`os.rename` 在目標已存在時直接 `FileExistsError`（不像 POSIX 會覆寫）。
    - POSIX：`os.link` 在目標已存在時 `FileExistsError`，成功後再刪來源。

    兩者都保證 `dst` 一旦出現就是完整內容，而且先到先贏、不會被蓋掉。
    """
    if os.name == "nt":
        try:
            os.rename(src, dst)
            return True
        except FileExistsError:
            return False
    try:
        os.link(src, dst)
    except FileExistsError:
        return False
    os.unlink(src)
    return True


def _render_docx(payload: dict) -> dict:
    """輸出正式範本 A DOCX——內容**只**取自資料庫裡已核可的那一份。

    ## 為什麼不再接受呼叫端傳來的 Markdown（code review H-01）

    原本這裡直接 render `payload["md"]`：發布閘查的是 `workflowRunId`，render 的
    卻是另一個由 request body 給的字串，兩者從未比對。結果是「A 報通過核可」變成
    「任意 B 內容可正式發布」的通行證。

    現在：`md` 只當作呼叫端的**一致性宣告**（畫面上顯示的是哪一份），伺服器算它的
    SHA-256 跟核可版本比對，不一致就拒絕並說明差異；真正送進 renderer 的永遠是
    資料庫裡那份不可變的核可產物。

    Node 端已經先過一次發布閘，這裡**再過一次**——不是重複，是縱深：這支 CLI 也可能
    被其他呼叫端（排程、維運腳本）叫到，判準必須長在最靠近輸出的地方。
    """
    from backend.services import approved_artifacts
    from backend.services.publication_gate import PublicationDenied, assert_publishable

    run_id = str(payload.get("workflowRunId") or payload.get("workflow_run_id") or "").strip()
    if not run_id:
        return {"ok": False, "reason_code": "MISSING_RUN_ID",
                'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', "error": "缺少 workflowRunId：正式格式文件必須綁定帳本中的一報。"}

    try:
        verdict = assert_publishable(run_id)
    except PublicationDenied as denied:
        return {"ok": False, "reason_code": denied.reason_code,
                "errorType": "business", "errorCode": "VALIDATION_ERROR", "error": denied.message}

    artifact = approved_artifacts.get_artifact(
        run_id, version=verdict.get("approvedVersion"),
    )
    if artifact is None:
        return {"ok": False, "reason_code": "ARTIFACT_MISSING",
                'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', "error": "查不到本報已核可版本的內容，不予輸出正式格式文件。"}

    # 呼叫端宣告的內容若與核可版本不同，代表畫面上那份不是被核可的那份。
    # 這種情況**不能**默默輸出核可版（承辦人會以為下載到的是他看到的那份）。
    declared = payload.get("md")
    if isinstance(declared, str) and declared.strip():
        try:
            declared_sha = approved_artifacts.content_sha256(declared)
        except approved_artifacts.ArtifactError:
            declared_sha = None
        if declared_sha and declared_sha != artifact["contentSha256"]:
            return {
                "ok": False,
                "reason_code": "CONTENT_MISMATCH",
                'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', "error": (
                    "畫面上的報告內容與人工核可的版本不一致，不予輸出正式格式文件。"
                    "核可之後內容不能再改；若確需訂正，請回災情看板來源列訂正並重新產報、"
                    "重新核可。"
                ),
                "approved_sha256": artifact["contentSha256"],
                "declared_sha256": declared_sha,
            }

    from backend.scripts import board_replay_generate

    out_dir = board_replay_generate.EVENT_DIR / "homepage" / "_db_output"
    out_dir.mkdir(parents=True, exist_ok=True)
    basename = _artifact_basename(run_id, artifact["version"])
    docx_path = out_dir / f"{basename}.docx"

    # 同一個 (run_id, version) 的內容不可變，所以已存在就直接沿用，不重產也不覆寫。
    #
    # 這個「存在就沿用」只有在**檔案存在 ⇒ 檔案完整**時才成立。所以下面 render 走
    # 暫存目錄 + 原子搬移：半途崩潰只會留下一個 `.partial-*` 目錄（下次直接清掉），
    # 不會在正式位置留下一個看起來像成品的半截檔案。
    if docx_path.exists():
        return {"ok": True, "docx_path": str(docx_path.resolve()), "reused": True,
                "content_sha256": artifact["contentSha256"],
                "approved_version": artifact["version"],
                "artifact_sha256": _sha256_file(docx_path)}

    staging = out_dir / f".partial-{basename}-{os.getpid()}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    won_the_race = False
    try:
        staged_md = staging / f"{basename}.md"
        staged_md.write_text(artifact["content"], encoding="utf-8")
        board_replay_generate._render_docx(
            staged_md,
            docx_path.name,
            workflow_run_id=run_id,
            sources=payload.get("sources"),
        )
        staged_docx = staging / docx_path.name
        if not staged_docx.is_file():
            return {"ok": False, "reason_code": "RENDER_FAILED",
                    'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', "error": "正式格式文件產出失敗（renderer 未產生檔案）。"}

        # 先搶主檔名。搶輸就代表另一個行程已經產好同一個 (run_id, version) 的成品——
        # 內容來自同一份不可變核可產物，沿用它是對的，硬要覆寫才會製造出
        # 「帳本記 A、磁碟是 B」的分歧。
        won_the_race = _claim_atomically(staged_docx, docx_path)

        if won_the_race:
            # renderer 除了 .docx 還會旁掛 .sources.json / .values.json（檔名以 docx 為前綴），
            # 一起搬——只搬 docx 會讓來源清單永遠留在暫存目錄裡被刪掉。
            for item in sorted(staging.iterdir()):
                if item.is_file() and item.name != docx_path.name:
                    _claim_atomically(item, out_dir / item.name)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    if not docx_path.exists():
        return {"ok": False, "reason_code": "RENDER_FAILED",
                'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', "error": "正式格式文件產出失敗（renderer 未產生檔案）。"}

    resolved = docx_path.resolve()
    return {"ok": True, "docx_path": str(resolved), "reused": not won_the_race,
            "content_sha256": artifact["contentSha256"],
            "approved_version": artifact["version"],
            "artifact_sha256": _sha256_file(resolved)}


def _draft_docx_basename(payload: dict, content_sha: str) -> str:
    """未核可草稿的檔名：`未核可草稿_[時間_][事件_][第NN報_]AI草稿_<digest8>`。

    `digest8` 取自**加上浮水印之後**的正文，所以：

    - 內容一樣 → 檔名一樣 → 直接沿用既有檔案，不重產也不覆寫。
    - 內容不同 → 檔名不同 → 兩份草稿並存，後者不會靜默蓋掉前者。

    事件／報次／時間缺了就略過該段，不編造（比照 `_artifact_basename` 的原則：
    帳本查不到報次時退回舊檔名，不硬湊一個「第00報」）。
    """
    parts = []
    stamp = _filename_stamp(payload.get("statisticsCutoff") or payload.get("cutoff"))
    if stamp:
        parts.append(stamp)
    event = _sanitize_name_part(str(payload.get("event") or "")).strip(".")
    if event:
        parts.append(event)
    try:
        seq = int(payload.get("seq"))
    except (TypeError, ValueError):
        seq = None
    if seq:
        parts.append(f"第{seq:02d}報")
    parts += ["版型草稿" if payload.get("draftType") == "layout" else "AI草稿", content_sha[:8]]
    from backend.scripts import board_replay_generate

    return board_replay_generate.DRAFT_FILE_PREFIX + "_".join(parts)


def _render_draft_docx(payload: dict) -> dict:
    """輸出**未核可草稿**的範本 A DOCX。

    ## 為什麼要有這條路

    首頁「下載處置報告」在未經人工核可時會被發布閘擋下，此前的退路是由前端用
    HTML 湊一個 `.doc`。Word 打得開，但那份檔案從未經過
    `docx_template/範本A_自動編號.docx`——自動編號、樣式、表格框線全不是承辦人
    逆向山陀兒第 21 報所設定的那一套。結果是承辦人拿到的檔案格式取決於
    「這報有沒有核可」，而不是取決於他設定了什麼範本。

    這條路徑用的是**同一個範本**，但階段 6 H-05 的規則一條都不放寬：

    - 正文置頂浮水印（`DRAFT_WATERMARK_AI`）
    - 檔名前綴 `未核可草稿_`
    - 存進隔離目錄 `_未核可草稿/`

    三者缺一不可——「不經核可」不代表可以產出與正式公文無法區分的檔案。
    本函式**不碰發布閘、不寫發布稽核、不簽正式憑證**，它產的東西在制度上
    自始至終都是草稿。
    """
    from backend.scripts import board_replay_generate

    md = payload.get("md")
    if not isinstance(md, str) or not md.strip():
        return {"ok": False, "reason_code": "MISSING_CONTENT",
                'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', "error": "缺少草稿內容，無法產出草稿格式文件。"}

    if payload.get("draftType") == "layout":
        from backend.services.report_layout_preview import NOTICE
        body = f"{NOTICE}\n{md.removeprefix(NOTICE).lstrip()}"
    else:
        body = f"{board_replay_generate.DRAFT_WATERMARK_AI}\n{md}"
    content_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()

    out_dir = (board_replay_generate.EVENT_DIR / "homepage" / "_db_output"
               / board_replay_generate.DRAFT_DIR_NAME)
    out_dir.mkdir(parents=True, exist_ok=True)
    from backend.services.report_renderer import rendering_fingerprint
    format_id = rendering_fingerprint()
    if payload.get("draftType") == "layout":
        from backend.services.layout_docx import format_fingerprint
        format_id = format_fingerprint(format_id)
    basename = f"{_draft_docx_basename(payload, content_sha)}_fmt-{format_id}"
    docx_path = out_dir / f"{basename}.docx"

    if docx_path.exists():
        return {"ok": True, "docx_path": str(docx_path.resolve()), "reused": True,
                "content_sha256": content_sha,
                "artifact_sha256": _sha256_file(docx_path)}

    # 與 `_render_docx` 同樣走暫存目錄＋原子搬移：半途崩潰只會留下 `.partial-*`，
    # 不會在輸出目錄留下一個看起來像成品的半截檔案。
    staging = out_dir / f".partial-{content_sha[:8]}-{format_id}-{os.getpid()}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        staged_md = staging / f"{basename}.md"
        staged_md.write_text(body, encoding="utf-8")
        board_replay_generate._render_docx(
            staged_md,
            docx_path.name,
            workflow_run_id=str(payload.get("workflowRunId") or "") or None,
            sources=payload.get("sources") if isinstance(payload.get("sources"), list) else None,
            quick_layout=payload.get("draftType") == "layout",
        )
        staged_docx = staging / docx_path.name
        if not staged_docx.is_file():
            return {"ok": False, "reason_code": "RENDER_FAILED",
                    'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', "error": "草稿格式文件產出失敗（renderer 未產生檔案）。"}
        if payload.get("draftType") == "layout":
            from backend.services.layout_docx import format_quick_docx
            format_quick_docx(staged_docx)
        if _claim_atomically(staged_docx, docx_path):
            for item in sorted(staging.iterdir()):
                if item.is_file() and item.name != docx_path.name:
                    _claim_atomically(item, out_dir / item.name)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    if not docx_path.exists():
        return {"ok": False, "reason_code": "RENDER_FAILED",
                'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', "error": "草稿格式文件產出失敗（renderer 未產生檔案）。"}

    resolved = docx_path.resolve()
    return {"ok": True, "docx_path": str(resolved), "reused": False,
            "content_sha256": content_sha,
            "artifact_sha256": _sha256_file(resolved)}


def _layout_preview(payload: dict) -> dict:
    from backend.services.report_layout_preview import create_preview
    event = payload.get("event") or ""
    seq = payload.get("seq")
    if not isinstance(event, str) or len(event) > 160:
        raise UserFacingError("事件名稱不正確")
    if seq is not None and (isinstance(seq, bool) or not isinstance(seq, int) or not 1 <= seq <= 9999):
        raise UserFacingError("報次不正確")
    try:
        tables, meta = _load_tables() if event else ({}, {"source_used": "template_only"})
        meta = {**meta, "retrieved_at": datetime.now(board_export.TZ_TAIPEI).isoformat()}
        if event:
            # A DB failure can leave a TSV backup that lacks the selected event/report.
            event_id = board_export.resolve_event(tables, event)
            cutoffs = board_export.report_cutoffs(tables, event_id)
            if not cutoffs or (seq is not None and seq not in {c[0] for c in cutoffs}):
                raise UserFacingError('selected board report unavailable')
    except (OSError, ValueError, KeyError, IndexError, RuntimeError):
        tables, meta = {}, {"source_used": "none", "fallback_reason": "所選看板事件／報次及可用備份未取得；以章節骨架產生草稿，水位另啟動備援。"}
    result = create_preview(tables, meta, event, seq, a3a_import_id=payload.get('a3aImportId'))
    docx = _render_draft_docx({"md": result["md"], "draftType": "layout", "event": result["event"],
                              "seq": result["seq"], "sources": result["sources"],
                              "statisticsCutoff": result["statistics_cutoff"]})
    if not docx.get("ok"):
        return docx
    return {**result, **docx}


def handle(payload: dict) -> dict:
    """處理單筆 JSON 請求；所有錯誤都轉成 ok:false。"""
    try:
        action = payload.get("action")
        if action == "events":
            return _events()
        if action == "seqs":
            return _seqs(payload)
        if action == "disasters":
            return _disasters()
        if action == "generate":
            return _generate(payload)
        if action == "render_docx":
            return _render_docx(payload)
        if action == "render_draft_docx":
            return _render_draft_docx(payload)
        if action == "layout_preview":
            return _layout_preview(payload)
        if action == "export_open_cases":
            from backend.services.emic_cases_export import export_snapshot
            return export_snapshot(payload.get('snapshotId'))
        if action == "a3a_import":
            from backend.services.emic_a3a_imports import handle as handle_a3a
            return handle_a3a(payload)
        return {"ok": False, 'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', "error": f"未知 action: {action}"}
    except Exception as exc:  # noqa: BLE001 - CLI 以 JSON 回報錯誤，不丟例外給 Node。
        return {"ok": False, **public_error(exc)}


def main() -> int:
    """讀 stdin 一行 JSON，寫 stdout 一行 JSON，exit code 固定為 0。"""
    # Windows spawn 下 stdin/stdout 預設 cp950，中文事件名會壞——強制 UTF-8
    # （utf-8-sig 順帶吃掉 shell 管線的 BOM；慣例同 demo_pipeline.py）。
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8-sig", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        # lstrip BOM：Windows shell 管線常帶 U+FEFF；Node spawn 無此問題，純防禦。
        payload = json.loads((sys.stdin.readline() or "{}").lstrip("\ufeff"))
        if not isinstance(payload, dict):
            raise UserFacingError("輸入必須是 JSON object")
        result = handle(payload)
    except Exception as exc:  # noqa: BLE001 - JSON parse 錯誤也回 ok:false。
        result = {"ok": False, **public_error(exc)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
