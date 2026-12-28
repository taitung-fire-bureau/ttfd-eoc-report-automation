"""人工×AI 平行驗證（階段 9）。

## 這一層要回答什麼

前八個階段回答的是「系統自己做得對不對」。本階段回答的是另一個問題：
**同一份輸入、同一個資料截止時間，人工做出來的那份與 AI 做出來的那份差在哪。**

這個問題有一個很容易被繞過的答案——「跑一次 diff、貼上去」。那樣答不了三件事：

1. **比的是不是同一份輸入**。人工報與 AI 報如果吃到不同時刻的看板資料，
   差異裡混著「資料變了」與「做法不同」，結論就沒有意義。所以資料截止時間
   必須先鎖定、留下快照指紋，之後任何一邊都不能再換輸入。
2. **人工那一份到底有沒有**。本專案的實際情況是：巴威事件期間**沒有保存人工版
   的作業紀錄**。這種時候
   誠實的答案是「不可比」，不是「零差異」。所以 `presence='absent'` 是一等公民，
   而且 `absent` 的那一邊會讓比對結果整個標成 `not_comparable`。
3. **這是哪一種驗證**。歷史回溯、模擬演練、真實事件平行驗證是三種強度完全不同的
   證據。把回溯講成平行驗證就是對外造假，所以模式是 schema 上的必填欄位，
   而且 `live_parallel` 有程式強制的成立條件（見 `assert_mode_claim`）——
   條件不成立時**根本寫不進去**，不是靠寫報告的人自律。

## 與既有模組的分工

- 結構切分與欄位鍵：`report_structure`（純函式，無 I/O）。
- 逐欄判定：本模組的 `compare_fields`，同樣是純函式，可直接被測試打。
- 落地：本模組的 `create_run` / `register_version` / `run_comparison` 等，寫 sqlite。
- 稽核：人工介入與最終核可**同時**寫進 `validation_*` 表與既有的稽核帳本
  （`audit_events`），不另建第二條稽核鏈。

## 四種判定的定義（以「受測方 candidate」相對於「基準方 baseline」）

| 判定 | 意義 |
|---|---|
| `same` | 兩邊都有這一欄，正規化後的值相同 |
| `different` | 兩邊都有這一欄，值不同 |
| `missing` | 基準方有、受測方沒有——**缺漏** |
| `extra` | 受測方有、基準方沒有——**額外生成** |
| `not_comparable` | 有一邊根本不存在（版本缺席），整組判定不成立 |

`not_comparable` **不會**與其他三類混在同一個分母裡；報告不提供「相同率」這種
把不可比稀釋掉的合併數字。
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from backend.utils.public_errors import public_error, public_reason
from backend.services import db, report_structure
from backend.services.runtime_persistence import iso_now

logger = logging.getLogger(__name__)

# ── 驗證模式：三種證據強度，刻意不可互換 ────────────────────────
MODE_HISTORICAL_REPLAY = "historical_replay"
MODE_DRILL = "drill"
MODE_LIVE_PARALLEL = "live_parallel"
MODES = (MODE_HISTORICAL_REPLAY, MODE_DRILL, MODE_LIVE_PARALLEL)

#: 對外文字。**只能從這裡取**——手寫標籤正是本階段要防的那件事。
MODE_LABELS = {
    MODE_HISTORICAL_REPLAY: "歷史回溯驗證",
    MODE_DRILL: "模擬演練",
    MODE_LIVE_PARALLEL: "真實事件平行驗證",
}

#: 每種模式**不得**被說成什麼。寫進產物，讓下游引用的人看得到邊界。
MODE_DISCLAIMERS = {
    MODE_HISTORICAL_REPLAY: (
        "本次為以既有保存資料重跑的歷史回溯驗證。"
        "**不得**標示為「真實事件人工×AI 同步平行測試」——"
        "同步平行測試需要人工那一份在事件當下的作業紀錄與計時。"
    ),
    MODE_DRILL: (
        "本次為模擬演練：**作業情境是演練**——沒有正在發生的災害、沒有實戰時間壓力，"
        "輸入可能是既有的歷史看板資料。**不得**與真實事件的統計合併呈現："
        "差別不在資料真不真，在人是不是在實戰狀況下作業。"
    ),
    MODE_LIVE_PARALLEL: (
        "本次為真實事件期間的人工×AI 平行驗證。"
        "引用時須一併說明兩邊各自的起訖時間與資料截止時間。"
    ),
}

#: 「宣稱有人工那一邊」的兩種模式。它們共用同一組成立條件（見 `assert_mode_claim`）。
#:
#: `drill` 原本完全沒有守門——可以登錄一份根本沒有人工版的「模擬演練」，
#: 而對外標籤照樣寫「模擬演練」。本專案的 `drill` 定義就是**人工×AI 平行演練**
#: （階段 10），所以它與 `live_parallel` 的差別只在「輸入是演練資料還是真實事件」，
#: 不在「人工那一邊要不要真的存在」。缺人工版的重跑請用 `historical_replay`。
PARALLEL_MODES = (MODE_DRILL, MODE_LIVE_PARALLEL)

SIDE_MANUAL = "manual"
SIDE_AI = "ai"
SIDES = (SIDE_MANUAL, SIDE_AI)

AUTHOR_HUMAN = "human"
AUTHOR_SYSTEM = "system"

PRESENCE_PRESENT = "present"
PRESENCE_ABSENT = "absent"

#: 版本是從哪一條路登錄進來的（階段 10 外部程式審查 H-01）。
#:
#: `assert_mode_claim` 原本只看資料列上的 `author_kind` 字串長不長得像 `human`、
#: 起訖時間欄位是不是非空。那兩件事**通用的 `register` 指令自己就能填**，
#: 於是「不可代填」只對 `drill-manual` 這道正門成立，側門大開：實測可以完全不碰
#: 人工紀錄表，登錄一份系統自己產的 Markdown 當人工版，最後產物照樣寫著
#: 「模擬演練／人工耗時 60 秒」。
#:
#: 現在平行模式（`drill`／`live_parallel`）的人工版**只接受**
#: `REGISTRATION_DRILL_MANUAL`——那條路一定經過 `parse_manual_record()` 的檢查，
#: 而且會把紀錄表原文的雜湊一起存下來，讓「這個時間是從哪張表來的」查得回去。
REGISTRATION_DIRECT = "direct"
REGISTRATION_DRILL_MANUAL = "drill_manual_record"
REGISTRATION_KINDS = (REGISTRATION_DIRECT, REGISTRATION_DRILL_MANUAL)

STATUS_OPEN = "open"
STATUS_COMPARED = "compared"
STATUS_CLOSED = "closed"

VERDICT_SAME = "same"
VERDICT_DIFFERENT = "different"
VERDICT_MISSING = "missing"
VERDICT_EXTRA = "extra"
VERDICT_NOT_COMPARABLE = "not_comparable"
#: 可比對時的四類；`not_comparable` 自成一類，**不併入分母**。
COMPARABLE_VERDICTS = (VERDICT_SAME, VERDICT_DIFFERENT, VERDICT_MISSING, VERDICT_EXTRA)
VERDICTS = (*COMPARABLE_VERDICTS, VERDICT_NOT_COMPARABLE)

VERDICT_LABELS = {
    VERDICT_SAME: "相同",
    VERDICT_DIFFERENT: "不同",
    VERDICT_MISSING: "缺漏",
    VERDICT_EXTRA: "額外生成",
    VERDICT_NOT_COMPARABLE: "不可比",
}

#: 人工介入類型。`reason` 一律必填——「改了什麼」沒有「為什麼改」就不是稽核紀錄。
INTERVENTION_TYPES = (
    "correction",     # 直接修正報告內容
    "source_fix",     # 回源頭訂正後重產
    "override",       # 人工推翻系統判定
    "annotation",     # 只加註記、不改內容
    "rerun",          # 重跑
)


class ValidationError(ValueError):
    """驗證資料本身不合法（模式、版本、必填欄位）。呼叫端應該當場失敗，不要吞。"""


# ── 純函式：模式與宣稱的守門 ────────────────────────────────────


def mode_label(mode: str) -> str:
    """模式 → 對外文字。未知模式一律拋錯，**不回傳猜測值**。"""
    if mode not in MODE_LABELS:
        raise ValidationError(
            f"未知的驗證模式 {mode!r}；合法值：{'、'.join(MODES)}"
        )
    return MODE_LABELS[mode]


def assert_mode_claim(
    mode: str,
    versions: Sequence[dict],
    comparisons: Optional[Sequence[dict]] = None,
) -> None:
    """檢查這批版本是否撐得起所宣稱的模式。撐不起就 raise。

    `live_parallel`（真實事件平行驗證）與 `drill`（模擬演練）**共用同一組條件**
    （`PARALLEL_MODES`），逐條都是實質的：

    - 人工版與 AI 版**都存在**（`presence='present'`）；
    - 人工版是**人**做的（`author_kind='human'`）——把系統再跑一次叫成人工版，
      是最容易發生也最沒有價值的自欺；
    - 人工版有**開始與完成時間**——沒有計時就答不出「人工要多久」，
      而那正是宣稱平行測試時大家想看的數字；
    - AI 版是**系統**做的（`author_kind='system'`）且**同樣有起訖時間**
      （階段 9 外部程式審查 H-02）。原本只檢查 AI 版存在，於是可以把第二份人工稿
      登錄成 AI 版，或登錄一份沒有耗時的 AI 版，然後宣稱「AI 比人快」——
      那個數字根本不存在；
    - 若呼叫端給了 `comparisons`，必須真的存在**至少一組可比的人工↔AI 比對**
      （`pair_kind='manual_vs_ai'` 且 `comparable=1`）。兩邊版本都在、卻沒有任何
      一組比得出來（例如兩份都比成 `not_comparable`），這時說「做過平行驗證」
      是把「有資料」講成「有結論」。

    條件不成立時寫不進去，不是靠報告作者自律。這條規則存在的直接原因是：
    巴威事件的資料撐不起「平行測試」的宣稱，而簡報上一度是那樣寫的。
    """
    if mode not in MODES:
        raise ValidationError(
            f"未知的驗證模式 {mode!r}；合法值：{'、'.join(MODES)}"
        )
    if mode not in PARALLEL_MODES:
        return

    by_side = {
        version.get("side"): version
        for version in versions
        if version.get("presence") == PRESENCE_PRESENT
    }
    problems: list[str] = []
    manual = by_side.get(SIDE_MANUAL)
    if manual is None:
        problems.append("缺少人工版（presence=present 的 manual 版本）")
    else:
        if manual.get("author_kind") != AUTHOR_HUMAN:
            problems.append(
                f"人工版的 author_kind 是 {manual.get('author_kind')!r}，不是 'human'"
            )
        if not manual.get("started_at") or not manual.get("completed_at"):
            problems.append("人工版缺少開始或完成時間（平行驗證必須有人工端計時）")
        if manual.get("registration_kind") != REGISTRATION_DRILL_MANUAL:
            problems.append(
                "人工版不是由人工紀錄表登錄的（registration_kind="
                f"{manual.get('registration_kind')!r}）——作者與時間可能是呼叫端代填的"
            )
    ai = by_side.get(SIDE_AI)
    if ai is None:
        problems.append("缺少 AI 版（presence=present 的 ai 版本）")
    else:
        if ai.get("author_kind") != AUTHOR_SYSTEM:
            problems.append(
                f"AI 版的 author_kind 是 {ai.get('author_kind')!r}，不是 'system'"
            )
        if not ai.get("started_at") or not ai.get("completed_at"):
            problems.append("AI 版缺少開始或完成時間（沒有系統端計時就答不出兩邊耗時差）")

    if comparisons is not None:
        usable = [
            comparison
            for comparison in comparisons
            if comparison.get("pair_kind") == "manual_vs_ai"
            and comparison.get("comparable")
        ]
        if not usable:
            problems.append(
                "沒有任何一組可比的人工↔AI 比對（pair_kind='manual_vs_ai' 且 comparable=1）"
            )

    if problems:
        raise ValidationError(
            "不符合『"
            + MODE_LABELS[mode]
            + "』的成立條件，因此不得以此模式登錄："
            + "；".join(problems)
        )


# ── 純函式：逐章逐欄比對 ────────────────────────────────────────


def compare_fields(
    baseline_text: Optional[str], candidate_text: Optional[str]
) -> list[dict]:
    """兩份報告 → 逐欄判定清單。**純函式，無 I/O。**

    以 `report_structure` 的欄位鍵配對；鍵只在一邊出現時，判定是「缺漏」還是
    「額外生成」由方向決定（基準方有＝缺漏、受測方有＝額外生成）。
    """
    baseline, baseline_dupes = report_structure.field_map_with_duplicates(baseline_text)
    candidate, candidate_dupes = report_structure.field_map_with_duplicates(
        candidate_text
    )
    # 撞鍵的那幾格**沒有被完整比對到**（只留下第一格）。判成「相同」是說謊，
    # 判成「不同」是猜測——唯一誠實的答案是「這一格比不了」（外部程式審查 H-07）。
    ambiguous = set(baseline_dupes) | set(candidate_dupes)
    findings: list[dict] = []
    for key in sorted(set(baseline) | set(candidate)):
        left = baseline.get(key)
        right = candidate.get(key)
        if key in ambiguous:
            verdict = VERDICT_NOT_COMPARABLE
        elif left is not None and right is not None:
            verdict = VERDICT_SAME if left.value == right.value else VERDICT_DIFFERENT
        elif left is not None:
            verdict = VERDICT_MISSING
        else:
            verdict = VERDICT_EXTRA
        anchor = left or right
        findings.append(
            {
                "field_key": key,
                "chapter_key": anchor.chapter_key,
                "chapter_title": anchor.chapter_title,
                "section_title": anchor.section_title,
                "label": anchor.label,
                "locator": anchor.locator,
                "kind": anchor.kind,
                "verdict": verdict,
                "baseline_value": left.value if left else None,
                "candidate_value": right.value if right else None,
                "positional": bool(anchor.positional),
            }
        )
    return findings


def summarize_findings(findings: Sequence[dict]) -> dict:
    """判定清單 → 計數與逐章彙總。

    **不提供「相同率」。** 分母該放什麼取決於怎麼看待缺漏與額外生成，
    不同的選擇會得到差很多的百分比；把那個選擇藏在一個數字裡就是誤導。
    需要比率的人請自己從四個計數算，並說明分母。
    """
    counts = {verdict: 0 for verdict in VERDICTS}
    chapters: dict[str, dict] = {}
    for finding in findings:
        verdict = finding.get("verdict")
        if verdict in counts:
            counts[verdict] += 1
        chapter_key = finding.get("chapter_key") or "?"
        bucket = chapters.setdefault(
            chapter_key,
            {
                "chapter_key": chapter_key,
                "chapter_title": finding.get("chapter_title"),
                **{verdict: 0 for verdict in VERDICTS},
                "total": 0,
            },
        )
        if verdict in bucket:
            bucket[verdict] += 1
        bucket["total"] += 1
    return {
        "counts": counts,
        "total": sum(counts.values()),
        "chapters": [chapters[key] for key in sorted(chapters)],
    }


def compare_structures(
    baseline_text: Optional[str], candidate_text: Optional[str]
) -> dict:
    """章節層級的比較：兩邊各有哪些章、順序是否一致、哪幾章只有一邊有。"""
    baseline_chapters = report_structure.chapter_keys(baseline_text)
    candidate_chapters = report_structure.chapter_keys(candidate_text)
    return {
        "baseline": report_structure.summarize_structure(baseline_text),
        "candidate": report_structure.summarize_structure(candidate_text),
        "baseline_chapter_order": baseline_chapters,
        "candidate_chapter_order": candidate_chapters,
        "chapter_order_identical": baseline_chapters == candidate_chapters,
        "chapters_only_in_baseline": sorted(
            set(baseline_chapters) - set(candidate_chapters)
        ),
        "chapters_only_in_candidate": sorted(
            set(candidate_chapters) - set(baseline_chapters)
        ),
    }


# ── 持久層 ──────────────────────────────────────────────────────


def _connect(db_path: str | Path | None):
    return db.connect(Path(db_path) if db_path is not None else db.get_db_path())


def _ensure_schema(conn) -> None:
    db.init_parallel_validation_schema(conn)


def _dumps(value: Any) -> Optional[str]:
    return None if value is None else json.dumps(value, ensure_ascii=False, default=str)


def _loads(value: Any, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


def sha256_text(text: Optional[str]) -> Optional[str]:
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def digest_files(paths: Iterable[str | Path]) -> dict:
    """輸入快照的指紋。**逐檔 SHA-256 ＋ 合併雜湊**，用來證明「鎖定的是這一份」。

    檔案讀不到時記 `error` 並讓合併雜湊納入這個事實——安靜略過會讓兩次不同的
    輸入算出同一個指紋。
    """
    entries: list[dict] = []
    combined = hashlib.sha256()
    for raw in paths:
        path = Path(raw)
        try:
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            entries.append(
                {"path": path.as_posix(), "bytes": len(data), "sha256": digest}
            )
        except OSError as exc:
            digest = public_reason(exc)
            entries.append(
                {"path": path.as_posix(), "bytes": None, "sha256": None,
                 **public_error(exc)}
            )
        combined.update(path.name.encode("utf-8"))
        combined.update(b"\x1f")
        combined.update(digest.encode("utf-8"))
        combined.update(b"\x1e")
    return {"files": entries, "digest": combined.hexdigest(), "file_count": len(entries)}


def new_validation_run_id(prefix: str = "VAL") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12].upper()}"


def create_run(
    validation_run_id: Optional[str] = None,
    *,
    mode: str,
    event_key: Optional[str] = None,
    report_seq: Optional[int] = None,
    data_cutoff: Optional[str] = None,
    cutoff_source: Optional[str] = None,
    snapshot_digest: Optional[str] = None,
    snapshot_ref: Optional[str] = None,
    notes: Optional[str] = None,
    db_path: str | Path | None = None,
) -> str:
    """建立一次驗證，並**當場鎖定資料截止時間**（要求 1、2）。

    `data_cutoff` 是必填：沒有鎖定截止時間的比對，差異裡會混進「資料變了」，
    結論不成立。`cutoff_source` 記下這個時間是從哪個欄位／檔案取的，
    讓複驗的人查得到，而不是相信一個手打的字串。
    """
    if mode not in MODES:
        raise ValidationError(
            f"未知的驗證模式 {mode!r}；合法值：{'、'.join(MODES)}"
        )
    if not data_cutoff:
        raise ValidationError(
            "data_cutoff 為必填：未鎖定資料截止時間的比對無法區分"
            "「兩邊做法不同」與「兩邊看到的資料不同」。"
        )
    run_id = validation_run_id or new_validation_run_id()
    now = iso_now()
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            existing = conn.execute(
                "SELECT data_cutoff, snapshot_digest FROM validation_runs "
                "WHERE validation_run_id = ?",
                (run_id,),
            ).fetchone()
            if existing is not None:
                # 已存在就不能換截止時間——那等於偷偷換掉比對前提。
                if existing["data_cutoff"] != data_cutoff:
                    raise ValidationError(
                        f"{run_id} 已鎖定 data_cutoff={existing['data_cutoff']!r}，"
                        f"不得改成 {data_cutoff!r}；請另開一次驗證。"
                    )
                # `snapshot_digest` 是鎖定的前提，不能動；`snapshot_ref` 只是那批輸入
                # 的清單，指紋相同就代表是同一批東西，允許補充描述（例如階段 10 之後
                # 多記了人工端題目本那一份）。指紋不同一律拒絕——那是換了輸入。
                if snapshot_ref and existing["snapshot_digest"] in (
                    None, "", snapshot_digest,
                ):
                    conn.execute(
                        "UPDATE validation_runs SET snapshot_ref = ?, updated_at = ? "
                        "WHERE validation_run_id = ?",
                        (snapshot_ref, now, run_id),
                    )
                elif snapshot_digest and existing["snapshot_digest"] != snapshot_digest:
                    raise ValidationError(
                        f"{run_id} 已鎖定 snapshot_digest="
                        f"{existing['snapshot_digest']!r}，不得改成 {snapshot_digest!r}；"
                        "請另開一次驗證。"
                    )
                return run_id
            conn.execute(
                """
                INSERT INTO validation_runs (
                    validation_run_id, mode, event_key, report_seq,
                    data_cutoff, cutoff_locked_at, cutoff_source,
                    snapshot_digest, snapshot_ref, status, notes,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id, mode, event_key, report_seq,
                    data_cutoff, now, cutoff_source,
                    snapshot_digest, snapshot_ref, STATUS_OPEN, notes,
                    now, now,
                ),
            )
    return run_id


