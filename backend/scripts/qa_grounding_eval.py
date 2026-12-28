# -*- coding: utf-8 -*-
"""教育訓練 QA 機器人 — **打真 LLM** 的 grounding 評測（2026-09-20）。

與 `qa_eval.py` 的分工（不要搞混，兩者量的不是同一層）
------------------------------------------------------
`qa_eval.py`   刻意注入 echo、**不打 LLM** → 量的是「檢索閘門」單獨的成績。
                它說「誤放 3」指的是閘門放行 3 題，不代表使用者看到 3 個瞎掰答案。
本腳本         打真 LLM 走完整條 `answer_question` → 量的是「使用者實際會看到什麼」。
                閘門放行之後還有兩道：①LLM 自己說資訊不足 ②grounding post-check。

輸出四種結局，**刻意分開統計、不合併**：
    gate_reject     檢索閘門就拒答了（matched=False）
    llm_insufficient LLM 自己說手冊沒寫 → 誠實告知＋附最接近段落
    degraded        LLM 有答，但出處或 grounding 驗不過 → 退回手冊原文直出
    answered        LLM 的答案原樣採用

對負向題（手冊答不了）而言，前三種都算擋住了，`answered` 才是真的漏出去；
對正向題而言，`answered` 與 `degraded` 都算答得出來，但 `degraded` 體驗較差。
**`degraded` 不能算成 `answered`，也不能算成拒答**——那會把兩種完全不同的
使用者體驗混成一個數字。

用法（專案根目錄）：
    .venv\\Scripts\\python.exe backend\\scripts\\qa_grounding_eval.py --label after
    .venv\\Scripts\\python.exe backend\\scripts\\qa_grounding_eval.py --label before \\
        --sets vault_negative,realistic

注意：stdout 只印 ASCII（Windows 主控台 cp950）；中文一律寫進產物檔。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.config import settings  # noqa: E402
from backend.services.qa import answering as _answering  # noqa: E402
from backend.services.qa.answering import (  # noqa: E402
    _citation_label,
    _context_hits,
    answer_question,
)

# grounding post-check 是 2026-09-20 才加的。量「收緊之前」時會把 answering.py
# stash 回舊版（git stash push -- <檔>，見踩雷筆記），那時沒有這個函式——
# 回空清單即可，報表的 residual 欄位自然變成「沒有可驗的宣稱」。
ungrounded_claims = getattr(_answering, "ungrounded_claims", lambda *_a, **_k: [])
from backend.services.qa.kb import load_kb_metadata, load_kb_payload  # noqa: E402
from backend.services.qa.retrieval import chunk_text, hybrid_retrieve  # noqa: E402

TPE = timezone(timedelta(hours=8))
DEFAULT_OUT_DIR = ROOT / "docs" / "devlog"

# --- 產物去敏（2026-09-20）---------------------------------------------------
# 這支腳本的產物會**原樣夾帶手冊段落**：`degraded` 的回答就是檢索到的原文，
# 原文可能含有不宜公開的資訊。產物是要進版控當證據的，因此輸出前一律先遮蔽
# 帳號、密碼與姓名，**不能靠「應該不會撈到那一段」**。
#
# 與轉寫工具的 scrub() 同一個原則：去敏寫在寫檔前的必經之路上，
# 不寄託在上游剛好沒產生敏感字。
_CREDENTIAL_RE = re.compile(r"(密碼|password)\s*[:：]\s*\S+", re.IGNORECASE)
_ACCOUNT_RE = re.compile(r"(帳號)\s*[:：]\s*[A-Za-z0-9_-]+")
# 已確認的真實姓名，與 `qa_vault_check._KNOWN_NAMES` 同一份來源
from backend.scripts.qa_vault_check import _KNOWN_NAMES  # noqa: E402


def scrub(value):
    """遞迴清掉憑證與已知真實姓名。任何寫進產物的字串都要先過這裡。"""
    if isinstance(value, str):
        out = _CREDENTIAL_RE.sub(r"\1：〔已遮蔽，見手冊原件〕", value)
        out = _ACCOUNT_RE.sub(r"\1：〔已遮蔽〕", out)
        for name in _KNOWN_NAMES:
            out = out.replace(name, "〔承辦人〕")
        return out
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value

# 題庫：名稱 → (檔案, origin 篩選)。負向題是本腳本的主角，預設只跑它加上現場題庫，
# 因為打真 LLM 一題數秒，全部 121 題跑下去成本與時間都不划算。
SETS = {
    "vault_negative": ("tests/golden/qa_vault_probe.jsonl", "vault_negative"),
    "split4": ("tests/golden/qa_vault_probe.jsonl", "negative_split_positive"),
    "realistic": ("tests/golden/qa_probe_realistic.jsonl", None),
    "golden": ("tests/golden/qa_golden.jsonl", None),
}
DEFAULT_SETS = "vault_negative,split4,realistic"


def _load(names: list) -> list:
    rows = []
    for name in names:
        rel, origin = SETS[name]
        for line in (ROOT / rel).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if origin and row.get("origin") != origin:
                continue
            row["set"] = name
            rows.append(row)
    return rows


def _passages_for(question: str, chunks: list) -> str:
    """重建送進 LLM 的段落字串（與 answer_question 內部同一套規則）。

    ⚠ 這裡**重跑一次檢索**，所以必須與 `answer_question` 用完全相同的函式，
    否則 grounding 比對的是另一份段落，報表會憑空多出／少掉未落地宣稱。
    """
    hits = hybrid_retrieve(question, chunks)
    if not hits:
        return ""
    hits = _context_hits(hits)
    return "\n\n".join(
        f"【{_citation_label(h['chunk'])}　{h['chunk'].get('title', '')}】\n{chunk_text(h['chunk'])}"
        for h in hits
    )


def classify(res: dict) -> str:
    if not res["matched"]:
        return "gate_reject"
    if not res["degraded"]:
        return "answered"
    if res["answer"].startswith("手冊中沒有直接寫到這題"):
        return "llm_insufficient"
    return "degraded"


def evaluate(chunks: list, cases: list) -> list:
    rows = []
    for i, case in enumerate(cases, 1):
        q = case["question"]
        t0 = time.time()
        res = answer_question(q, chunks)
        elapsed = time.time() - t0
        outcome = classify(res)
        passages = _passages_for(q, chunks) if outcome in ("answered", "degraded") else ""
        missing = (ungrounded_claims(res["answer"], passages, q)
                   if outcome == "answered" else [])
        rows.append({
            "set": case["set"],
            "question": q,
            "expect_matched": case["expect_matched"],
            "outcome": outcome,
            "answer": res["answer"],
            "sources": [s.get("slide") for s in res.get("sources") or []],
            # answered 卻仍有未落地宣稱＝post-check 漏抓，必須看得見
            "residual_ungrounded": missing,
            "seconds": round(elapsed, 1),
            "note": case.get("note", ""),
        })
        print(f"[INFO] {i}/{len(cases)} {outcome} ({elapsed:.1f}s)", flush=True)
    return rows


_OUTCOMES = ("gate_reject", "llm_insufficient", "degraded", "answered")
_OUTCOME_ZH = {
    "gate_reject": "閘門拒答",
    "llm_insufficient": "LLM 誠實告知沒寫",
    "degraded": "退回手冊原文",
    "answered": "採用 LLM 回答",
}


def render(rows: list, label: str, kb_meta: dict, model: str) -> str:
    lines = [
        f"# QA grounding 評測（打真 LLM，{label}）",
        "",
        f"產製時間：{datetime.now(TPE).strftime('%Y-%m-%d %H:%M')}（臺北時間）",
        "",
        "> 本表由 `backend/scripts/qa_grounding_eval.py` 產生，**不得手工輸入**。",
        "> 與 `qa_eval.py` 量的不是同一層：那支不打 LLM、只量檢索閘門；",
        "> 這支走完整條路徑，量的是承辦人實際會看到什麼。",
        "",
        "| 欄位 | 值 |",
        "|---|---|",
        f"| KB | {kb_meta.get('source')}（{kb_meta.get('ingest_version')}，"
        f"alias_scope={kb_meta.get('alias_scope', '—')}） |",
        f"| LLM | `{model}` |",
        "",
        "## 各題庫的結局分布",
        "",
        "| 題庫 | 題數 | 閘門拒答 | LLM 誠實告知 | 退回原文 | 採用 LLM 回答 |",
        "|---|---|---|---|---|---|",
    ]
    by_set: dict = {}
    for r in rows:
        by_set.setdefault(r["set"], []).append(r)
    for name, group in by_set.items():
        counts = {o: sum(1 for r in group if r["outcome"] == o) for o in _OUTCOMES}
        lines.append(
            f"| {name} | {len(group)} | " + " | ".join(str(counts[o]) for o in _OUTCOMES) + " |"
        )

    neg = [r for r in rows if not r["expect_matched"]]
    leaked = [r for r in neg if r["outcome"] == "answered"]
    lines += [
        "",
        f"> 負向題共 {len(neg)} 題，最終**真的回答出去** {len(leaked)} 題。",
        "> 其餘三種結局都沒有把手冊沒寫的內容講成手冊寫過的。",
        "",
        "## 負向題：最終仍回答出去的",
        "",
    ]
    if not leaked:
        lines.append("（無）")
    for r in leaked:
        lines += [
            f"### {r['question']}",
            "",
            f"原標註：`{r['note']}`　來源頁：{r['sources']}",
            "",
            "```",
            r["answer"].strip(),
            "```",
            "",
            f"post-check 未攔到的具體宣稱：{r['residual_ungrounded'] or '（無具體宣稱可驗）'}",
            "",
        ]

    pos = [r for r in rows if r["expect_matched"]]
    dropped = [r for r in pos if r["outcome"] in ("gate_reject", "degraded", "llm_insufficient")]
    lines += [
        "## 正向題：沒有拿到 LLM 回答的",
        "",
        "（收緊 grounding 的代價就在這一段：誤殺會出現在這裡）",
        "",
        "| 題庫 | 問題 | 結局 | 來源頁 |",
        "|---|---|---|---|",
    ]
    for r in dropped:
        lines.append(f"| {r['set']} | {r['question']} | {_OUTCOME_ZH[r['outcome']]} | {r['sources']} |")
    if not dropped:
        lines.append("| — | （無） | — | — |")

    lines += ["", "## 逐題結果", "",
              "| # | 題庫 | 問題 | 期望 | 結局 | 來源頁 | 秒 |", "|---|---|---|---|---|---|---|"]
    for i, r in enumerate(rows, 1):
        lines.append(
            f"| {i} | {r['set']} | {r['question']} | "
            f"{'命中' if r['expect_matched'] else '拒答'} | {_OUTCOME_ZH[r['outcome']]} | "
            f"{r['sources']} | {r['seconds']} |"
        )
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="QA grounding evaluation (real LLM)")
    ap.add_argument("--label", default="after")
    ap.add_argument("--sets", default=DEFAULT_SETS,
                    help=f"comma separated, any of {','.join(SETS)}")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--json-out", type=Path, default=None,
                    help="also dump raw per-question results as JSON")
    args = ap.parse_args(argv)

    names = [n.strip() for n in args.sets.split(",") if n.strip()]
    bad = [n for n in names if n not in SETS]
    if bad:
        print(f"[ERROR] unknown set(s): {bad}", file=sys.stderr)
        return 2

    try:
        payload = load_kb_payload()
    except FileNotFoundError as e:
        print(f"[ERROR] KB not found: {e}", file=sys.stderr)
        return 2
    chunks = payload.get("chunks", [])
    if not chunks:
        print("[ERROR] KB has no chunks", file=sys.stderr)
        return 2

    cases = _load(names)
    print(f"[INFO] chunks={len(chunks)} questions={len(cases)} "
          f"llm={settings.OLLAMA_MODEL}", flush=True)

    # 去敏掛在**產出之後、所有寫檔之前**的單一點：md 與 json 都吃同一份 rows，
    # 少掛一個出口就等於沒掛（階段 9「守門只掛一個入口＝沒掛」的同一條教訓）。
    rows = scrub(evaluate(chunks, cases))
    md = render(rows, args.label, load_kb_metadata(), settings.OLLAMA_MODEL)

    out = args.out or (DEFAULT_OUT_DIR / f"qa_grounding_{args.label}.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(rows, ensure_ascii=False, indent=1),
                                 encoding="utf-8")

    neg = [r for r in rows if not r["expect_matched"]]
    leaked = sum(1 for r in neg if r["outcome"] == "answered")
    pos = [r for r in rows if r["expect_matched"]]
    got = sum(1 for r in pos if r["outcome"] == "answered")
    print(f"[INFO] negatives={len(neg)} answered={leaked} | "
          f"positives={len(pos)} answered={got}")
    print(f"[OK] wrote {out.relative_to(ROOT)}")
    # 負向題只要有一題最終被回答出去就回非 0：這是公務底線，供 CI 直接擋。
    return 1 if leaked else 0


if __name__ == "__main__":
    raise SystemExit(main())
