# -*- coding: utf-8 -*-
"""教育訓練 QA 機器人 — 知識庫建置（DEVLOG-034，一次性／手冊改版時重跑）。

PPTX 逐頁抽文字（標題/內文/表格/備忘稿）＋ 截圖轉寫（Gemini vision，一次性、
以圖片 SHA-256 快取於 QA RAG/_enrich_cache.json，之後重跑永不重送雲端）
→ 嵌入（與 A4 同款 SentenceTransformer）→ 輸出 backend/data/qa_kb.json。

降級路線：無 GEMINI_API_KEY 或轉寫失敗 → 跳過該頁轉寫，純文字 KB 照樣產出。
content_hash 沒變的頁直接沿用舊向量（半年改版重匯入只算增量）。

用法（專案根目錄）：
    .venv\\Scripts\\python.exe -m backend.scripts.qa_ingest
    （加 --no-enrich 可跳過 Gemini 截圖轉寫）

注意：stdout 只印 ASCII（Windows 主控台 cp950）。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import backend.config  # noqa: E402,F401  (load_dotenv → GEMINI_API_KEY 可用)
from backend.config import settings  # noqa: E402
from backend.isa.primitives import _gemini_extract_text, _resolve_gemini_keys  # noqa: E402
from backend.services.qa.retrieval import _tokenize  # noqa: E402  (T6：ingest 時預算 chunk tokens)

PPTX_PATH = ROOT / "QA RAG" / "教育訓練教材.pptx"  # 公開版不含教材，請自行放入機關教材
CACHE_PATH = ROOT / "QA RAG" / "_enrich_cache.json"
KB_PATH = ROOT / "backend" / "data" / "qa_kb.json"

VAULT_DIR = ROOT / "QA RAG" / "vault"

# KB 結構/治理版本：metadata schema 或 ingest 規則變動時手動 +1（與 embedding 維度無關）。
# v3（T6）：每個 chunk 預存 jieba tokens，retrieval 不再每查重斷詞。
# v4（階段 4）：來源由 PPTX 一頁一 chunk 改為 vault 一個知識單元一 chunk；
#              chunk 增 id/domain/slides/aliases/links/token_freq/doc_len。
# v5（2026-09-20）：PPTX 路徑（頁級 chunk）掛上 vault 的 aliases——見 _slide_alias_map。
INGEST_VERSION = 5

# 頁級 chunk 要不要掛 vault 別名，以及掛到什麼程度（`--alias-scope`）。
# 預設值由實測決定，不是憑感覺挑的。
ALIAS_SCOPES = ("off", "aliases", "aliases+variants")
DEFAULT_ALIAS_SCOPE = "aliases"

MIN_IMAGE_PX = 200          # 寬或高小於此視為圖示，不送轉寫
ENRICH_SLEEP_SEC = 3.0      # 免費層 RPM 保護
GEMINI_TIMEOUT = 120.0

_VISION_PROMPT = (
    "這是消防局 EMIC 2.0 教育訓練簡報的一頁截圖。"
    "請用繁體中文描述這頁在教什麼系統操作：畫面是哪個功能、"
    "有哪些欄位/按鈕、操作步驟為何。條列重點、200 字以內。"
    "只描述畫面內容，不要編造看不到的東西。"
)


def _sha256_file(path: Path) -> str:
    """來源檔指紋：整檔 bytes 的 SHA-256（供 KB metadata 記錄來源 PPTX 版本）。"""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _gemini_vision(image_bytes: bytes, mime: str):
    """送單張圖給 Gemini 轉寫；多金鑰輪替（429 換下一把），全失敗回 None。"""
    import urllib.error
    import urllib.request

    keys = _resolve_gemini_keys(None)
    if not keys:
        return None

    payload = {
        "contents": [{
            "role": "user",
            "parts": [
                {"text": _VISION_PROMPT},
                {"inline_data": {
                    "mime_type": mime,
                    "data": base64.b64encode(image_bytes).decode("ascii"),
                }},
            ],
        }],
    }
    data = json.dumps(payload).encode("utf-8")
    model = "gemini-flash-latest"

    for idx, key in enumerate(keys, 1):
        url = (
            "https://generativelanguage.googleapis.com/v1beta"
            f"/models/{model}:generateContent?key={key}"
        )
        backoff = 5.0
        for attempt in range(1, 4):
            req = urllib.request.Request(
                url, data=data,
                headers={"Content-Type": "application/json"}, method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=GEMINI_TIMEOUT) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                return _gemini_extract_text(body)
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 3:
                    time.sleep(backoff)
                    backoff *= 2
                    continue
                if e.code == 429:
                    print(f"[WARN] key#{idx} quota exhausted, rotating")
                    break  # 換下一把金鑰
                print(f"[WARN] gemini HTTP {e.code}")
                return None
            except Exception as e:  # noqa: BLE001
                print(f"[WARN] gemini error: {type(e).__name__}")
                return None
    return None


def _slide_texts(slide):
    """回傳 (title, 其餘文字含表格與備忘稿)。"""
    parts = []
    for sh in slide.shapes:
        if sh.has_text_frame:
            t = sh.text_frame.text.strip()
            if t:
                parts.append(t)
        if getattr(sh, "has_table", False):
            try:
                for row in sh.table.rows:
                    cells = " | ".join(c.text.strip() for c in row.cells)
                    if cells.strip(" |"):
                        parts.append(cells)
            except Exception:  # noqa: BLE001
                pass

    # 標題：取 title placeholder；沒有就拿第一段文字前 30 字
    title = ""
    try:
        if slide.shapes.title is not None:
            title = slide.shapes.title.text.strip()
    except Exception:  # noqa: BLE001
        title = ""
    if not title and parts:
        title = parts[0][:30]
    body = "\n".join(p for p in parts if p != title)

    notes = ""
    try:
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()
    except Exception:  # noqa: BLE001
        pass
    if notes:
        body = (body + "\n" + notes).strip()
    return title, body


def _largest_image(slide):
    """取該頁最大內嵌圖片（過濾小圖示）；回 (bytes, mime) 或 None。"""
    best = None
    best_px = 0
    for sh in slide.shapes:
        if sh.shape_type != 13:  # MSO_SHAPE_TYPE.PICTURE
            continue
        try:
            img = sh.image
            w, h = img.size
            if w < MIN_IMAGE_PX or h < MIN_IMAGE_PX:
                continue
            if w * h > best_px:
                best_px = w * h
                best = (img.blob, img.content_type)
        except Exception:  # noqa: BLE001
            continue
    return best


def _slide_alias_map(vault_dir: Path, scope: str = DEFAULT_ALIAS_SCOPE) -> dict:
    """vault 的別名 → 頁碼。回 {頁碼: {"aliases": [...], "question_variants": [...],
    "note_ids": [...]}}。

    為什麼要有這一段（2026-09-20，階段 5 之後的第 3 項待辦）
    ------------------------------------------------------
    階段 4 實測：把 vault 一整篇當一個 chunk **排序變好、拒答變差**，
    病因是結構性的（chunk 變大 → 任何問題的 kw 覆蓋率都上升 → 手冊沒寫的問題
    也拿得到高分）。所以 KB 切換取消，仍用 47 頁的頁級 chunk。

    但 vault 真正值錢的東西不是「把幾頁併成一篇」，而是外部模型寫的**承辦口語↔手冊術語
    對照**（`aliases`）：承辦說「沒東西可以填」，手冊寫「無資料可填報」，
    字面與向量都對不上。把這份對照掛回**頁級** chunk，就留住了好處、
    避開長 chunk 的放大效應——別名只加在該筆記涵蓋的那幾頁，不是加在整份語料。

    `scope` 的兩檔差別很大，所以做成參數而不是寫死：
      `aliases`            只掛短語對照（207 條）。詞彙面的橋。
      `aliases+variants`   連整句 question_variants（149 條）也掛上去。
                           那等於把「題目」寫進被檢索的文件裡，kw 覆蓋率會大幅上升，
                           **誤放風險也跟著上升**——採用前必須看掃描表。

    沒有 vault（別台機器、或被 gitignore 掉）→ 回空 dict，KB 照樣建得起來。
    """
    if scope not in ALIAS_SCOPES:
        raise ValueError(f"alias scope must be one of {ALIAS_SCOPES}: {scope!r}")
    vault_dir = Path(vault_dir)
    if scope == "off":
        return {}
    if not vault_dir.exists():
        # 沒有 vault 照樣建得起來，但建出來的是**別名為空的另一份 KB**。
        # 大聲說出來：安靜地少掉 207 條口語對照，只會在評測數字上變成
        # 一個找不到原因的退步（vault 目前還沒 commit，別台機器 checkout 就是這樣）。
        print(f"[WARN] alias_scope={scope} 但找不到 vault：{vault_dir}"
              " -> 本次建出來的 KB 不含任何別名")
        return {}

    out: dict = {}
    for note_id, fm, _body in _vault_notes(vault_dir):
        slides = [int(s) for s in (fm.get("source") or {}).get("slides") or []]
        if not slides:
            continue  # report/opendata domain 沒有投影片，掛不到任何一頁
        aliases = [str(a) for a in (fm.get("aliases") or [])]
        variants = ([str(q) for q in (fm.get("question_variants") or [])]
                    if scope == "aliases+variants" else [])
        for slide in slides:
            entry = out.setdefault(
                slide, {"aliases": [], "question_variants": [], "note_ids": []}
            )
            # 同一頁可能被多筆筆記涵蓋 → 累加而不是覆蓋（覆蓋會靜靜吃掉後幾筆）
            entry["aliases"] += [a for a in aliases if a not in entry["aliases"]]
            entry["question_variants"] += [
                q for q in variants if q not in entry["question_variants"]
            ]
            if note_id not in entry["note_ids"]:
                entry["note_ids"].append(note_id)
    return out


def build_kb(
    enrich: bool = True,
    source_pptx: Path = PPTX_PATH,
    out: Path = KB_PATH,
    cache: Path = CACHE_PATH,
    force: bool = False,
    vault_dir: Path = VAULT_DIR,
    alias_scope: str = DEFAULT_ALIAS_SCOPE,
) -> dict:
    """建 KB。路徑可注入（預設＝模組全域，不帶參數行為不變，方便測試）。

    force=True：忽略既有 KB 的向量沿用 → 強制重算所有 vectors。
    （目前 force 只作用於向量；Gemini 截圖轉寫仍沿用 cache，避免重打雲端配額。）
    alias_scope：頁級 chunk 要不要掛 vault 別名，見 `_slide_alias_map`。
    """
    from pptx import Presentation

    source_pptx = Path(source_pptx)
    out = Path(out)
    cache_path = Path(cache)

    enrich_cache = {}
    if cache_path.exists():
        enrich_cache = json.loads(cache_path.read_text(encoding="utf-8"))

    old_vectors = {}
    if not force and out.exists():
        try:
            old = json.loads(out.read_text(encoding="utf-8"))
            old_vectors = {
                c["content_hash"]: c.get("vector")
                for c in old.get("chunks", []) if c.get("content_hash")
            }
        except Exception:  # noqa: BLE001
            old_vectors = {}

    alias_map = _slide_alias_map(vault_dir, alias_scope)

    prs = Presentation(str(source_pptx))
    chunks = []
    enriched_n = cached_n = 0

    for i, slide in enumerate(prs.slides, 1):
        title, body = _slide_texts(slide)
        enriched_text = ""

        if enrich:
            img = _largest_image(slide)
            if img is not None:
                blob, mime = img
                key = hashlib.sha256(blob).hexdigest()
                if key in enrich_cache:
                    enriched_text = enrich_cache[key]
                    cached_n += 1
                    print(f"[OK] slide {i}: enrich cache hit")
                else:
                    text = _gemini_vision(blob, mime)
                    if text:
                        enrich_cache[key] = text
                        enriched_text = text
                        enriched_n += 1
                        cache_path.write_text(
                            json.dumps(enrich_cache, ensure_ascii=False, indent=1),
                            encoding="utf-8",
                        )
                        print(f"[OK] slide {i}: enriched via gemini ({len(text)} chars)")
                        time.sleep(ENRICH_SLEEP_SEC)
                    else:
                        print(f"[WARN] slide {i}: enrich failed, text-only")

        overlay = alias_map.get(i, {})
        aliases = list(overlay.get("aliases") or [])
        variants = list(overlay.get("question_variants") or [])

        # 別名要進 `content`（＝向量與 content_hash 的輸入），否則：
        #   ①嵌入看不到別名，只有關鍵字那半受益
        #   ②hash 不變 → 下次重建會沿用**沒有別名**的舊向量，靜默失效
        content = "\n".join(
            p for p in (title, body, enriched_text, " ".join(aliases + variants)) if p
        ).strip()
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        # T6：ingest 時就把該頁 jieba tokens 算好存進 KB，retrieval 查詢時直接取用。
        # 別名併進 tokens 才是它真正生效的地方（同 build_kb_from_vault 的作法）。
        tokens = sorted(_tokenize(
            " ".join([title, body, enriched_text] + aliases + variants)
        ))
        chunks.append({
            "slide": i,
            "title": title,
            "text": body,
            "enriched_text": enriched_text,
            # rerank._passage 會讀 aliases；空清單也保留鍵，形狀才穩定
            "aliases": aliases,
            "question_variants": variants,
            "alias_note_ids": list(overlay.get("note_ids") or []),
            "content_hash": content_hash,
            "tokens": tokens,
        })

    # 嵌入（content_hash 相同 → 沿用舊向量，半年改版只算增量）
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(settings.EMBEDDING_MODEL)
    reused = computed = 0
    for c in chunks:
        cached_vec = old_vectors.get(c["content_hash"])
        if cached_vec:
            c["vector"] = cached_vec
            reused += 1
            continue
        # 別名一併嵌入：只進 tokens 的話，「口語↔術語對不上」只有關鍵字那半救得到
        text = " ".join(
            [c["title"], c["text"], c["enriched_text"]]
            + c["aliases"] + c["question_variants"]
        ).strip() or "(blank)"
        raw = model.encode(text)
        c["vector"] = raw.tolist() if hasattr(raw, "tolist") else list(raw)
        computed += 1

    kb = {
        "version": 1,                              # 既有鍵，保留 back-compat
        "ingest_version": INGEST_VERSION,          # KB 治理版本
        "source": source_pptx.name,                # 既有鍵
        "source_file_hash": _sha256_file(source_pptx),  # 來源 PPTX 指紋
        "model": settings.EMBEDDING_MODEL,         # 既有鍵
        "embedding_model": settings.EMBEDDING_MODEL,    # 新鍵名（與 model 同值）
        # 別名覆蓋的組態要進 KB metadata：否則看到一份 KB 分不出它掛了別名沒有
        "alias_scope": alias_scope,
        "alias_slides": len(alias_map),
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "chunks": chunks,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(kb, ensure_ascii=False), encoding="utf-8")

    print(f"[DONE] slides={len(chunks)} enriched_new={enriched_n} "
          f"enrich_cache={cached_n} vec_reused={reused} vec_computed={computed} "
          f"alias_scope={alias_scope} alias_slides={len(alias_map)}")
    print("[DONE] kb -> backend/data/qa_kb.json")
    return kb


# =============================================================================
# 階段 4：改由 vault 建 KB（一個知識單元 = 一個 chunk）
# =============================================================================
# 為什麼換掉「一頁一 chunk」：結案流程橫跨 36~39 頁、開設專案橫跨 12~14 頁，
# TOP_K=3 常常只撈到流程的一半，而相鄰頁用字高度重疊 → top-1 容易挑錯頁。
#
# PPTX 路徑（`build_kb`）**刻意保留**：它是 `qa_vault_check` 的 R1/R2 回驗語料來源，
# 也是出事時的回退路線。


def _vault_notes(vault_dir: Path) -> list:
    """讀 vault 的所有 note，回 [(id, frontmatter, body)]，依 id 排序。"""
    from backend.scripts.qa_vault_check import _split_frontmatter

    out = []
    for path in sorted(Path(vault_dir).rglob("*.md")):
        if path.name.startswith("_"):
            continue
        fm, body = _split_frontmatter(path.read_text(encoding="utf-8"))
        if not fm or not fm.get("id"):
            continue
        out.append((fm["id"], fm, body))
    return sorted(out, key=lambda x: x[0])


def _section_headings(body: str) -> list:
    return [ln.lstrip("# ").strip() for ln in body.splitlines() if ln.startswith("## ")]


def _token_freq(text: str) -> dict:
    """token -> 出現次數。

    ⚠ 這是階段 4 特地補上的：舊 KB 的 `tokens` 是**去重集合**，詞頻在建庫當下
    就已遺失，所以階段 5 只做得出 BM25 的 IDF 那一半（TF 飽和與長度正規化做不了）。
    存下詞頻與文件長度，完整 BM25 才有材料——**現在不用，但不存就永遠補不回來**。
    """
    import jieba

    from backend.services.qa.retrieval import _STOPWORDS

    freq: dict = {}
    for tok in jieba.lcut(text):
        tok = tok.strip().lower()
        # 與 `_tokenize` 同一套濾法（停用詞、單字元中文），否則詞頻與 tokens 對不上
        if not tok or tok in _STOPWORDS:
            continue
        if len(tok) < 2 and not tok.isascii():
            continue
        freq[tok] = freq.get(tok, 0) + 1
    return freq


def build_kb_from_vault(
    vault_dir: Path = VAULT_DIR,
    out: Path = KB_PATH,
    force: bool = False,
) -> dict:
    """由 vault 建 KB。chunk = 一個知識單元，不是一頁。

    `slide` 欄位保留（取 `slides[0]`，doc domain 為 None）→ 前端與 API schema
    `ok/matched/degraded/answer/sources` 零改動（C1–C7 全程鎖定的合約不能動）。
    """
    vault_dir = Path(vault_dir)
    out = Path(out)
    notes = _vault_notes(vault_dir)
    if not notes:
        raise FileNotFoundError(f"no notes under {vault_dir}")

    old_vectors = {}
    if not force and out.exists():
        try:
            old = json.loads(out.read_text(encoding="utf-8"))
            old_vectors = {
                c["content_hash"]: c.get("vector")
                for c in old.get("chunks", []) if c.get("content_hash")
            }
        except Exception:  # noqa: BLE001
            old_vectors = {}

    chunks = []
    for note_id, fm, body in notes:
        slides = [int(s) for s in (fm.get("source") or {}).get("slides") or []]
        aliases = [str(a) for a in (fm.get("aliases") or [])]
        variants = [str(q) for q in (fm.get("question_variants") or [])]
        links = re.findall(r"\[\[([^\]]+)\]\]", body)
        title = str(fm.get("title") or note_id)
        summary = str(fm.get("summary") or "")

        # tokens 併入 aliases 與 question_variants——**這是別名真正生效的地方**。
        # 只把它們寫進筆記、不灌進 tokens，承辦的口語問法一樣撈不到。
        surface = " ".join([title, summary, body] + aliases + variants)
        tokens = sorted(_tokenize(surface))
        freq = _token_freq(surface)

        content = f"{title}\n{summary}\n{body}\n{' '.join(aliases + variants)}".strip()
        chunks.append({
            "id": note_id,
            "title": title,
            "domain": fm.get("domain", ""),
            "slides": slides,
            # back-compat：舊呼叫端只認得單一 slide
            "slide": slides[0] if slides else None,
            "summary": summary,
            "text": body,
            "enriched_text": "",
            "aliases": aliases,
            "question_variants": variants,
            "links": links,
            "source_files": list((fm.get("source") or {}).get("files") or []),
            "tokens": tokens,
            "token_freq": freq,
            # BM25 的長度正規化要的是「總詞數（含重複）」，不是去重後的詞彙量
            "doc_len": sum(freq.values()),
            "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        })

    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(settings.EMBEDDING_MODEL)
    reused = computed = 0
    for c in chunks:
        cached = old_vectors.get(c["content_hash"])
        if cached:
            c["vector"] = cached
            reused += 1
            continue
        # 嵌入「標題＋摘要＋別名＋各段標題」，不是整篇：
        # 整篇丟進去會被步驟細節稀釋掉主題語意（384 維模型對長文特別明顯）。
        headings = " ".join(_section_headings(c["text"]))
        text = " ".join(
            [c["title"], c["summary"], " ".join(c["aliases"]), headings]
        ).strip() or "(blank)"
        raw = model.encode(text)
        c["vector"] = raw.tolist() if hasattr(raw, "tolist") else list(raw)
        computed += 1

    vault_hash = hashlib.sha256(
        "".join(
            hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(vault_dir).rglob("*.md"))
        ).encode("ascii")
    ).hexdigest()

    kb = {
        "version": 1,                              # 既有鍵，保留 back-compat
        "ingest_version": INGEST_VERSION,
        "source": "QA RAG/vault",
        "source_file_hash": vault_hash,            # 既有鍵名，值改為 vault 指紋
        "vault_hash": vault_hash,
        "model": settings.EMBEDDING_MODEL,
        "embedding_model": settings.EMBEDDING_MODEL,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "chunks": chunks,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(kb, ensure_ascii=False), encoding="utf-8")

    slides_covered = sorted({s for c in chunks for s in c["slides"]})
    print(f"[DONE] notes={len(chunks)} slides_covered={len(slides_covered)} "
          f"vec_reused={reused} vec_computed={computed}")
    print(f"[DONE] kb -> {out}")
    return kb


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-enrich", action="store_true", help="skip gemini vision enrich")
    parser.add_argument("--source-pptx", default=str(PPTX_PATH), help="來源 PPTX 路徑")
    parser.add_argument("--out", default=str(KB_PATH), help="輸出 qa_kb.json 路徑")
    parser.add_argument("--cache", default=str(CACHE_PATH), help="Gemini 轉寫快取路徑")
    parser.add_argument("--force", action="store_true", help="強制重算所有向量（忽略舊 KB 向量沿用）")
    # 預設為 pptx（頁級 chunk）。階段 4 一度改成 vault 預設，但階段 5 實測
    # **vault 的拒答能力任何門檻組合都歸不了零**，KB 切換已取消（見 rerank.py）。
    # 留著 vault 預設等於「不帶參數重建一次就靜默換掉線上 KB」——那是一顆地雷。
    # vault 的價值改以 `--alias-scope` 掛回頁級 chunk。
    parser.add_argument("--source", choices=("vault", "pptx"), default="pptx",
                        help="KB 來源：pptx 頁級 chunk（線上採用）或 vault（階段 4 實驗，已不採用）")
    parser.add_argument("--vault", default=str(VAULT_DIR), help="vault 目錄")
    parser.add_argument("--alias-scope", choices=ALIAS_SCOPES, default=DEFAULT_ALIAS_SCOPE,
                        help="頁級 chunk 掛 vault 別名的程度（僅 --source pptx 有效）")
    args = parser.parse_args()

    if args.source == "vault":
        vault = Path(args.vault)
        if not vault.exists():
            print("[ERR] vault not found")
            return 1
        build_kb_from_vault(vault_dir=vault, out=Path(args.out), force=args.force)
        return 0

    source_pptx = Path(args.source_pptx)
    if not source_pptx.exists():
        print("[ERR] pptx not found")
        return 1
    build_kb(
        enrich=not args.no_enrich,
        source_pptx=source_pptx,
        out=Path(args.out),
        cache=Path(args.cache),
        force=args.force,
        vault_dir=Path(args.vault),
        alias_scope=args.alias_scope,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