def _assert_belongs_to_run(run: dict, declared: dict) -> None:
    """版本宣告的事件／報次／截止時間／快照指紋，必須與這次驗證鎖定的一致。

    ## 為什麼要有這一段

    「鎖定資料截止時間」原本只鎖在 `validation_runs` 那一列上，**沒有延伸到版本
    登錄**：`register_version()` 只確認 run 存在。於是可以對「事件 A／第一報／
    12:00」建 run，再把「事件 B／第二報／18:00」的正式產報掛進同一個 run，
    而報告照樣宣稱兩端使用同一份鎖定資料（階段 9 外部程式審查 H-03）。
    鎖了門卻沒鎖窗，等於沒鎖。

    ## 規則分兩級（刻意不同，理由在下面）

    - **必須宣告**：`event_key` / `report_seq`。run 有鎖就一定要跟著宣告且相同，
      不宣告即拒絕——沉默不能算作相符。這兩個值**產報流程自己就知道**
      （它正在為哪個事件的第幾報產草稿），所以要求它宣告是實質檢查。
    - **宣告了才驗**：`data_cutoff` / `snapshot_digest`。這兩個是「輸入是哪一份」
      的宣告，只有回溯 CLI 這種**真的握有輸入檔**的呼叫端答得出來；
      強迫產報流程回填一個它是從 run 本身讀來的值，只會得到一個必然相符的
      假檢查。所以這一級是「有宣告就必須對」，沒宣告則不強制。

      ⚠ **已知邊界**：因此「AI 版真的是用鎖定截止時間的資料產的」目前只有回溯路徑
      能被程式驗到；正式產報路徑只驗到事件與報次。要補起來，產報流程必須把它實際
      使用的統計截止時間帶出來（見 `docs/technical/20260901_parallel_validation.md`
      的「尚未完成」）。

    `data_cutoff` 比對前先做寬鬆正規化（去空白），但**不做時區換算**：
    兩個寫法不同的同一時刻應該在建立 run 時就統一，不該在這裡猜。
    """
    problems: list[str] = []
    for field_name, label, required in (
        ("event_key", "事件", True),
        ("report_seq", "報次", True),
        ("data_cutoff", "資料截止時間", False),
        ("snapshot_digest", "輸入快照指紋", False),
    ):
        expected = run.get(field_name)
        if expected in (None, ""):
            continue
        actual = declared.get(field_name)
        if actual in (None, ""):
            if required:
                problems.append(f"{label}未宣告（本次驗證鎖定的是 {expected!r}）")
            continue
        if str(actual).strip() != str(expected).strip():
            problems.append(f"{label}不符：宣告 {actual!r}，本次驗證鎖定 {expected!r}")
    if problems:
        raise ValidationError(
            "版本與本次驗證鎖定的資料前提不符，拒絕登錄："
            + "；".join(problems)
            + "。要比不同事件／報次／截止時間，請另開一次驗證。"
        )


