# -*- coding: utf-8 -*-
"""QA 知識庫 vault 紅旗檢查（階段 3：程式先驗，人只看紅旗）。

呼應專案說明文件「驗收優先寫成程式，不要用眼睛看」：
外部模型產出的筆記一律先過這支，只有紅旗清單才送人工。零 token 抓錯。

檢查項目
--------
R1 verify_tokens 回驗   每條必須出現在來源原文（emic 看 source.slides 指到的投影片；
                        report/opendata 看 source.files 指到的專案文件）
R2 數字/代號回驗        正文出現的數字與 ASCII 代號必須在來源原文出現（防編造時限/帳號/表號）
R3 連結完整性           [[連結]] 指向的 id 必須存在；id 全庫唯一
R4 涵蓋率               每一頁 slide 至少被一篇 note 涵蓋（沒有知識被吃掉）
R5 個資                 人名、密碼、email、手機不得出現（vault 要進版控）
R6 frontmatter          必填欄位齊全、型別正確

離開碼：0 = 全綠；1 = 有紅旗；2 = 環境/輸入問題。

用法：
    .venv\\Scripts\\python.exe backend\\scripts\\qa_vault_check.py
    .venv\\Scripts\\python.exe backend\\scripts\\qa_vault_check.py --json out.json

注意：stdout 只印 ASCII（Windows 主控台 cp950）；中文明細寫進報表檔。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

VAULT_DIR = ROOT / "QA RAG" / "vault"
KB_PATH = ROOT / "backend" / "data" / "qa_kb.json"
SOURCE_JSON = ROOT / "QA RAG" / "_slide_source.json"   # 由 qa_ingest 匯出的逐頁原文
REPORT_PATH = ROOT / "QA RAG" / "_vault_check_report.md"

REQUIRED_FIELDS = ("id", "title", "domain", "aliases", "source")
VALID_DOMAINS = {"emic", "report", "opendata"}

# R2：正文中需要回驗的 token。
# 數字（含全形）與 ASCII 代號（ABC999、A1a、E004…）。
_NUM_RE = re.compile(r"\d+")
_CODE_RE = re.compile(r"[A-Za-z]+\d+[A-Za-z]*")
# R2 白名單：與手冊內容無關的結構性數字（條列序號、章節號），不回驗。
_STRUCTURAL_LINE_RE = re.compile(r"^\s{0,3}(\d+)[.、)]\s")

# R5：個資樣式
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(r"09\d{2}[- ]?\d{3}[- ]?\d{3}")
# 疑似帳號密碼的字串一律不得落地
_PASSWORD_RE = re.compile(r"(?i)\b[a-z]{2,4}\d{2,4}@\w+")

# 姓名偵測分兩層，因為「純姓氏開頭 3 字」的規則誤報率極高
# （實測「累計**方式統**計」會被當成人名「方式統」）：
#   R5a 已確認的真實姓名 → 硬比對，永遠攔。
#       這份清單來自 2026-09-19 對來源簡報的掃描結果，新增前必須先在來源裡確認。
#   R5b 人名情境偵測 → 只有緊跟在「承辦人/結案人員/姓名…」之後才算，避免誤報。
_KNOWN_NAMES = {"王小明"}
_SURNAMES = (
    "陳林黃張李王吳劉蔡楊許鄭謝郭洪曾邱廖賴徐周葉蘇莊呂江何蕭羅高潘"
    "簡朱鍾游詹胡施沈余趙盧梁杜顏柯翁方孫戴范宋鄧溫侯"
)
_PERSON_CONTEXT = r"(?:承辦人|結案人員|處理人員|填寫人|聯絡人|報告人|姓名|人員)"
_NAME_CTX_RE = re.compile(
    r"%s[：:\s]{0,3}([%s][一-鿿]{1,2})" % (_PERSON_CONTEXT, _SURNAMES)
)
# 人名情境誤報白名單：情境詞後面接的其實是職稱或通用詞
_NAME_ALLOW = {"姓名", "人員", "簽名", "註記"}


def _split_frontmatter(text: str):
    """回 (frontmatter_dict, body)。frontmatter 解析失敗回 (None, text)。"""
    if not text.startswith("---"):
        return None, text
    end = text.find("\n---", 3)
    if end == -1:
        return None, text
    raw = text[3:end].strip("\n")
    body = text[end + 4:].lstrip("\n")
    try:
        import yaml
        return yaml.safe_load(raw) or {}, body
    except Exception:  # noqa: BLE001
        return None, body


def _load_doc_source(files) -> str:
    """report／opendata domain 的回驗語料：直接讀 `source.files` 指到的原始文件。

    emic domain 回驗的是投影片原文，但另外兩個 domain 的來源是專案內的規則／對照文件。
    少了這條，那兩個 domain 的 R1/R2 會因為「corpus 是空的」而整段跳過——
    「程式先驗」就變成只對 1/3 的筆記有效，而報表上看起來一樣是全綠。
    """
    parts = []
    for rel in files or []:
        path = (ROOT / str(rel)).resolve()
        try:
            path.relative_to(ROOT)          # 不允許跳出專案讀任意檔案
        except ValueError:
            continue
        if path.exists() and path.is_file():
            try:
                parts.append(path.read_text(encoding="utf-8", errors="ignore"))
            except Exception:  # noqa: BLE001
                continue
    return "\n".join(parts)


def _load_slide_source() -> dict:
    """逐頁原文（頁碼 -> 文字）。優先讀 _slide_source.json，退回從舊 KB 取。

    回驗必須對著**來源原文**，不能對著模型自己的產物（那是自我證成）。
    """
    if SOURCE_JSON.exists():
        raw = json.loads(SOURCE_JSON.read_text(encoding="utf-8"))
        return {int(k): v for k, v in raw.items()}
    if KB_PATH.exists():
        kb = json.loads(KB_PATH.read_text(encoding="utf-8"))
        out = {}
        for c in kb.get("chunks", []):
            slide = c.get("slide")
            if slide is None:
                continue
            out[int(slide)] = " ".join(
                s for s in (c.get("title", ""), c.get("text", ""), c.get("enriched_text", ""))
                if s
            )
        return out
    return {}


def _norm(s: str) -> str:
    """回驗前正規化：去空白、markdown 強調符號與全形/半形差異，避免排版差異造成假紅旗。

    ⚠ markdown 的 `**粗體**` 必須拿掉：實測來源文件寫
    `支援縣市**害**應變處理情形`（把錯字標粗體）、`實測可用端點 **39 個**`，
    筆記引用的是同一串字但沒有星號 → 不拿掉就會報「原文找不到」這種假紅旗，
    而假紅旗多了，真紅旗就沒人看了。底線不動（`run_id` 這類識別碼會被改掉）。
    """
    table = str.maketrans("０１２３４５６７８９（）：，、％", "0123456789():,,%")
    return re.sub(r"[\s*`]+", "", s.translate(table))


def _body_tokens_to_verify(body: str, slides=()) -> tuple[set, set]:
    """回 (數字集合, 代號集合)，已濾掉條列序號等結構性數字。

    `slides` 是本篇宣告的來源頁；正文寫「第28頁畫面…」是**出處自註**，
    那個 28 不是手冊內容，不該拿去回驗（頁碼本來就不一定印在該頁畫面上）。
    只放行宣告過的頁碼——寫「第50頁」而來源沒有第 50 頁，仍然要紅旗（那才是串頁）。
    """
    declared = {str(s) for s in slides}
    nums, codes = set(), set()
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "|---", "---")):
            continue
        # [[連結]] 與 frontmatter 式的 key: 不回驗
        cleaned = re.sub(r"\[\[[^\]]+\]\]", " ", line)
        # 出處自註「第N頁」：N 在宣告的來源頁裡才拿掉
        cleaned = re.sub(
            r"第\s*(\d+)\s*頁",
            lambda m: " " if m.group(1) in declared else m.group(0),
            cleaned,
        )
        # 產品名「EMIC 2.0」的版本號不是手冊資料
        cleaned = cleaned.replace("EMIC 2.0", " ").replace("EMIC2.0", " ")
        structural = _STRUCTURAL_LINE_RE.match(cleaned)
        if structural:
            cleaned = cleaned[structural.end():]
        for m in _CODE_RE.findall(cleaned):
            codes.add(m)
        # 代號內含的數字不重複回驗
        without_codes = _CODE_RE.sub(" ", cleaned)
        for m in _NUM_RE.findall(without_codes):
            nums.add(m)
    return nums, codes


def check_note(path: Path, source: dict, all_ids: set) -> list:
    """回傳這篇 note 的紅旗清單（每筆 dict）。"""
    flags = []

    def flag(rule, msg):
        flags.append({"file": path.name, "rule": rule, "message": msg})

    text = path.read_text(encoding="utf-8")
    fm, body = _split_frontmatter(text)

    # --- R6 frontmatter -----------------------------------------------------
    if fm is None:
        flag("R6", "frontmatter 解析失敗或缺少 --- 區塊")
        return flags
    for field in REQUIRED_FIELDS:
        if not fm.get(field):
            flag("R6", f"缺少必填欄位 `{field}`")
    if fm.get("domain") and fm["domain"] not in VALID_DOMAINS:
        flag("R6", f"domain `{fm['domain']}` 不在 {sorted(VALID_DOMAINS)}")
    if fm.get("aliases") is not None and not isinstance(fm.get("aliases"), list):
        flag("R6", "aliases 必須是清單")

    src = fm.get("source") or {}
    slides = src.get("slides") or []
    if not isinstance(slides, list):
        flag("R6", "source.slides 必須是清單")
        slides = []
    files = src.get("files") or []
    if not isinstance(files, list):
        flag("R6", "source.files 必須是清單")
        files = []
    if not slides and not files:
        # 兩者皆無 = 這篇沒有任何可回驗的來源，R1/R2 會整段跳過而報表仍是綠的。
        flag("R6", "source 既無 slides 也無 files，本篇無法回驗")

    # 來源原文（本篇所有來源頁 + 來源文件合併）
    raw_corpus = " ".join(
        [source.get(int(s), "") for s in slides if str(s).isdigit()]
        + [_load_doc_source(files)]
    )
    corpus = _norm(raw_corpus)
    origin = slides or files

    # --- R1 verify_tokens ---------------------------------------------------
    for tok in (fm.get("verify_tokens") or []):
        if _norm(str(tok)) not in corpus:
            flag("R1", f"verify_token「{tok}」在來源 {origin} 的原文中找不到")

    # --- R2 數字與代號回驗 ---------------------------------------------------
    if corpus:
        nums, codes = _body_tokens_to_verify(body, slides)
        for n in sorted(nums):
            if n not in corpus:
                flag("R2", f"正文數字「{n}」在來源 {origin} 原文中找不到（疑似編造或串頁）")
        for c in sorted(codes):
            if _norm(c).lower() not in corpus.lower():
                flag("R2", f"正文代號「{c}」在來源 {origin} 原文中找不到")
    elif origin:
        flag("R2", f"來源 {origin} 取不到原文，無法回驗")

    # --- R3 連結 -------------------------------------------------------------
    for link in re.findall(r"\[\[([^\]]+)\]\]", text):
        if link not in all_ids:
            flag("R3", f"連結 [[{link}]] 指向不存在的 note")

    # --- R5 個資 -------------------------------------------------------------
    blob = text
    if _PASSWORD_RE.search(blob):
        flag("R5", "出現疑似帳號密碼的字串——密碼一律遮蔽")
    for email in set(_EMAIL_RE.findall(blob)):
        flag("R5", f"出現 email：{email}")
    for phone in set(_PHONE_RE.findall(blob)):
        flag("R5", f"出現手機號碼：{phone}")
    for name in sorted(n for n in _KNOWN_NAMES if n in blob):
        flag("R5", f"出現已知真實姓名「{name}」——畫面人名一律改寫為〔承辦人〕")
    for name in sorted(set(_NAME_CTX_RE.findall(blob))):
        if name in _NAME_ALLOW or name in _KNOWN_NAMES:
            continue  # 已知姓名上面報過了，不重複
        flag("R5", f"人名情境偵測到「{name}」——請確認是否為真實姓名（誤報請加白名單）")

    return flags


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="QA vault red-flag check")
    ap.add_argument("--vault", type=Path, default=VAULT_DIR)
    ap.add_argument("--report", type=Path, default=REPORT_PATH)
    ap.add_argument("--json", type=Path, default=None)
    args = ap.parse_args(argv)

    if not args.vault.exists():
        print(f"[ERROR] vault not found: {args.vault}", file=sys.stderr)
        return 2

    notes = sorted(args.vault.rglob("*.md"))
    notes = [p for p in notes if not p.name.startswith("_")]
    if not notes:
        print(f"[ERROR] no notes under {args.vault}", file=sys.stderr)
        return 2

    source = _load_slide_source()
    if not source:
        print("[WARN] slide source unavailable; R1/R2 will report as unverifiable",
              file=sys.stderr)

    # 先收齊所有 id（R3 連結檢查與唯一性需要）
    all_ids, dup_ids, id_owner = set(), [], {}
    for p in notes:
        fm, _ = _split_frontmatter(p.read_text(encoding="utf-8"))
        nid = (fm or {}).get("id")
        if not nid:
            continue
        if nid in all_ids:
            dup_ids.append({"file": p.name, "rule": "R3",
                            "message": f"id `{nid}` 與 {id_owner[nid]} 重複"})
        all_ids.add(nid)
        id_owner.setdefault(nid, p.name)

    flags = list(dup_ids)
    covered = set()
    for p in notes:
        flags.extend(check_note(p, source, all_ids))
        fm, _ = _split_frontmatter(p.read_text(encoding="utf-8"))
        for s in ((fm or {}).get("source") or {}).get("slides") or []:
            if str(s).isdigit():
                covered.add(int(s))

    # --- R4 涵蓋率 -----------------------------------------------------------
    missing = sorted(set(source) - covered) if source else []
    for s in missing:
        flags.append({"file": "-", "rule": "R4",
                      "message": f"第 {s} 頁沒有被任何 note 涵蓋（知識被吃掉）"})

    # --- 報表 ---------------------------------------------------------------
    by_rule = {}
    for f in flags:
        by_rule.setdefault(f["rule"], []).append(f)

    lines = [
        "# QA vault 紅旗檢查報表",
        "",
        f"note 數：{len(notes)}　來源頁數：{len(source)}　涵蓋頁數：{len(covered)}",
        f"**紅旗總數：{len(flags)}**",
        "",
        "| 規則 | 說明 | 筆數 |",
        "|---|---|---|",
        f"| R1 | verify_tokens 回驗不到原文 | {len(by_rule.get('R1', []))} |",
        f"| R2 | 數字/代號在來源找不到 | {len(by_rule.get('R2', []))} |",
        f"| R3 | 連結壞掉或 id 重複 | {len(by_rule.get('R3', []))} |",
        f"| R4 | 有頁面沒被涵蓋 | {len(by_rule.get('R4', []))} |",
        f"| R5 | 個資/密碼 | {len(by_rule.get('R5', []))} |",
        f"| R6 | frontmatter 不合格 | {len(by_rule.get('R6', []))} |",
        "",
    ]
    if flags:
        lines += ["## 紅旗明細", "", "| 檔案 | 規則 | 說明 |", "|---|---|---|"]
        for f in flags:
            lines.append(f"| {f['file']} | {f['rule']} | {f['message']} |")
    else:
        lines.append("## 全綠，沒有紅旗")

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if args.json:
        args.json.write_text(json.dumps(flags, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[INFO] notes={len(notes)} slides={len(source)} covered={len(covered)}")
    for rule in ("R1", "R2", "R3", "R4", "R5", "R6"):
        print(f"[INFO] {rule}={len(by_rule.get(rule, []))}")
    print(f"[{'FAIL' if flags else 'OK'}] flags={len(flags)} report={args.report.name}")
    return 1 if flags else 0


if __name__ == "__main__":
    raise SystemExit(main())
