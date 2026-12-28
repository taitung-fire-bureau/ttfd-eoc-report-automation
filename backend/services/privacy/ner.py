"""
中文姓名 NER — jieba + 百家姓 fallback（audit §3.7 / TODO-B5.1）。

A.4 強化（2026-05-22，保守原則）：
  1. 複姓支援（歐陽 / 司馬 / 諸葛 …）— jieba 路徑 + masked fallback
  2. 職稱錨定（姓 + 職稱，如「陳里長」）— 抓 jieba 漏掉的、只遮姓氏字（職稱保留）
  3. 台東鄉鎮市 blocklist 擴充 + jieba 路徑補上 blocklist 過濾（原本只有 fallback 有）
設計原則「寧可少遮也不過度遮」：所有新路徑都要求姓氏字命中 + blocklist 過濾。
（「職稱 + 姓名」如「里長王大明」之姓名段交給 jieba 抓；不另寫貪婪 regex 以免過度抓取。）
"""
from __future__ import annotations

import re

from backend.services.privacy.types import PIIKind, PIISpan, PrivacyLevel

# 百家姓常見前 120 個（涵蓋台灣人口 ~99%）
COMMON_SURNAMES: frozenset[str] = frozenset(
    "趙錢孫李周吳鄭王馮陳褚衛蔣沈韓楊朱秦尤許何呂施張孔曹嚴華金魏陶姜"
    "戚謝鄒喻柏水竇章雲蘇潘葛奚范彭郎魯韋昌馬苗鳳花方俞任袁柳酆鮑史"
    "唐費廉岑薛雷賀倪湯滕殷羅畢郝鄔安常樂于時傅皮卞齊康伍余元卜顧孟"
    "平黃和穆蕭尹姚邵湛汪祁毛禹狄米貝明臧計伏成戴談宋茅龐熊紀舒屈項"
    "祝董梁杜阮藍閔席季麻強賈路婁危江童顏郭"
)

# 常見複姓（A.4）— 兩字一組
COMPOUND_SURNAMES: frozenset[str] = frozenset({
    "歐陽", "司馬", "諸葛", "上官", "夏侯", "東方", "皇甫", "尉遲",
    "公孫", "慕容", "司徒", "司空", "令狐", "宇文", "長孫", "鍾離",
})

# 職稱 / 稱謂（A.4）— EOC 報告常見；建 regex 時依長度由長到短排序避免部分匹配
TITLES: tuple[str, ...] = (
    "副指揮官", "副大隊長", "副分隊長", "副局長",
    "指揮官", "分隊長", "小隊長", "中隊長", "大隊長",
    "里長", "村長", "鄰長", "鄉長", "鎮長", "市長", "縣長", "局長",
    "隊長", "組長", "課長", "科長", "股長", "處長", "所長", "站長",
    "主任", "秘書", "議員", "代表", "主委", "委員",
    "技正", "技士", "巡佐", "警員", "消防員", "醫師", "護理師", "經理",
)

# 已知會被誤抓但非人名的詞（A.4 擴充：台東 16 鄉鎮市 + 易與姓字混淆的地名）
NAME_BLOCKLIST: frozenset[str] = frozenset({
    "金侖", "金峰", "卑南",          # 常見鄉鎮名以姓字開頭
    "魏徵",                          # 歷史人物
    # 台東縣鄉鎮市（避免「成功鎮」「池上鄉」等被當人名）
    "臺東", "台東", "成功", "關山", "池上", "東河", "鹿野", "延平",
    "海端", "達仁", "大武", "太麻", "太麻里", "綠島", "蘭嶼", "長濱",
})


def _surname_prefix_len(word: str) -> int:
    """回傳 word 開頭的姓氏長度：複姓 2、單姓 1、皆非 0。"""
    if len(word) >= 2 and word[:2] in COMPOUND_SURNAMES:
        return 2
    if word[:1] in COMMON_SURNAMES:
        return 1
    return 0