def register_version(
    validation_run_id: str,
    *,
    side: str,
    variant: str,
    content: Optional[str] = None,
    presence: str = PRESENCE_PRESENT,
    absent_reason: Optional[str] = None,
    label: Optional[str] = None,
    author_kind: Optional[str] = None,
    author: Optional[str] = None,
    started_at: Optional[str] = None,
    completed_at: Optional[str] = None,
    run_id: Optional[str] = None,
    source_ref: Optional[str] = None,
    event_key: Optional[str] = None,
    report_seq: Optional[int] = None,
    data_cutoff: Optional[str] = None,
    snapshot_digest: Optional[str] = None,
    registration_kind: str = REGISTRATION_DIRECT,
    record_sha256: Optional[str] = None,
    db_path: str | Path | None = None,
) -> str:
    """登錄一份版本（要求 3、4）。**append-only**：同 (run, side, variant) 只能寫一次。

    `event_key` / `report_seq` / `data_cutoff` / `snapshot_digest` 是**呼叫端對
    「這份內容屬於哪一報」的宣告**，會與這次驗證鎖定的值逐一核對（見
    `_assert_belongs_to_run`）。run 有鎖的欄位就必須宣告，不宣告即拒絕。

    `presence=absent` 時 `absent_reason` 必填——「人工版沒有保存」是要被寫下來的
    事實，寫不出理由的缺席與「忘了登錄」在報表上長得一模一樣。

    `presence=present` 時 `content` 必填且不得為空白：用空字串登錄一份「有」的版本，
    會讓比對結果變成「全部缺漏」，那是一個看起來很嚴重、實際上不成立的結論。
    """
    if side not in SIDES:
        raise ValidationError(f"side 只能是 {SIDES}，收到 {side!r}")
    if presence not in (PRESENCE_PRESENT, PRESENCE_ABSENT):
        raise ValidationError(f"presence 只能是 present/absent，收到 {presence!r}")
    if presence == PRESENCE_ABSENT and not (absent_reason or "").strip():
        raise ValidationError("presence=absent 時必須說明 absent_reason（為什麼沒有）")
    if presence == PRESENCE_PRESENT and not (content or "").strip():
        raise ValidationError(
            "presence=present 時 content 不得為空——空內容會被比成「全部缺漏」，"
            "那不是事實。真的沒有內容請用 presence=absent 並寫明理由。"
        )
    if registration_kind not in REGISTRATION_KINDS:
        raise ValidationError(
            f"registration_kind 只能是 {REGISTRATION_KINDS}，收到 {registration_kind!r}"
        )

    from backend.services.run_metrics import duration_ms

    version_id = f"{validation_run_id}::{side}::{variant}"
    now = iso_now()
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            row = conn.execute(
                "SELECT * FROM validation_runs WHERE validation_run_id = ?",
                (validation_run_id,),
            ).fetchone()
            if row is None:
                raise ValidationError(f"驗證不存在：{validation_run_id}")
            # 平行模式的人工版只能從人工紀錄表那條路進來（階段 10 H-01）。
            # 擋在服務層而不是 CLI：CLI 有好幾個入口，服務層只有這一個。
            if (
                presence == PRESENCE_PRESENT
                and side == SIDE_MANUAL
                and row["mode"] in PARALLEL_MODES
                and registration_kind != REGISTRATION_DRILL_MANUAL
            ):
                raise ValidationError(
                    f"{MODE_LABELS[row['mode']]}的人工版只能由 `drill-manual` 依人工"
                    "紀錄表登錄（registration_kind="
                    f"{REGISTRATION_DRILL_MANUAL!r}）。用通用的 register 直接指定"
                    "作者與起訖時間，等於由呼叫端代填人工端的操作與時間。"
                )
            _assert_belongs_to_run(
                dict(row),
                {
                    "event_key": event_key,
                    "report_seq": report_seq,
                    "data_cutoff": data_cutoff,
                    "snapshot_digest": snapshot_digest,
                },
            )
            existing = conn.execute(
                "SELECT content_sha256 FROM validation_versions WHERE version_id = ?",
                (version_id,),
            ).fetchone()
            digest = sha256_text(content)
            if existing is not None:
                # 同內容重登錄視為冪等（重跑腳本不該炸）；不同內容則是想改證據，擋下。
                if existing["content_sha256"] == digest:
                    return version_id
                raise ValidationError(
                    f"版本 {version_id} 已存在且內容不同（append-only）。"
                    "請用不同的 variant 登錄新版本，不要覆蓋既有證據。"
                )
            conn.execute(
                """
                INSERT INTO validation_versions (
                    version_id, validation_run_id, side, variant, label,
                    author_kind, author, presence, absent_reason,
                    content, content_sha256, byte_size,
                    started_at, completed_at, duration_ms,
                    run_id, source_ref, recorded_at,
                    registration_kind, record_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    version_id, validation_run_id, side, variant, label,
                    author_kind, author, presence, absent_reason,
                    content, digest,
                    len(content.encode("utf-8")) if content is not None else None,
                    started_at, completed_at, duration_ms(started_at, completed_at),
                    run_id, source_ref, now,
                    registration_kind, record_sha256,
                ),
            )
            conn.execute(
                "UPDATE validation_runs SET updated_at = ? WHERE validation_run_id = ?",
                (now, validation_run_id),
            )
    return version_id


def get_run(
    validation_run_id: str, *, db_path: str | Path | None = None
) -> Optional[dict]:
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        row = conn.execute(
            "SELECT * FROM validation_runs WHERE validation_run_id = ?",
            (validation_run_id,),
        ).fetchone()
    return dict(row) if row else None


def list_versions(
    validation_run_id: str, *, db_path: str | Path | None = None
) -> list[dict]:
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT * FROM validation_versions WHERE validation_run_id = ? "
            "ORDER BY side, variant",
            (validation_run_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def _pair_kind(baseline: dict, candidate: dict) -> str:
    sides = (baseline.get("side"), candidate.get("side"))
    if set(sides) == {SIDE_MANUAL, SIDE_AI}:
        return "manual_vs_ai"
    if sides == (SIDE_AI, SIDE_AI):
        return "ai_vs_ai"
    if sides == (SIDE_MANUAL, SIDE_MANUAL):
        return "manual_vs_manual"
    return "unknown"


def run_comparison(
    validation_run_id: str,
    *,
    baseline_version_id: str,
    candidate_version_id: str,
    db_path: str | Path | None = None,
) -> dict:
    """比對兩份版本並落地（要求 5）。

    任一邊 `presence='absent'` 時**不做逐欄比對**，整組落成一筆
    `comparable=0` 的紀錄並寫下理由。這是刻意的：拿一份不存在的版本去比，
    只會產生一整片「缺漏」，看起來像 AI 漏了幾百欄，實際上是根本沒有基準。

    **同一份版本不得自己跟自己比**（階段 9 外部程式審查 H-02）：那必然得到
    「全部相同、零差異」，而那筆結果會被 `assert_mode_claim` 當成「有一組可比的
    比對」而讓模式宣稱成立。零差異在這裡不是好消息，是沒有比。
    """
    if baseline_version_id == candidate_version_id:
        raise ValidationError(
            f"基準與受測是同一份版本（{baseline_version_id}），不得自比："
            "自比必然全部相同，那不是比對結果。"
        )
    versions = {
        version["version_id"]: version
        for version in list_versions(validation_run_id, db_path=db_path)
    }
    baseline = versions.get(baseline_version_id)
    candidate = versions.get(candidate_version_id)
    if baseline is None or candidate is None:
        missing = [
            vid
            for vid, obj in (
                (baseline_version_id, baseline),
                (candidate_version_id, candidate),
            )
            if obj is None
        ]
        raise ValidationError(f"找不到版本：{'、'.join(missing)}")

    # **comparison_id 是決定性的，不是隨機的。**
    #
    # 原本每次比對都給一個新的 uuid 並無條件 append，於是同一個 `historical-replay`
    # 指令重跑一次，比對筆數與所有 findings 就再加一份，證據摘要的欄位數直接翻倍
    # （階段 9 外部程式審查 H-06）。而「可重現」的測試只比了版本雜湊，沒有數比對筆數。
    #
    # 兩份版本是 append-only 的不可變內容，所以「這兩份的比對」本來就只有一個答案；
    # 重跑要嘛得到相同結果，要嘛是比對引擎改了——兩種情況都該**取代**舊結果，
    # 而不是並排放兩份讓下游自己猜要用哪一份。
    comparison_id = "{}::cmp::{}".format(
        validation_run_id,
        hashlib.sha256(
            f"{baseline_version_id}\x1f{candidate_version_id}".encode("utf-8")
        ).hexdigest()[:12],
    )
    now = iso_now()
    absent_sides = [
        version["side"]
        for version in (baseline, candidate)
        if version["presence"] != PRESENCE_PRESENT
    ]
    if absent_sides:
        reasons = "；".join(
            f"{version['side']}={version.get('absent_reason') or '未說明'}"
            for version in (baseline, candidate)
            if version["presence"] != PRESENCE_PRESENT
        )
        record = {
            "comparison_id": comparison_id,
            "validation_run_id": validation_run_id,
            "baseline_version_id": baseline_version_id,
            "candidate_version_id": candidate_version_id,
            "pair_kind": _pair_kind(baseline, candidate),
            "comparable": 0,
            "not_comparable_reason": (
                f"缺少版本（{'、'.join(absent_sides)}）：{reasons}"
            ),
            "same_count": 0,
            "different_count": 0,
            "missing_count": 0,
            "extra_count": 0,
            "not_comparable_count": 1,
            "baseline_field_count": None,
            "candidate_field_count": None,
            "chapter_summary": None,
            "structure_summary": None,
            "created_at": now,
        }
        findings: list[dict] = []
    else:
        findings = compare_fields(baseline["content"], candidate["content"])
        summary = summarize_findings(findings)
        structure = compare_structures(baseline["content"], candidate["content"])
        record = {
            "comparison_id": comparison_id,
            "validation_run_id": validation_run_id,
            "baseline_version_id": baseline_version_id,
            "candidate_version_id": candidate_version_id,
            "pair_kind": _pair_kind(baseline, candidate),
            "comparable": 1,
            "not_comparable_reason": None,
            "same_count": summary["counts"][VERDICT_SAME],
            "different_count": summary["counts"][VERDICT_DIFFERENT],
            "missing_count": summary["counts"][VERDICT_MISSING],
            "extra_count": summary["counts"][VERDICT_EXTRA],
            "not_comparable_count": summary["counts"][VERDICT_NOT_COMPARABLE],
            "baseline_field_count": structure["baseline"]["field_count"],
            "candidate_field_count": structure["candidate"]["field_count"],
            "chapter_summary": _dumps(summary["chapters"]),
            "structure_summary": _dumps(structure),
            "created_at": now,
        }

    with _connect(db_path) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            # 重跑同一組版本＝取代舊結果（見 comparison_id 的說明）。先清舊 findings，
            # 否則新舊兩份會疊在同一個 comparison_id 底下，筆數與計數立刻對不上。
            conn.execute(
                "DELETE FROM validation_findings WHERE comparison_id = ?",
                (comparison_id,),
            )
            conn.execute(
                "DELETE FROM validation_comparisons WHERE comparison_id = ?",
                (comparison_id,),
            )
            conn.execute(
                """
                INSERT INTO validation_comparisons (
                    comparison_id, validation_run_id, baseline_version_id,
                    candidate_version_id, pair_kind, comparable,
                    not_comparable_reason, same_count, different_count,
                    missing_count, extra_count, not_comparable_count,
                    baseline_field_count, candidate_field_count,
                    chapter_summary, structure_summary, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                tuple(record[key] for key in (
                    "comparison_id", "validation_run_id", "baseline_version_id",
                    "candidate_version_id", "pair_kind", "comparable",
                    "not_comparable_reason", "same_count", "different_count",
                    "missing_count", "extra_count", "not_comparable_count",
                    "baseline_field_count", "candidate_field_count",
                    "chapter_summary", "structure_summary", "created_at",
                )),
            )
            conn.executemany(
                """
                INSERT INTO validation_findings (
                    comparison_id, validation_run_id, chapter_key, chapter_title,
                    section_title, field_key, label, locator, kind, verdict,
                    baseline_value, candidate_value, positional, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        comparison_id, validation_run_id,
                        finding["chapter_key"], finding["chapter_title"],
                        finding["section_title"], finding["field_key"],
                        finding["label"], finding["locator"], finding["kind"],
                        finding["verdict"], finding["baseline_value"],
                        finding["candidate_value"], int(finding["positional"]), now,
                    )
                    for finding in findings
                ],
            )
            conn.execute(
                "UPDATE validation_runs SET status = ?, updated_at = ? "
                "WHERE validation_run_id = ?",
                (STATUS_COMPARED, now, validation_run_id),
            )
    record["findings"] = findings
    return record


def list_comparisons(
    validation_run_id: str, *, db_path: str | Path | None = None
) -> list[dict]:
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT * FROM validation_comparisons WHERE validation_run_id = ? "
            "ORDER BY created_at, comparison_id",
            (validation_run_id,),
        ).fetchall()
    out = []
    for row in rows:
        record = dict(row)
        record["chapter_summary"] = _loads(record.get("chapter_summary"), [])
        record["structure_summary"] = _loads(record.get("structure_summary"), {})
        out.append(record)
    return out


def list_findings(
    comparison_id: str,
    *,
    verdicts: Optional[Sequence[str]] = None,
    db_path: str | Path | None = None,
) -> list[dict]:
    sql = "SELECT * FROM validation_findings WHERE comparison_id = ?"
    params: list = [comparison_id]
    if verdicts:
        sql += f" AND verdict IN ({','.join('?' for _ in verdicts)})"
        params.extend(verdicts)
    sql += " ORDER BY chapter_key, section_title, field_key"
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def record_intervention(
    validation_run_id: str,
    *,
    intervention_type: str,
    reason: str,
    actor: Optional[str] = None,
    target: Optional[str] = None,
    detail: Optional[str] = None,
    occurred_at: Optional[str] = None,
    db_path: str | Path | None = None,
) -> int:
    """人工介入與修正原因（要求 6）。`reason` 必填。

    同時寫進既有稽核帳本的 `human_modification` 事件——不另建第二條稽核鏈。
    帳本寫入失敗只記 error 不擋（觀測性事件），但**本表寫入失敗會 raise**：
    這張表就是要求 6 的交付物本身。
    """
    if intervention_type not in INTERVENTION_TYPES:
        raise ValidationError(
            f"intervention_type 只能是 {INTERVENTION_TYPES}，收到 {intervention_type!r}"
        )
    if not (reason or "").strip():
        raise ValidationError("reason 必填：沒有原因的修改紀錄不構成稽核紀錄")

    now = iso_now()
    stamp = occurred_at or now
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            row = conn.execute(
                "SELECT validation_run_id FROM validation_runs WHERE validation_run_id = ?",
                (validation_run_id,),
            ).fetchone()
            if row is None:
                raise ValidationError(f"驗證不存在：{validation_run_id}")
            cursor = conn.execute(
                """
                INSERT INTO validation_interventions (
                    validation_run_id, occurred_at, actor, intervention_type,
                    target, reason, detail, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    validation_run_id, stamp, actor, intervention_type,
                    target, reason, detail, now,
                ),
            )
            conn.execute(
                "UPDATE validation_runs SET updated_at = ? WHERE validation_run_id = ?",
                (now, validation_run_id),
            )
            intervention_id = int(cursor.lastrowid)

    try:
        from backend.services import audit_events

        audit_events.record_human_modification(
            validation_run_id,
            actor=actor,
            actor_role="validation_operator",
            reason=f"[{intervention_type}] {target or '整份'}：{reason}",
        )
    except Exception as exc:  # noqa: BLE001 — 帳本是第二份紀錄，主紀錄已寫成功
        logger.error(
            "[ParallelValidation] 人工介入已入 validation_interventions，"
            "但寫稽核帳本失敗：%s", exc,
        )
    return intervention_id


def list_interventions(
    validation_run_id: str, *, db_path: str | Path | None = None
) -> list[dict]:
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT * FROM validation_interventions WHERE validation_run_id = ? "
            "ORDER BY occurred_at, id",
            (validation_run_id,),
        ).fetchall()
    return [dict(row) for row in rows]


