# -*- coding: utf-8 -*-
"""教育訓練 QA 機器人 — 檢索品質評測（階段 0 baseline / 改造後 after）。

對真 KB 跑 tests/golden/qa_golden.jsonl 全套題目，輸出可比較的 markdown 報表：
命中率、top-1 正確率、誤放數、每題的 kw/vec 分數與實得來源。

設計原則：
- **不打真 LLM**（llm_fn 注入 echo）：只量檢索與門檻決策，不受 LLM 潤飾波動干擾。
- **數字一律由本腳本產生**，報表不得手工輸入（與階段 8 evidence 的規則一致）。
- 相容新舊 KB：chunk 有 `slides` 陣列就用陣列判定，只有 `slide` 就退回單值。
  → 換成 vault chunk 後，舊 33 題的 expect_slide 仍然有效，不作廢既有校準資產。

用法（專案根目錄）：
    .venv\\Scripts\\python.exe backend\\scripts\\qa_eval.py --label baseline
    .venv\\Scripts\\python.exe backend\\scripts\\qa_eval.py --label after \\
        --compare docs/devlog/qa_eval_baseline.md

注意：stdout 只印 ASCII（Windows 主控台 cp950）；中文一律寫進產物檔。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.services.qa.answering import answer_question  # noqa: E402
from backend.services.qa.kb import load_kb_metadata, load_kb_payload  # noqa: E402
from backend.services.qa.retrieval import hybrid_retrieve  # noqa: E402

GOLDEN_PATH = ROOT / "tests" / "golden" / "qa_golden.jsonl"
DEFAULT_OUT_DIR = ROOT / "docs" / "devlog"
TPE = timezone(timedelta(hours=8))


def _load_golden(path: Path) -> list:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def _chunk_slides(chunk: dict) -> list:
    """chunk 涵蓋的來源頁碼。新 KB 用 `slides` 陣列，舊 KB 只有單值 `slide`。"""
    slides = chunk.get("slides")
    if isinstance(slides, list) and slides:
        return [s for s in slides if s is not None]
    single = chunk.get("slide")
    return [single] if single is not None else []


def _top_hit_label(chunk: dict) -> str:
    """報表用的來源標示：優先 note id，退回頁碼（新舊 KB 都可讀）。"""
    note_id = chunk.get("id")
    slides = _chunk_slides(chunk)
    page = "/".join(str(s) for s in slides) if slides else "?"
    return f"{note_id} (p{page})" if note_id else f"p{page}"


def _slide_ok(case: dict, chunk: dict) -> bool | None:
    """expect_slide 判定：期望頁必須落在 chunk 涵蓋的頁碼集合內。

    - `expect_slide` 可以是單一頁碼（舊題庫）或頁碼清單（新題庫）。
      清單語意是「答案合理落在這幾頁的任一頁」——手冊常把一個流程拆成連續數頁，
      硬綁單頁會把「撈到流程的另一個正確步驟」誤判成錯。
    - 回 None 代表這題沒有標期望頁（只驗 matched，不計入 top-1 正確率）。
    """
    expect = case.get("expect_slide")
    if expect is None:
        return None
    expected = set(expect) if isinstance(expect, list) else {expect}
    return bool(expected & set(_chunk_slides(chunk)))


def _note_ok(case: dict, chunk: dict) -> bool | None:
    """expect_note 判定（新欄位；舊題庫沒有這欄 → None 不計分）。"""
    expect = case.get("expect_note")
    if not expect:
        return None
    return chunk.get("id") == expect


def evaluate(chunks: list, golden: list) -> dict:
    """跑完整題庫，回傳逐題結果與彙總（純資料，不負責排版）。"""
    rows = []
    for case in golden:
        question = case["question"]
        res = answer_question(question, chunks, llm_fn=lambda _s, _u: "ECHO")
        hits = hybrid_retrieve(question, chunks)
        top = hits[0] if hits else None
        top_chunk = top["chunk"] if top else {}

        matched = res["matched"]
        expect_matched = case["expect_matched"]
        slide_ok = _slide_ok(case, top_chunk) if top else None
        note_ok = _note_ok(case, top_chunk) if top else None
        # top-1 正確率的判定來源：有 expect_note 優先用它，否則用 expect_slide。
        target_ok = note_ok if note_ok is not None else slide_ok

        rows.append({
            "question": question,
            "expect_matched": expect_matched,
            "matched": matched,
            "matched_ok": matched is expect_matched,
            "target_ok": target_ok,
            "top": _top_hit_label(top_chunk) if top else "-",
            "kw": top["kw_score"] if top else 0.0,
            "vec": top["vec_score"] if top else 0.0,
            "code": top.get("code_bonus", 0.0) if top else 0.0,
            "score": top["score"] if top else 0.0,
            # 階段 5：`None` 代表這一題沒有經過 cross-encoder（模型不可用／被關掉），
            # 不是「分數是 0」。兩者混在一起就分不出「重排沒攔到」與「重排沒跑」。
            "rerank": (top.get("rerank_score") if top else None),
            "note": case.get("note", ""),
        })

    positives = [r for r in rows if r["expect_matched"]]
    negatives = [r for r in rows if not r["expect_matched"]]
    scored = [r for r in rows if r["target_ok"] is not None]

    summary = {
        "total": len(rows),
        "should_match": len(positives),
        "should_reject": len(negatives),
        # 該答對卻拒答（漏答）
        "false_rejects": sum(1 for r in positives if not r["matched"]),
        # 該拒答卻放行（誤放）—— 公務底線，必須為 0
        "false_accepts": sum(1 for r in negatives if r["matched"]),
        "matched_decision_ok": sum(1 for r in rows if r["matched_ok"]),
        "top1_scored": len(scored),
        "top1_correct": sum(1 for r in scored if r["target_ok"]),
    }
    summary["matched_rate"] = (
        summary["matched_decision_ok"] / summary["total"] if summary["total"] else 0.0
    )
    summary["top1_rate"] = (
        summary["top1_correct"] / summary["top1_scored"] if summary["top1_scored"] else 0.0
    )
    return {"rows": rows, "summary": summary}


def render_markdown(result: dict, label: str, kb_meta: dict) -> str:
    s = result["summary"]
    lines = [
        f"# QA 檢索評測報表（{label}）",
        "",
        f"產製時間：{datetime.now(TPE).strftime('%Y-%m-%d %H:%M')}（臺北時間）",
        "",
        "> 本表數字由 `backend/scripts/qa_eval.py` 產生，**不得手工輸入**。",
        "> 不打真 LLM（llm_fn 注入 echo），只量檢索與門檻決策。",
        "",
        "## KB 指紋",
        "",
        "| 欄位 | 值 |",
        "|---|---|",
    ]
    for key in ("source", "ingest_version", "embedding_model", "model", "built_at",
                "source_file_hash", "vault_hash"):
        if kb_meta.get(key):
            val = str(kb_meta[key])
            if len(val) > 24 and key.endswith("hash"):
                val = val[:16] + "…"
            lines.append(f"| `{key}` | {val} |")

    from backend.services.qa import rerank as _rerank
    from backend.services.qa.retrieval import RERANK_OPEN, RERANK_VETO

    lines += [
        f"| `rerank` | {'on' if _rerank.enabled() else 'off'}"
        f"（載入成功={_rerank.available() if _rerank.enabled() else 'n/a'}，"
        f"模型 {_rerank.model_name()}，候選 {_rerank.RERANK_CANDIDATES}，"
        f"veto {RERANK_VETO} / open {RERANK_OPEN}） |",
        "",
        "## 彙總",
        "",
        "| 指標 | 數值 |",
        "|---|---|",
        f"| 題目總數 | {s['total']} |",
        f"| 該命中題數 | {s['should_match']} |",
        f"| 該拒答題數 | {s['should_reject']} |",
        f"| **誤放**（該拒答卻放行，底線=0） | **{s['false_accepts']}** |",
        f"| 漏答（該命中卻拒答） | {s['false_rejects']} |",
        f"| matched 決策正確率 | {s['matched_rate']:.1%}"
        f"（{s['matched_decision_ok']}/{s['total']}） |",
        f"| **top-1 命中正確率** | **{s['top1_rate']:.1%}**"
        f"（{s['top1_correct']}/{s['top1_scored']}） |",
        "",
        "> top-1 正確率的分母只含有標期望答案（`expect_note` 或 `expect_slide`）的題目；",
        "> 沒標的題目只驗 matched，不列入分母（分母的選擇會改變結論，故明列）。",
        "",
        "## 逐題結果",
        "",
        "| # | 問題 | 期望 | 實得 | 判定 | top-1 來源 | 對? | kw | vec | code | score | rerank |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(result["rows"], 1):
        expect = "命中" if r["expect_matched"] else "拒答"
        actual = "命中" if r["matched"] else "拒答"
        verdict = "✅" if r["matched_ok"] else ("❌誤放" if r["matched"] else "⚠漏答")
        if r["target_ok"] is None:
            tgt = "—"
        else:
            tgt = "✅" if r["target_ok"] else "❌"
        lines.append(
            f"| {i} | {r['question']} | {expect} | {actual} | {verdict} | "
            f"{r['top']} | {tgt} | {r['kw']:.2f} | {r['vec']:.2f} | "
            f"{r['code']:.2f} | {r['score']:.2f} | "
            f"{'—' if r['rerank'] is None else format(r['rerank'], '.3f')} |"
        )

    wrong = [r for r in result["rows"] if not r["matched_ok"] or r["target_ok"] is False]
    lines += ["", "## 需要修的題", ""]
    if not wrong:
        lines.append("（無）")
    else:
        for r in wrong:
            why = []
            if not r["matched_ok"]:
                why.append("誤放" if r["matched"] else "漏答")
            if r["target_ok"] is False:
                why.append(f"撈錯來源（實得 {r['top']}）")
            lines.append(f"- **{r['question']}** — {'、'.join(why)}"
                         + (f"；note: {r['note']}" if r["note"] else ""))
    return "\n".join(lines) + "\n"


_SUMMARY_RE = re.compile(r"^\|\s*(.+?)\s*\|\s*(.+?)\s*\|$")


def _parse_summary(md_path: Path) -> dict:
    """從既有報表的「彙總」表抓回數值，供 --compare 做前後對照。"""
    out = {}
    in_summary = False
    for line in md_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## 彙總"):
            in_summary = True
            continue
        if in_summary and line.startswith("## "):
            break
        if in_summary:
            m = _SUMMARY_RE.match(line.strip())
            if m and m.group(1) not in ("指標", "---"):
                out[m.group(1)] = m.group(2)
    return out


def render_comparison(before: dict, after: dict, before_label: str, after_label: str) -> str:
    keys = list(before.keys()) or list(after.keys())
    lines = [
        "",
        f"## 與 {before_label} 對照",
        "",
        f"| 指標 | {before_label} | {after_label} |",
        "|---|---|---|",
    ]
    for k in keys:
        lines.append(f"| {k} | {before.get(k, '—')} | {after.get(k, '—')} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="QA retrieval quality evaluation")
    ap.add_argument("--label", default="baseline", help="report label, e.g. baseline / after")
    ap.add_argument("--golden", type=Path, default=GOLDEN_PATH)
    ap.add_argument("--out", type=Path, default=None,
                    help="output markdown path (default docs/devlog/qa_eval_<label>.md)")
    ap.add_argument("--compare", type=Path, default=None,
                    help="an earlier report to diff the summary against")
    args = ap.parse_args(argv)

    try:
        payload = load_kb_payload()
    except FileNotFoundError as e:
        print(f"[ERROR] KB not found: {e}", file=sys.stderr)
        print("        run: python -m backend.scripts.qa_ingest", file=sys.stderr)
        return 2

    chunks = payload.get("chunks", [])
    kb_meta = load_kb_metadata()
    if not chunks:
        print("[ERROR] KB has no chunks", file=sys.stderr)
        return 2

    golden = _load_golden(args.golden)
    print(f"[INFO] chunks={len(chunks)} questions={len(golden)}")

    result = evaluate(chunks, golden)
    md = render_markdown(result, args.label, kb_meta)

    if args.compare:
        if not args.compare.exists():
            print(f"[WARN] compare target missing: {args.compare}", file=sys.stderr)
        else:
            before = _parse_summary(args.compare)
            after = _parse_summary_from_text(md)
            md += render_comparison(before, after, args.compare.stem, args.label)

    out = args.out or (DEFAULT_OUT_DIR / f"qa_eval_{args.label}.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")

    s = result["summary"]
    print(f"[INFO] matched_ok={s['matched_decision_ok']}/{s['total']} "
          f"top1={s['top1_correct']}/{s['top1_scored']} "
          f"false_accepts={s['false_accepts']} false_rejects={s['false_rejects']}")
    print(f"[OK] wrote {out.relative_to(ROOT)}")
    # 誤放 > 0 → 非 0 離開碼（公務底線，供 CI 直接擋）
    return 1 if s["false_accepts"] else 0


def _parse_summary_from_text(md: str) -> dict:
    """同 _parse_summary，但吃剛產生的字串（避免多寫一次檔再讀回）。"""
    out = {}
    in_summary = False
    for line in md.splitlines():
        if line.startswith("## 彙總"):
            in_summary = True
            continue
        if in_summary and line.startswith("## "):
            break
        if in_summary:
            m = _SUMMARY_RE.match(line.strip())
            if m and m.group(1) not in ("指標", "---"):
                out[m.group(1)] = m.group(2)
    return out


if __name__ == "__main__":
    raise SystemExit(main())
