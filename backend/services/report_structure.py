"""處置報告的結構切分（章 → 節 → 欄），供逐章逐欄比對使用。

## 為什麼要獨立一層

階段 9 要回答的是「人工版與 AI 版**哪一欄**不一樣」，不是「哪一行文字不一樣」。
行層級的 diff 對這個問題沒有用：換一個換行、表格多一個空白，整段就全紅，
而真正該被看見的「這一格數字不同」淹沒在裡面。

專案裡原本沒有這一層：

- `value_provenance._chapter_of()` 只回答「第 N 行屬於哪一章」，不切段、不抽欄。
- `report-diff` 作業流程說明是給人／LLM 讀的作業流程，不是產品程式碼。
- `diff_log_builder` 比的是 `d_state_vector` 的欄位，不是報告正文。

所以這裡新增一層**純函式**的結構切分，其餘模組（目前是 `parallel_validation`）
共用它。刻意不放進 `value_provenance`——那個模組管的是「數字從哪來」，
本模組管的是「文件長什麼樣」，兩件事。

## 兩種標題格式都要吃

同一套 composer 在不同時期產出的標題不一樣：

    ## 壹、災情簡要（資料來源：災情看板）      ← 現行 report_composer
    ## 災情簡要（資料來源：災情看板）          ← 巴威事件當時（115/7）產出的保存版

比對這兩份是本階段的實際工作，所以章節辨識**必須同時接受兩種**，靠標題關鍵字
對回同一個正規章代號（`壹`…`捌`）。認不出來的章一律給 `None` 章代號並保留原標題，
**不猜**——猜錯會讓兩份報告的章節被錯配，比對結果整個失去意義。

## 欄位鍵怎麼取

- **表格**：`<章>|<節>|t<表序>|<列標籤>|<欄名>`。列標籤取該列第一欄的文字；
  第一欄為空時退回 `#<列序>`（並在鍵上看得出來是退回的）。
- **敘述**：`<章>|<節>|<標籤>`，標籤取行首到第一個全／半形冒號之前的文字；
  沒有冒號時退回 `L<行序>`。

用「標籤」而不是「行序」當鍵，是為了讓「人工版在中間多寫一段」不會把後面每一行
都判成不同。退回行序的情況仍然存在，且鍵上看得出來——這個限制寫在這裡，
不藏在結果裡。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Optional, Sequence

#: 正規章代號 → 用來認出這一章的標題關鍵字。
#:
#: 關鍵字取自 `report_composer` 實際輸出的章標題（見該檔 599/625/724/894/971/1123/
#: 1215/1301 行）。**不含「（資料來源：…）」等括號補述**——那部分歷年會變。
CANONICAL_CHAPTERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("壹", "災情簡要", ("災情簡要",)),
    ("貳", "重點處置作為", ("重點處置作為",)),
    ("參", "災害基本資料", ("災害基本資料",)),
    ("肆", "應變作為", ("應變作為",)),
    ("伍", "撤離及收容情形", ("撤離及收容情形", "撤離及收容")),
    ("陸", "災情統計", ("災情統計",)),
    ("柒", "出動救災人員及裝備情形", ("出動救災人員及裝備", "出動救災人員")),
    ("捌", "支援縣市應變處理情形", ("支援縣市應變處理", "支援縣市")),
)

CHAPTER_ORDER: tuple[str, ...] = tuple(no for no, _title, _kw in CANONICAL_CHAPTERS)

_H2_RE = re.compile(r"^##\s+(.+?)\s*$")
_H3_RE = re.compile(r"^###\s+(.+?)\s*$")
#: 章標題可能寫成「壹、災情簡要」或「壹 災情簡要」；也可能整個沒有序號。
_CHAPTER_PREFIX_RE = re.compile(r"^([壹貳參肆伍陸柒捌玖拾])\s*[、.．:：]?\s*(.*)$")
_TABLE_ROW_RE = re.compile(r"^\s*\|(.+)\|\s*$")
#: 表格分隔列：`|---|:--:|`。允許冒號對齊記號。
_TABLE_SEP_RE = re.compile(r"^\s*\|[\s:\-|]+\|\s*$")
#: 敘述行的「標籤：內容」。全形與半形冒號都算。
_LABEL_RE = re.compile(r"^\s*[　\s]*([^：:]{1,24})[：:]\s*(.*)$")

#: 值正規化時要吃掉的排版噪音：markdown 粗體／斜體記號與全形空白。
_EMPHASIS_RE = re.compile(r"[*_`]+")
_SPACE_RE = re.compile(r"[\s\u3000]+")

# ── 空值：三種語意，**不可合併** ────────────────────────────────
#
# 這裡曾經把 ""、"無"、"—" 全部收斂成同一個 sentinel。那是錯的，而且錯得跟本專案
# 一路在防的失敗模式一模一樣：**「承辦人確認為無」與「這一格根本沒填」是兩件事**。
# 合併之後，人工版寫「人員傷亡：無」而 AI 版整格空白，會被判成「相同」——
# 一個「兩份一致」的結論，實際上是 AI 漏填而沒有人發現。
# （同一個道理在階段 5 是 `no_data_placeholder`：查無資料填入的 0 不得冒充資料庫值。）
#
# 所以分三桶。同桶才可能判相同，跨桶一律是「不同」。
EMPTY_NONE = "∅none"    # 明確宣告沒有：無、尚無、none
EMPTY_BLANK = "∅blank"  # 這一格是空的：空字串、只有空白
EMPTY_NA = "∅na"        # 不適用／尚無資料的排版佔位：-、—、–、─、n/a

#: 各桶認得的寫法（已 NFKC 正規化、去空白、轉小寫後比對）。
EMPTY_NONE_TOKENS = frozenset({"無", "尚無", "none"})
EMPTY_NA_TOKENS = frozenset({"-", "—", "–", "─", "n/a", "na"})

#: 三個 sentinel 的集合，供呼叫端判斷「這一格算不算空的」。
EMPTY_SENTINELS = frozenset({EMPTY_NONE, EMPTY_BLANK, EMPTY_NA})

def is_empty_value(value: Optional[str]) -> bool:
    """正規化後的值是否屬於任一種「空」。"""
    return value in EMPTY_SENTINELS


def normalize_value(raw: Optional[str]) -> str:
    """欄位值的比對正規化：全形→半形、去排版記號、壓空白、空值**分流**。

    空值分成三桶（`EMPTY_NONE` / `EMPTY_BLANK` / `EMPTY_NA`），**不合併**——
    見上方常數區的說明：「確認為無」與「沒填」被判成相同，就是把 AI 漏填
    包裝成「兩份一致」。

    **刻意不做的事**：不動標點以外的中文、不做同義詞歸一。把「計 3 處」和「3 處」
    判成相同需要語意判斷，那是 AI 提示該做的事，不是固定規則該做的事——固定規則
    寧可多報一筆「不同」讓人看，也不要靜靜地把真差異吃掉。
    """
    if raw is None:
        return EMPTY_BLANK
    text = unicodedata.normalize("NFKC", str(raw))
    text = _EMPHASIS_RE.sub("", text)
    text = _SPACE_RE.sub(" ", text).strip()
    if not text:
        return EMPTY_BLANK
    lowered = text.lower()
    if lowered in EMPTY_NONE_TOKENS:
        return EMPTY_NONE
    if lowered in EMPTY_NA_TOKENS:
        return EMPTY_NA
    return text


def canonical_chapter(title: Optional[str]) -> tuple[Optional[str], str]:
    """章標題 → （正規章代號, 去掉序號與括號補述的標題）。

    認不出來時章代號回 `None`——**不落到最近的一章**。錯配章節會讓整份比對報告
    的每一欄都對錯對象，比「這一章認不出來」嚴重得多。
    """
    if not title:
        return None, ""
    text = unicodedata.normalize("NFKC", str(title)).strip()
    prefix = _CHAPTER_PREFIX_RE.match(text)
    numeral = None
    if prefix:
        numeral, remainder = prefix.group(1), prefix.group(2).strip()
        if remainder:
            text = remainder
    bare = re.sub(r"[（(].*?[)）]", "", text).strip()
    for chapter_no, _canonical_title, keywords in CANONICAL_CHAPTERS:
        if any(keyword in bare for keyword in keywords):
            return chapter_no, bare
    # 標題認不出來，但序號本身是合法章號時仍採用序號（保守：只在序號在名單內才認）。
    if numeral in CHAPTER_ORDER:
        return numeral, bare
    return None, bare


@dataclass
class Table:
    """一張 markdown 表格。`headers` 為表頭欄名，`rows` 為逐列儲存格。"""

    index: int
    headers: list[str]
    rows: list[list[str]] = field(default_factory=list)


def _with_occurrence(label: str, occurrence: int) -> str:
    """同名項目的第 N 個加序號。**每一層都要做。**

    只在「列標籤」那一層去重是不夠的（階段 9 外部程式審查 H-07）：兩個欄都叫
    「人數」、兩節都叫「一、撤離人數」、甚至同一章出現兩次，都會產生同一個欄位鍵，
    而 `field_map()` 的 `setdefault` 會**靜靜丟掉後面那幾格**——那幾格根本沒有被
    比對到，報表上卻一切正常。實測：第二格從 2 改成 9，結果仍然全部判「相同」。
    """
    return label if occurrence <= 1 else f"{label}#{occurrence}"


@dataclass
class Section:
    """章底下的一節（`###`）。沒有 `###` 時整章視為一個標題為空的節。

    `occurrence` 是同一章內同名節的序號（第一個為 1），用來讓 `key` 唯一。
    """

    title: str
    lines: list[str] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    occurrence: int = 1

    @property
    def key(self) -> str:
        return _with_occurrence(self.title, self.occurrence)


@dataclass
class Chapter:
    chapter_no: Optional[str]
    title: str
    raw_title: str
    sections: list[Section] = field(default_factory=list)
    occurrence: int = 1

    @property
    def key(self) -> str:
        """比對用的章鍵。認得出來用正規章代號，認不出來退回原標題並加前綴標示；
        同一份報告出現兩次同一章時加序號。"""
        base = self.chapter_no or f"?{self.raw_title}"
        return _with_occurrence(base, self.occurrence)


def _flush_table(section: Section, buffer: list[list[str]]) -> None:
    if not buffer:
        return
    headers = buffer[0]
    section.tables.append(
        Table(index=len(section.tables) + 1, headers=headers, rows=buffer[1:])
    )
    buffer.clear()


def _split_row(line: str) -> list[str]:
    inner = _TABLE_ROW_RE.match(line)
    if not inner:
        return []
    return [cell.strip() for cell in inner.group(1).split("|")]


def split_chapters(text: Optional[str]) -> list[Chapter]:
    """Markdown 處置報告 → 章／節／表格結構。

    第一個 `##` 之前的內容（標題列、統計截止時間、開頭敘述段）會被收進一個
    `chapter_no=None`、`raw_title="（前言）"` 的章。**不丟掉**——巴威保存版與重跑版
    的唯一差異就在那一段，丟掉等於看不見它。
    """
    chapters: list[Chapter] = []
    preamble = Chapter(chapter_no=None, title="（前言）", raw_title="（前言）")
    preamble.sections.append(Section(title=""))
    current = preamble
    section = preamble.sections[0]
    table_buffer: list[list[str]] = []
    # 同名章／同名節各自的出現次數。少了這兩個計數，兩節都叫「一、撤離人數」時，
    # 後一節的每一格都會與前一節撞鍵而被丟掉（階段 9 外部程式審查 H-07）。
    chapter_seen: dict[str, int] = {}
    section_seen: dict[str, int] = {"": 1}

    for line in (text or "").splitlines():
        h2 = _H2_RE.match(line)
        if h2:
            _flush_table(section, table_buffer)
            if current is preamble:
                if any(s.lines or s.tables for s in preamble.sections):
                    chapters.append(preamble)
            chapter_no, title = canonical_chapter(h2.group(1))
            raw_title = h2.group(1).strip()
            base_key = chapter_no or f"?{raw_title}"
            chapter_seen[base_key] = chapter_seen.get(base_key, 0) + 1
            current = Chapter(
                chapter_no=chapter_no, title=title, raw_title=raw_title,
                occurrence=chapter_seen[base_key],
            )
            section_seen = {"": 1}
            section = Section(title="", occurrence=1)
            current.sections.append(section)
            chapters.append(current)
            continue

        h3 = _H3_RE.match(line)
        if h3:
            _flush_table(section, table_buffer)
            title = h3.group(1).strip()
            section_seen[title] = section_seen.get(title, 0) + 1
            section = Section(title=title, occurrence=section_seen[title])
            current.sections.append(section)
            continue

        if _TABLE_SEP_RE.match(line):
            continue  # 分隔列不是資料
        if _TABLE_ROW_RE.match(line):
            table_buffer.append(_split_row(line))
            continue

        _flush_table(section, table_buffer)
        if line.strip():
            section.lines.append(line.rstrip())

    _flush_table(section, table_buffer)
    if current is preamble and any(s.lines or s.tables for s in preamble.sections):
        chapters.append(preamble)
    # 空節（只有標題、沒內容）保留：「這一節在人工版有、AI 版沒有」本身就是要報的差異。
    return chapters


@dataclass
class Field:
    """一個可比對的欄位。

    `key` 是跨兩份報告配對的依據；`locator` 是給人看的位置描述（會進報告）。
    """

    key: str
    chapter_key: str
    chapter_title: str
    section_title: str
    label: str
    value: str
    raw_value: str
    kind: str  # 'table_cell' | 'narrative' | 'section_body'
    locator: str
    positional: bool  # 鍵是否退回了序位（見模組說明的已知限制）


def _dedupe_headers(headers: Sequence[str]) -> list[str]:
    """表頭欄名去重：空欄名退回 `c<序>`，同名欄加序號。

    兩個欄都叫「人數」時，第二欄的每一格都會與第一欄撞鍵，`field_map()` 的
    `setdefault` 會保留第一格——第二格從 2 改成 9，結果仍然全部判「相同」
    （階段 9 外部程式審查 H-07 以唯讀探針重現）。
    """
    out: list[str] = []
    seen: dict[str, int] = {}
    for index, raw in enumerate(headers, start=1):
        name = (raw or "").strip() or f"c{index}"
        seen[name] = seen.get(name, 0) + 1
        out.append(_with_occurrence(name, seen[name]))
    return out


def _table_fields(chapter: Chapter, section: Section) -> list[Field]:
    fields: list[Field] = []
    for table in section.tables:
        headers = _dedupe_headers(table.headers or [])
        seen_rows: dict[str, int] = {}
        for row_index, row in enumerate(table.rows, start=1):
            row_label = normalize_value(row[0]) if row else EMPTY_BLANK
            positional = is_empty_value(row_label)
            if positional:
                row_label = f"#{row_index}"
            # 同一張表出現同名列（實測：陸章交通災情有三列都叫「道路」）時加序號。
            # 少了這一步，後兩列會被 `field_map` 的 setdefault 丟掉——那幾格
            # **根本沒被比對到**，而報告上看起來一切正常。
            occurrence = seen_rows.get(row_label, 0) + 1
            seen_rows[row_label] = occurrence
            if occurrence > 1:
                row_label = f"{row_label}#{occurrence}"
            for col_index, cell in enumerate(row):
                header = (
                    headers[col_index]
                    if col_index < len(headers)
                    else f"c{col_index + 1}"
                )
                key = (
                    f"{chapter.key}|{section.key}|t{table.index}"
                    f"|{row_label}|{header}"
                )
                fields.append(
                    Field(
                        key=key,
                        chapter_key=chapter.key,
                        chapter_title=chapter.title or chapter.raw_title,
                        section_title=section.key,
                        label=f"{row_label} / {header}",
                        value=normalize_value(cell),
                        raw_value=cell,
                        kind="table_cell",
                        locator=(
                            f"{chapter.key}章 {section.key} 第{table.index}表 "
                            f"{row_label} 欄「{header}」"
                        ),
                        positional=positional,
                    )
                )
    return fields


def _narrative_fields(chapter: Chapter, section: Section) -> list[Field]:
    fields: list[Field] = []
    seen: dict[str, int] = {}
    for line_index, line in enumerate(section.lines, start=1):
        match = _LABEL_RE.match(line)
        if match and match.group(2).strip():
            label = normalize_value(match.group(1))
            value = match.group(2)
            positional = False
        else:
            label = f"L{line_index}"
            value = line
            positional = True
        # 同一節出現同名標籤（例如兩行都以「道路：」開頭）時加序號，避免互相覆蓋。
        count = seen.get(label, 0) + 1
        seen[label] = count
        unique_label = label if count == 1 else f"{label}#{count}"
        fields.append(
            Field(
                key=f"{chapter.key}|{section.key}|{unique_label}",
                chapter_key=chapter.key,
                chapter_title=chapter.title or chapter.raw_title,
                section_title=section.key,
                label=unique_label,
                value=normalize_value(value),
                raw_value=line,
                kind="narrative",
                locator=f"{chapter.key}章 {section.key}「{unique_label}」",
                positional=positional,
            )
        )
    return fields


def extract_fields(text: Optional[str]) -> list[Field]:
    """整份報告 → 可比對欄位清單（表格格 + 敘述行）。

    空節（有標題、沒內容）會產生一個 `kind='section_body'`、值為空 sentinel 的欄位，
    讓「這一節存在但是空的」與「這一節不存在」在比對結果上分得開。
    """
    fields: list[Field] = []
    for chapter in split_chapters(text):
        for section in chapter.sections:
            section_fields = _table_fields(chapter, section) + _narrative_fields(
                chapter, section
            )
            if not section_fields and section.title:
                section_fields = [
                    Field(
                        key=f"{chapter.key}|{section.key}|（本節無內容）",
                        chapter_key=chapter.key,
                        chapter_title=chapter.title or chapter.raw_title,
                        section_title=section.key,
                        label="（本節無內容）",
                        value=EMPTY_BLANK,
                        raw_value="",
                        kind="section_body",
                        locator=f"{chapter.key}章 {section.key}（本節無內容）",
                        positional=False,
                    )
                ]
            fields.extend(section_fields)
    return fields


def field_map(text: Optional[str]) -> dict[str, Field]:
    """欄位鍵 → 欄位。同鍵重複時保留第一個。

    ⚠ **單用這個函式會靜靜丟掉重複鍵的後幾格**。要比對就用
    `field_map_with_duplicates()`，它會把重複鍵一起交出來，讓呼叫端把那幾格標成
    不可比而不是假裝比過了（階段 9 外部程式審查 H-07）。
    """
    return field_map_with_duplicates(text)[0]


def field_map_with_duplicates(
    text: Optional[str],
) -> tuple[dict[str, Field], dict[str, int]]:
    """（欄位鍵 → 欄位, 重複鍵 → 次數）。

    章／節／欄名／列標籤在切分時都已加序號，正常情況下 `duplicates` 是空的。
    這一層是**最後一道防線**：真的還是撞了鍵，要讓呼叫端知道那幾格沒有被完整比對，
    而不是回一個看起來很正常的 map。
    """
    mapping: dict[str, Field] = {}
    duplicates: dict[str, int] = {}
    for item in extract_fields(text):
        if item.key in mapping:
            duplicates[item.key] = duplicates.get(item.key, 1) + 1
            continue
        mapping[item.key] = item
    return mapping, duplicates


def duplicate_field_keys(text: Optional[str]) -> dict[str, int]:
    """重複的欄位鍵與次數。空 dict = 這份報告的欄位鍵是唯一的。

    比對結果會引用它：有重複鍵時，被丟掉的那幾格**沒有被比對到**，
    這件事必須出現在報告上，不能安靜地少比幾格。
    """
    counts: dict[str, int] = {}
    for item in extract_fields(text):
        counts[item.key] = counts.get(item.key, 0) + 1
    return {key: count for key, count in counts.items() if count > 1}


def chapter_keys(text: Optional[str]) -> list[str]:
    """依出現順序的章鍵清單（含重複，供「章節順序是否一致」判斷）。"""
    return [chapter.key for chapter in split_chapters(text)]


def summarize_structure(text: Optional[str]) -> dict:
    """一份報告的結構摘要：章數、節數、表格數、欄位數、認不出來的章。

    **所有數字都由文字現場算出來**，沒有任何預期值寫死在程式裡。
    """
    chapters = split_chapters(text)
    fields = extract_fields(text)
    return {
        "chapter_count": len(chapters),
        "chapters": [
            {
                "key": chapter.key,
                "chapter_no": chapter.chapter_no,
                "title": chapter.title or chapter.raw_title,
                "raw_title": chapter.raw_title,
                "section_count": len(chapter.sections),
                "table_count": sum(len(s.tables) for s in chapter.sections),
            }
            for chapter in chapters
        ],
        "section_count": sum(len(c.sections) for c in chapters),
        "table_count": sum(len(s.tables) for c in chapters for s in c.sections),
        "field_count": len(fields),
        "positional_field_count": sum(1 for f in fields if f.positional),
        "unrecognized_chapters": [
            chapter.raw_title for chapter in chapters if chapter.chapter_no is None
        ],
        "duplicate_field_keys": duplicate_field_keys(text),
    }


def missing_canonical_chapters(text: Optional[str]) -> list[str]:
    """正規八章裡，這份報告沒有出現的那幾章。"""
    present = {chapter.chapter_no for chapter in split_chapters(text)}
    return [no for no in CHAPTER_ORDER if no not in present]


def field_signature(fields: Sequence[Field]) -> str:
    """欄位集合的穩定指紋（供 manifest 交叉驗證，不含內容原文）。"""
    import hashlib

    digest = hashlib.sha256()
    for item in sorted(fields, key=lambda f: f.key):
        digest.update(item.key.encode("utf-8"))
        digest.update(b"\x1f")
        digest.update(item.value.encode("utf-8"))
        digest.update(b"\x1e")
    return digest.hexdigest()