#: 最終核可的合法結果。與 A6 的四個動作同名，讓兩邊語彙一致
#: （見 `docs/technical/20260830_human_approval_and_audit_chain.md`）。
DECISIONS = ("approved", "rejected", "changes_requested", "not_submitted")


def record_decision(
    validation_run_id: str,
    *,
    decision: str,
    decided_by: Optional[str] = None,
    reason: Optional[str] = None,
    decided_at: Optional[str] = None,
    db_path: str | Path | None = None,
) -> dict:
    """最終核可結果（要求 7）。

    `not_submitted`（尚未送簽）是**合法值而且是預設情境**：本專案的正式簽核流程
    尚未上線，硬要在這裡填 `approved` 才是造假。`rejected` 與 `changes_requested`
    的 `reason` 必填。
    """
    if decision not in DECISIONS:
        raise ValidationError(
            f"decision 只能是 {DECISIONS}，收到 {decision!r}"
        )
    if decision in ("rejected", "changes_requested") and not (reason or "").strip():
        raise ValidationError(f"decision={decision} 時必須填寫理由")

    now = iso_now()
    stamp = decided_at or now
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            row = conn.execute(
                "SELECT status, final_decision FROM validation_runs "
                "WHERE validation_run_id = ?",
                (validation_run_id,),
            ).fetchone()
            if row is None:
                raise ValidationError(f"驗證不存在：{validation_run_id}")
            before_status = row["status"]
            if decision == "approved":
                # 「核可」是對**比對結果**的核可。沒有比過就核可，等於蓋章在一份
                # 還沒有內容的結論上（階段 9 外部程式審查 H-11）。
                comparable = conn.execute(
                    "SELECT COUNT(*) FROM validation_comparisons "
                    "WHERE validation_run_id = ? AND comparable = 1",
                    (validation_run_id,),
                ).fetchone()[0]
                missing: list[str] = []
                if before_status != STATUS_COMPARED:
                    missing.append(f"本次驗證尚未進入 compared 狀態（目前 {before_status}）")
                if not comparable:
                    missing.append("沒有任何一組可比的比對結果")
                if not (decided_by or "").strip():
                    missing.append("未指定決定者")
                if not (reason or "").strip():
                    missing.append("未填寫核可理由")
                if missing:
                    raise ValidationError(
                        "不得記錄為『核可』：" + "；".join(missing)
                    )
            conn.execute(
                """
                UPDATE validation_runs SET
                    final_decision = ?, decided_by = ?, decided_at = ?,
                    decision_reason = ?, status = ?, updated_at = ?
                WHERE validation_run_id = ?
                """,
                (decision, decided_by, stamp, reason, STATUS_CLOSED, now,
                 validation_run_id),
            )

    try:
        from backend.services import audit_events

        audit_events.record_final_approval(
            validation_run_id,
            actor=decided_by,
            actor_role="validation_operator",
            decision=decision,
            reason=reason,
            # **實際的前態，不是寫死的 compared。** 寫死等於往 append-only 的
            # 稽核帳本裡塞一個假事實（階段 9 外部程式審查 H-11）。
            before_status=before_status,
            after_status=STATUS_CLOSED,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "[ParallelValidation] 核可結果已入 validation_runs，"
            "但寫稽核帳本失敗：%s", exc,
        )
    return {
        "validation_run_id": validation_run_id,
        "decision": decision,
        "decided_by": decided_by,
        "decided_at": stamp,
        "reason": reason,
    }


