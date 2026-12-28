# -*- coding: utf-8 -*-
"""階段 5：cross-encoder 重排的門檻掃描（產生 docs/devlog 的那張表）。

為什麼要有這支腳本
------------------
`RERANK_VETO` / `RERANK_OPEN` 兩個門檻是拿 59 題實測掃出來的，不是憑感覺挑的。
把掃描寫成腳本，改門檻或換模型時可以**重跑同一張表**再比，
而不是回頭讀一份手工貼上的數字（同階段 8「數字一律由程式產生」的規則）。

兩個子命令刻意分開，因為成本差三個數量級：
    probe  —— 真的載模型跑一遍（本機無 CUDA，每題約 3 秒，74 題約 5 分鐘），
              把每題「10 個候選各自的分數」存成 JSON（證據，進版控）
    report —— 純算術，讀上面那份 JSON 出表，秒回

用法（專案根目錄）：
    .venv\\Scripts\\python.exe backend\\scripts\\qa_rerank_sweep.py probe \\
        --kb backend/data/qa_kb.json --out docs/devlog/data/qa_rerank_stage5/old47.json
    .venv\\Scripts\\python.exe backend\\scripts\\qa_rerank_sweep.py report \\
        --probe docs/devlog/data/qa_rerank_stage5/old47.json \\
        --out docs/devlog/qa_rerank_stage5_sweep.md

注意：stdout 只印 ASCII（Windows 主控台 cp950）；中文一律寫進產物檔。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TPE = timezone(timedelta(hours=8))

# 三份題庫，分母**刻意不合併**（合併會讓結論隨題庫比例漂移）：
#   golden33      舊 golden。拿舊 KB 調出來的，只能量「有沒有退步」，不是有效進步證據。
#   realistic26   承辦口吻、答案逐頁查證過。**真 baseline。**
#   vault_negative WP-C 那 15 題人工剔除過方向的負向題，不循環，是有效的誤放證據。
#   split4        2026-09-20 負向題庫複核時，從「手冊其實答得出一半」的 4 題拆出來的
#                 正向半題。問句是讀 47 頁原文寫的（知道答案在哪一頁才出題），
#                 **對排序仍有循環性**，只能量「該答得出來的有沒有被拒答」。
#                 刻意不併進 realistic26——動了 baseline 的分母，先前所有紀錄就不可比了。
QUESTION_SETS = (
    ("golden33", "tests/golden/qa_golden.jsonl", None),
    ("realistic26", "tests/golden/qa_probe_realistic.jsonl", None),
    ("vault_negative", "tests/golden/qa_vault_probe.jsonl", "vault_negative"),
    ("split4", "tests/golden/qa_vault_probe.jsonl", "negative_split_positive"),
)

VETO_GRID = (0.0, 0.02, 0.05, 0.1, 0.2, 0.3)
OPEN_GRID = (0.2, 0.3, 0.4, 0.5, 0.7, 0.9)
CANDIDATE_GRID = (1, 3, 5, 8, 10)


def _load_cases() -> list:
    cases = []
    for set_name, rel, origin in QUESTION_SETS:
        path = ROOT / rel
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if origin and row.get("origin") != origin:
                continue
            row["set"] = set_name
            cases.append(row)
    return cases


def _expected_slides(case: dict) -> set:
    expect = case.get("expect_slide")
    if expect is None:
        return set()
    return set(expect) if isinstance(expect, list) else {expect}


def _chunk_slides(chunk: dict) -> set:
    slides = chunk.get("slides")
    if slides:
        return {int(s) for s in slides}
    single = chunk.get("slide")
    return {int(single)} if single is not None else set()


# --- probe -------------------------------------------------------------------

def _windows(chunk: dict, passage_fn, width: int, stride: int) -> list:
    """把一個 chunk 切成重疊視窗（長 chunk 專用）。

    cross-encoder 只吃 512 token。chunk 本身就短（現行 KB 一頁一 chunk，
    中位數 306 字）時整篇送進去沒問題；但若 chunk 是「一篇涵蓋 3~4 頁」的長筆記
    （中位數 1495 字、最長 5057 字），整篇送＝把答案截掉再問模型相不相關，
    量出來的分數是假的。要比較長 chunk 的 KB，必須逐窗打分再取最大值。
    """
    from backend.services.qa.retrieval import chunk_text

    head = " ".join(str(p) for p in (
        chunk.get("title") or "",
        chunk.get("summary") or "",
        " ".join(str(a) for a in (chunk.get("aliases") or [])),
    ) if p)
    body = chunk_text(chunk)
    if len(body) <= width:
        return [passage_fn(chunk)]
    out = []
    for i in range(0, len(body), stride):
        seg = body[i:i + width]
        if not seg.strip():
            break
        out.append(f"{head} {seg}".strip())
        if i + width >= len(body):
            break
    return out


def cmd_probe(args) -> int:
    """真的載模型跑一遍，存下每題每個候選的分數。"""
    # 先用 env 開關把模型載起來，再關掉——關掉之後 hybrid_retrieve 不會自己重排，
    # 這裡拿到的才是「未經重排的候選池」，由本腳本自行打分與排序。
    os.environ["QA_RERANK"] = "on"
    from backend.services.qa import rerank as rr
    from backend.services.qa.retrieval import (
        build_corpus_stats, hybrid_retrieve, is_confident_hit,
    )

    rr.reset_cache()
    model = rr._load()
    if model is None:
        print("[ERROR] cross-encoder unavailable; nothing to probe", file=sys.stderr)
        return 2
    os.environ["QA_RERANK"] = "off"

    kb_path = Path(args.kb)
    payload = json.loads(kb_path.read_text(encoding="utf-8"))
    chunks = payload.get("chunks", [])
    if not chunks:
        print(f"[ERROR] no chunks in {kb_path}", file=sys.stderr)
        return 2
    stats = build_corpus_stats(chunks)

    cases = _load_cases()
    print(f"[INFO] kb={kb_path.name} chunks={len(chunks)} questions={len(cases)}", flush=True)

    rows = []
    for idx, case in enumerate(cases, 1):
        question = case["question"]
        hits = hybrid_retrieve(question, chunks, top_k=args.candidates,
                               corpus_stats=stats)
        pairs, owner = [], []
        for hi, h in enumerate(hits):
            passages = (_windows(h["chunk"], rr._passage, args.window, args.stride)
                        if args.window else [rr._passage(h["chunk"])])
            for text in passages:
                pairs.append((question, text))
                owner.append(hi)
        raw = model.predict(pairs) if pairs else []
        # 一個候選切成多個視窗時取最大值：答案落在任一視窗就算這篇相關
        best: dict = {}
        for hi, sc in zip(owner, raw):
            best[hi] = max(best.get(hi, float("-inf")), float(sc))
        scores = [best.get(hi, 0.0) for hi in range(len(hits))]
        expected = _expected_slides(case)
        rows.append({
            "set": case["set"],
            "question": question,
            "expect_matched": case["expect_matched"],
            "has_expect": bool(expected),
            # 依 rank_score 的原順序（＝未重排的候選池）
            "candidates": [
                {
                    "id": h["chunk"].get("id"),
                    "slides": sorted(_chunk_slides(h["chunk"])),
                    "rerank_score": round(float(s), 6),
                    "confident": is_confident_hit(h),
                    "kw": h["kw_score"],
                    "vec": h["vec_score"],
                    "score": h["score"],
                    "target_ok": (bool(expected & _chunk_slides(h["chunk"]))
                                  if expected else None),
                }
                for h, s in zip(hits, scores)
            ],
        })
        if idx % 10 == 0:
            print(f"[INFO] {idx}/{len(cases)}", flush=True)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        # 路徑一律 posix 斜線：這份 JSON 會進版控，反斜線會讓別台機器產出的檔案
        # 看起來有差異（同 .gitattributes eol=lf 的理由）。
        "kb": (kb_path.relative_to(ROOT).as_posix()
               if kb_path.is_relative_to(ROOT) else kb_path.as_posix()),
        "kb_chunks": len(chunks),
        "model": rr.model_name(),
        "candidates": args.candidates,
        "window": args.window,
        "stride": args.stride if args.window else None,
        "probed_at": datetime.now(TPE).isoformat(timespec="seconds"),
        "rows": rows,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[OK] wrote {out}")
    return 0


# --- report ------------------------------------------------------------------

def _window_label(probe: dict) -> str:
    width = probe.get("window")
    if not width:
        return "不切（整段送）"
    return f"{width} 字／位移 {probe.get('stride')}"


def _evaluate(rows: list, n: int, veto: float, open_: float) -> dict:
    """在候選數 n、門檻 (veto, open) 下重算四個指標。"""
    res = {"core_fa": 0, "core_fr": 0, "vneg_fa": 0, "real_fr": 0,
           "split_fr": 0, "t1_ok": 0, "t1_n": 0}
    for row in rows:
        cands = row["candidates"][:n]
        top = max(cands, key=lambda c: c["rerank_score"]) if cands else None
        matched = bool(top and ((top["confident"] and top["rerank_score"] >= veto)
                                or top["rerank_score"] >= open_))
        core = row["set"] in ("golden33", "realistic26")
        if row["expect_matched"]:
            if core and not matched:
                res["core_fr"] += 1
            if row["set"] == "realistic26" and not matched:
                res["real_fr"] += 1
            if row["set"] == "split4" and not matched:
                res["split_fr"] += 1
            if core and row["has_expect"] and top:
                res["t1_n"] += 1
                res["t1_ok"] += bool(top["target_ok"])
        else:
            if core and matched:
                res["core_fa"] += 1
            if row["set"] == "vault_negative" and matched:
                res["vneg_fa"] += 1
    return res


def _baseline(rows: list) -> dict:
    """完全不重排（top-1 取候選池第一名、用舊門檻）——對照組。"""
    res = {"core_fa": 0, "core_fr": 0, "vneg_fa": 0, "real_fr": 0, "split_fr": 0,
           "t1_ok": 0, "t1_n": 0}
    for row in rows:
        top = row["candidates"][0] if row["candidates"] else None
        matched = bool(top and top["confident"])
        core = row["set"] in ("golden33", "realistic26")
        if row["expect_matched"]:
            if core and not matched:
                res["core_fr"] += 1
            if row["set"] == "realistic26" and not matched:
                res["real_fr"] += 1
            if row["set"] == "split4" and not matched:
                res["split_fr"] += 1
            if core and row["has_expect"] and top:
                res["t1_n"] += 1
                res["t1_ok"] += bool(top["target_ok"])
        else:
            if core and matched:
                res["core_fa"] += 1
            if row["set"] == "vault_negative" and matched:
                res["vneg_fa"] += 1
    return res


def _row(label: str, r: dict) -> str:
    return (f"| {label} | {r['core_fa']} | {r['core_fr']} | {r['vneg_fa']} | "
            f"{r['real_fr']} | {r['split_fr']} | {r['t1_ok']}/{r['t1_n']} |")


HEADER = ("| 組態 | 59題誤放 | 59題漏答 | 15題負向誤放 | 現場26漏答 | 拆出4題漏答 | 59題 top-1 |\n"
          "|---|---|---|---|---|---|---|")


def cmd_report(args) -> int:
    from backend.services.qa.retrieval import RERANK_OPEN, RERANK_VETO

    probe = json.loads(Path(args.probe).read_text(encoding="utf-8"))
    rows = probe["rows"]
    n_max = probe["candidates"]

    lines = [
        f"# QA cross-encoder 重排門檻掃描（{Path(args.probe).stem}）",
        "",
        f"產製時間：{datetime.now(TPE).strftime('%Y-%m-%d %H:%M')}（臺北時間）",
        "",
        "> 本表由 `backend/scripts/qa_rerank_sweep.py report` 產生，**不得手工輸入**。",
        f"> 探測資料：`{args.probe}`（{probe['probed_at']} 產生）",
        "",
        "| 欄位 | 值 |",
        "|---|---|",
        f"| KB | `{probe['kb']}`（{probe['kb_chunks']} chunk） |",
        f"| cross-encoder | `{probe['model']}` |",
        f"| 候選數 | {n_max} |",
        f"| 長 chunk 視窗 | {_window_label(probe)} |",
        "",
        "分母**刻意不合併**：`golden33` 是拿舊 KB 調出來的（只能量退步），",
        "`realistic26` 才是真 baseline，`vault_negative` 15 題是不循環的誤放證據，",
        "`split4` 是負向複核拆出來的正向半題（知道答案在哪一頁才出題，只量漏答）。",
        "",
        "## 目前採用的組態",
        "",
        HEADER,
        _row("不重排（對照）", _baseline(rows)),
        _row(f"**veto={RERANK_VETO} / open={RERANK_OPEN}**",
             _evaluate(rows, n_max, RERANK_VETO, RERANK_OPEN)),
        "",
        "## 候選數的影響（門檻固定在採用值）",
        "",
        "候選數直接決定延遲（本機無 CUDA，約 0.33 秒／候選）。",
        "",
        HEADER.replace("| 組態 |", "| 候選數 |"),
    ]
    for n in CANDIDATE_GRID:
        if n <= n_max:
            lines.append(_row(str(n), _evaluate(rows, n, RERANK_VETO, RERANK_OPEN)))

    lines += [
        "",
        "## 二維門檻掃描（候選數 = 採用值）",
        "",
        "`matched =（舊門檻過 且 rerank ≥ veto）或 rerank ≥ open`",
        "",
        "| veto \\\\ open | " + " | ".join(str(o) for o in OPEN_GRID) + " |",
        "|---|" + "---|" * len(OPEN_GRID),
    ]
    for veto in VETO_GRID:
        cells = []
        for open_ in OPEN_GRID:
            r = _evaluate(rows, n_max, veto, open_)
            cells.append(f"{r['core_fa']}/{r['core_fr']}/{r['vneg_fa']}")
        lines.append(f"| {veto} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "> 每格是「59題誤放 / 59題漏答 / 15題負向誤放」。誤放是公務底線，必須為 0。",
        "",
    ]

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    adopted = _evaluate(rows, n_max, RERANK_VETO, RERANK_OPEN)
    print(f"[INFO] adopted veto={RERANK_VETO} open={RERANK_OPEN} "
          f"false_accepts={adopted['core_fa']} false_rejects={adopted['core_fr']} "
          f"vault_neg_fa={adopted['vneg_fa']} top1={adopted['t1_ok']}/{adopted['t1_n']}")
    print(f"[OK] wrote {out}")
    # 誤放 > 0 → 非 0 離開碼（與 qa_eval.py 同一條公務底線）
    return 1 if adopted["core_fa"] else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="QA rerank threshold sweep")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe", help="run the cross-encoder and dump candidate scores")
    p.add_argument("--kb", default=str(ROOT / "backend" / "data" / "qa_kb.json"))
    p.add_argument("--candidates", type=int, default=10)
    p.add_argument("--window", type=int, default=0,
                   help="長 chunk 的滑動視窗字元數（0＝不切，整段送）")
    p.add_argument("--stride", type=int, default=450, help="視窗位移（預設重疊 150 字）")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("report", help="render the sweep table from a probe dump")
    p.add_argument("--probe", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_report)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