def try_jieba_posseg(text: str) -> list[tuple[str, str, int, int]]:
    """jieba.posseg 切詞 + POS；不可用時回空 list。

    Returns: list of (word, pos_tag, start, end)
    """
    try:
        import jieba.posseg as pseg
    except ImportError:
        return []
    out: list[tuple[str, str, int, int]] = []
    cursor = 0
    for word, tag in pseg.cut(text):
        s = text.find(word, cursor)
        if s < 0:
            cursor += len(word)
            continue
        e = s + len(word)
        out.append((word, tag, s, e))
        cursor = e
    return out


# 複姓 alternation（長到短不重要，皆 2 字）+ 單姓 char class
_COMPOUND_ALT = "|".join(re.escape(s) for s in COMPOUND_SURNAMES)
_SINGLE_CLASS = "".join(COMMON_SURNAMES)
_SURNAME_GROUP = r"(?:(?:" + _COMPOUND_ALT + r")|[" + _SINGLE_CLASS + r"])"

# 職稱 alternation（長到短，避免「副局長」被「局長」先吃掉）
_TITLE_ALT = "|".join(re.escape(t) for t in sorted(TITLES, key=len, reverse=True))

# masked fallback：姓氏 + 1~2 個漢字/○（名通常 1-2 字），且必含 ○
# {1,2} 而非 {1,3}：(a) 複姓 2 字 + 名 ≤ 2 = 總長 ≤ 4 不超限；
# (b) 順帶修正單姓貪婪吃進後字（如「李○華已」原誤抓 4 字含「已」）
_MASKED_PATTERN = re.compile(_SURNAME_GROUP + r"((?:[一-鿿]|○){1,2})")

# 職稱錨定：姓氏 + 職稱（如「陳里長」「歐陽組長」）→ 只遮姓氏字（職稱保留）
_TITLE_AFTER_SURNAME = re.compile(r"(" + _SURNAME_GROUP + r")(?:" + _TITLE_ALT + r")")


def _overlaps(s: int, e: int, seen: set[tuple[int, int]]) -> bool:
    return any(s < re_ and e > rs for rs, re_ in seen)


def detect_chinese_names(text: str) -> list[PIISpan]:
    """偵測中文姓名 — 3 階段：

    1. jieba.posseg `nr` POS tag（主要；含複姓 + blocklist 過濾）
    2. 百家姓 + ○ 遮罩 regex fallback（jieba 漏掉的 masked 格式）
    3. 職稱錨定：姓 + 職稱（陳里長）→ 只遮姓氏字（職稱保留）

    過濾：長度 2-4 字 + 開頭屬（單姓/複姓）+ 不在 blocklist。
    """
    spans: list[PIISpan] = []
    seen_ranges: set[tuple[int, int]] = set()

    # 1. jieba nr
    for word, tag, s, e in try_jieba_posseg(text):
        if tag != "nr":
            continue
        if not (2 <= len(word) <= 4):
            continue
        if _surname_prefix_len(word) == 0:
            continue
        if word in NAME_BLOCKLIST:
            continue
        if (s, e) in seen_ranges:
            continue
        seen_ranges.add((s, e))
        spans.append(PIISpan(s, e, word, PIIKind.NAME_FULL, PrivacyLevel.L3_SENSITIVE, "○○○"))

    # 2. masked regex fallback（必含 ○）
    for m in _MASKED_PATTERN.finditer(text):
        s, e = m.span()
        word = m.group()
        if "○" not in word:
            continue
        if _overlaps(s, e, seen_ranges):
            continue
        if not (2 <= e - s <= 4):
            continue
        if word in NAME_BLOCKLIST:
            continue
        spans.append(PIISpan(s, e, word, PIIKind.NAME_FULL, PrivacyLevel.L3_SENSITIVE, "○○○"))
        seen_ranges.add((s, e))

    # 3. 職稱錨定：姓 + 職稱 → 只遮姓氏字（職稱保留）
    for m in _TITLE_AFTER_SURNAME.finditer(text):
        s, e = m.span(1)  # 只取姓氏部分
        surname = m.group(1)
        if _overlaps(s, e, seen_ranges):
            continue
        spans.append(PIISpan(s, e, surname, PIIKind.NAME_FULL,
                             PrivacyLevel.L3_SENSITIVE, "○" * len(surname)))
        seen_ranges.add((s, e))

    return spans