def list_runs(
    *, mode: Optional[str] = None, db_path: str | Path | None = None
) -> list[dict]:
    sql = "SELECT * FROM validation_runs"
    params: list = []
    if mode:
        sql += " WHERE mode = ?"
        params.append(mode)
    sql += " ORDER BY created_at, validation_run_id"
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


#: 這些產報路徑**結構性**不含 A3／Format Gate／A5／Agent B／階段 5 數值檢核，
#: 所以「固定規則攔截 0 筆」「AI 品質提示 0 筆」在它們身上不是「跑了但沒攔到」，
#: 而是「這一關根本不在這條路上」。兩者在報表上長得一樣，意思差很多，必須分開。
#: 判斷鍵取 `run_metrics.trigger_type`（由產報程式自己寫入，不是事後猜的）。
PATHS_WITHOUT_AI_CHECKS = {"board_replay"}

#: 證據三態。沿用階段 8 的慣例：查無資料就說查無，**不以 0 充數**。
EVIDENCE_PRESENT = "present"
EVIDENCE_ABSENT = "absent"
EVIDENCE_NOT_APPLICABLE = "not_applicable"


def collect_pipeline_evidence(
    versions: Sequence[dict], *, db_path: str | Path | None = None
) -> list[dict]:
    """把每一份 AI 版對應的正式產報證據撈出來（階段 10 要求 5）。

    要求 5 指名要保存「固定規則攔截結果」「fallback 紀錄」「最終核可紀錄」。
    這三件事**本來就已經被記在階段 8 的 `run_metrics` 與階段 6 的稽核帳本裡**，
    缺的只是「從驗證這一側查得到」。所以這裡是 join，不是第二套量測。

    三態分開（`present` / `absent` / `not_applicable`），任何一種都不以 0 呈現：

    - `absent`：查不到這次產報的量測列（旗標關掉、或那次產報早於量測上線）。
    - `not_applicable`：這條產報路徑結構性不跑那一關（見 `PATHS_WITHOUT_AI_CHECKS`）。

    只處理 `side='ai'` 且帶得出 `run_id` 的版本——人工版沒有產報量測，
    硬給它一列空的只會讓報表看起來「兩邊都有量測」。
    """
    from backend.services import run_metrics

    evidence: list[dict] = []
    for version in versions:
        if version.get("side") != SIDE_AI:
            continue
        pipeline_run_id = version.get("run_id")
        if not pipeline_run_id:
            continue
        entry: dict[str, Any] = {
            "version_id": version.get("version_id"),
            "pipeline_run_id": pipeline_run_id,
        }
        try:
            metric = run_metrics.get_run_metric(pipeline_run_id, db_path=db_path)
        except Exception as exc:  # noqa: BLE001 — 讀量測失敗不得讓卷宗產不出來
            metric = None
            entry["metrics_error"] = public_reason(exc)
        if metric is None:
            reason = entry.get("metrics_error") or (
                f"帳本查無產報 {pipeline_run_id} 的量測列"
                "（EOC_RUN_METRICS 關閉，或該次產報早於成效量測上線）"
            )
            entry.update(
                {
                    "status": EVIDENCE_ABSENT,
                    "reason": reason,
                    "rule_blocks": {"status": EVIDENCE_ABSENT, "reason": reason},
                    "fallback": {"status": EVIDENCE_ABSENT, "reason": reason},
                    "ai_hints": {"status": EVIDENCE_ABSENT, "reason": reason},
                    "final_approval": {"status": EVIDENCE_ABSENT, "reason": reason},
                }
            )
            evidence.append(entry)
            continue

        trigger = metric.get("trigger_type")
        skip_reason = (
            f"產報路徑 {trigger!r} 不含 A3／Format Gate／A5／Agent B／階段 5 數值檢核，"
            "這一關不在這條路上（不是「跑了但沒攔到」）"
        )
        no_ai_checks = trigger in PATHS_WITHOUT_AI_CHECKS
        entry.update(
            {
                "status": EVIDENCE_PRESENT,
                "run_kind": metric.get("run_kind"),
                "trigger_type": trigger,
                "attempt_no": metric.get("attempt_no"),
                "attempt_status": metric.get("attempt_status"),
                "collection_started_at": metric.get("collection_started_at"),
                "draft_completed_at": metric.get("draft_completed_at"),
                "draft_duration_ms": metric.get("draft_duration_ms"),
                "rule_blocks": (
                    {"status": EVIDENCE_NOT_APPLICABLE, "reason": skip_reason}
                    if no_ai_checks
                    else {
                        "status": EVIDENCE_PRESENT,
                        "count": metric.get("rule_block_count"),
                        "items": metric.get("rule_blocks") or [],
                    }
                ),
                "ai_hints": (
                    {"status": EVIDENCE_NOT_APPLICABLE, "reason": skip_reason}
                    if no_ai_checks
                    else {
                        "status": EVIDENCE_PRESENT,
                        "count": metric.get("ai_hint_count"),
                        "items": metric.get("ai_hints") or [],
                    }
                ),
                # fallback 三桶**刻意不合併**，與階段 8 `evidence_stats` 的分界一致：
                # 用了備援、備援過期、根本沒有備援可用，是三件不同的事。
                "fallback": {
                    "status": EVIDENCE_PRESENT,
                    "fallback_used": metric.get("fallback_triggered"),
                    "fallback_stale": metric.get("fallback_stale"),
                    "no_source_available": metric.get("fallback_unavailable"),
                    "sources": metric.get("fallback_sources") or [],
                },
                "final_approval": {
                    "status": EVIDENCE_PRESENT,
                    "final_decision": metric.get("final_decision"),
                    "review_started_at": metric.get("review_started_at"),
                    "review_ended_at": metric.get("review_ended_at"),
                    "review_duration_ms": metric.get("review_duration_ms"),
                    "human_rejection_count": metric.get("human_rejection_count"),
                    "modified_field_count": metric.get("modified_field_count"),
                    "modified_field_method": metric.get("modified_field_method"),
                },
            }
        )
        # 稽核帳本涵蓋度：**規則跑了但沒攔到也要記**，否則分不出「通過」與「沒跑」
        # （階段 6 的原則）。讀不到帳本時說讀不到，不要靜靜給一組空計數。
        try:
            from backend.services import audit_events, audit_ledger

            entry["audit_coverage"] = audit_events.summarize_coverage(
                audit_ledger.read_ledger(), pipeline_run_id
            )
        except Exception as exc:  # noqa: BLE001
            entry["audit_coverage"] = {
                "status": EVIDENCE_ABSENT,
                "reason": public_reason(exc),
            }
        evidence.append(entry)
    return evidence


def build_run_dossier(
    validation_run_id: str, *, db_path: str | Path | None = None
) -> dict:
    """一次驗證的完整卷宗：run ＋ 版本 ＋ 比對 ＋ 介入。

    **不含版本原文**（原文可能有真實災情內容，卷宗會進版控），只帶雜湊與長度。
    要看原文的人請直接查 DB，那份不進版控。
    """
    run = get_run(validation_run_id, db_path=db_path)
    if run is None:
        raise ValidationError(f"驗證不存在：{validation_run_id}")
    versions = [
        {key: value for key, value in version.items() if key != "content"}
        for version in list_versions(validation_run_id, db_path=db_path)
    ]
    comparisons = list_comparisons(validation_run_id, db_path=db_path)
    # **在產出的必經之路上驗宣稱**。放在這裡而不是 `create_run`：建立當下還沒有任何
    # 版本，那時候檢查一定通過，等於沒檢查。所有對外產物（manifest、比較報告、
    # evidence 摘要）都走 `build_run_dossier`，所以撐不起 `live_parallel`／`drill`
    # 的資料在這裡就寫不出報告，而不是寫出一份標錯的報告。
    assert_mode_claim(run["mode"], versions, comparisons)
    return {
        "run": run,
        "mode_label": mode_label(run["mode"]),
        "mode_disclaimer": MODE_DISCLAIMERS[run["mode"]],
        "versions": versions,
        "comparisons": comparisons,
        "interventions": list_interventions(validation_run_id, db_path=db_path),
        "pipeline_evidence": collect_pipeline_evidence(versions, db_path=db_path),
    }


def summarize_runs(runs: Sequence[dict], comparisons: Sequence[dict]) -> dict:
    """跨驗證的統計。**依模式分組，刻意不提供合計**（比照階段 8 的 run_kind 慣例）。"""
    by_mode: dict[str, dict] = {
        mode: {
            "mode": mode,
            "label": MODE_LABELS[mode],
            "run_count": 0,
            "comparison_count": 0,
            "comparable_count": 0,
            "not_comparable_count": 0,
            **{f"{verdict}_fields": 0 for verdict in COMPARABLE_VERDICTS},
        }
        for mode in MODES
    }
    run_modes = {
        run.get("validation_run_id"): run.get("mode")
        for run in runs
        if run.get("mode") in by_mode
    }
    for run in runs:
        mode = run.get("mode")
        if mode in by_mode:
            by_mode[mode]["run_count"] += 1
    for comparison in comparisons:
        mode = run_modes.get(comparison.get("validation_run_id"))
        if mode is None:
            continue
        bucket = by_mode[mode]
        bucket["comparison_count"] += 1
        if comparison.get("comparable"):
            bucket["comparable_count"] += 1
            bucket["same_fields"] += int(comparison.get("same_count") or 0)
            bucket["different_fields"] += int(comparison.get("different_count") or 0)
            bucket["missing_fields"] += int(comparison.get("missing_count") or 0)
            bucket["extra_fields"] += int(comparison.get("extra_count") or 0)
        else:
            bucket["not_comparable_count"] += 1
    return {
        "by_mode": [by_mode[mode] for mode in MODES],
        "note": (
            "三種模式的證據強度不同，刻意不提供合計。"
            "不可比的比對不計入任何欄位計數，也不得當成「零差異」。"
        ),
    }
