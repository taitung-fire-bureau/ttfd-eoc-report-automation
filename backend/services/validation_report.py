"""平行驗證的比較報告與 evidence manifest 產出（階段 9 要求 8）。

## 為什麼與 `parallel_validation` 分開

`parallel_validation` 管的是「資料怎麼存、怎麼判」，本模組管的是「怎麼寫出去」。
分開的實際理由是**去識別化的邊界在這裡**：DB 那份留原文（`data/` 不進版控），
寫出去那份一律降到 L1 並截斷。把兩件事寫在一起，遲早會有人在 DB 那條路上
順手也套了遮蔽，然後複驗時發現原文已經救不回來。

## 產出

    docs/evidence/parallel_validation/<validation_run_id>/
        validation_manifest.json   ← 單一事實來源（卷宗 + 統計 + 免責聲明）
        comparison.md              ← 人可讀的比較報告（逐章 + 差異樣本）
        findings.csv               ← 逐欄判定（值已去識別化並截斷）
        checksums.txt              ← 以上三檔的 SHA-256

## 三條不得違反的規則

1. **數量一律由資料算**。本模組沒有任何預期筆數／報數／表數的常數。
2. **模式標籤只能從 `MODE_LABELS` 取**，並且一定連同 `MODE_DISCLAIMERS` 一起寫出去。
3. **不可比就寫不可比**。缺席的版本不會產生「零差異」的假結論。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from pathlib import Path
from typing import Optional, Sequence

from backend.utils.public_errors import public_reason
from backend.services import parallel_validation as pv
from backend.services.privacy import PrivacyLevel, redact_text

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT_ROOT = ROOT / "docs" / "evidence" / "parallel_validation"

MANIFEST_NAME = "validation_manifest.json"
COMPARISON_NAME = "comparison.md"
FINDINGS_NAME = "findings.csv"
CHECKSUMS_NAME = "checksums.txt"
CHECKSUMMED = (MANIFEST_NAME, COMPARISON_NAME, FINDINGS_NAME)

#: 寫進版控的欄位值最多留幾個字。差異報告要看得出「哪一欄不同」，
#: 不需要（也不該）把整段災情敘述搬進 git。
VALUE_EXCERPT_LIMIT = 60

#: 比較報告裡每一類差異最多列幾筆樣本。全部逐筆在 `findings.csv`。
SAMPLE_LIMIT = 20

MANIFEST_SCHEMA_VERSION = 1


def public_excerpt(value: Optional[str], limit: int = VALUE_EXCERPT_LIMIT) -> str:
    """欄位值 → 可進版控的節錄：先去識別化到 L1，再截斷。

    順序不能反。先截斷再遮蔽會把被切成兩半的身分證號漏出去半截，而半截身分證號
    仍然是個資（可與其他來源拼回）。
    """
    if value is None:
        return ""
    redacted = redact_text(str(value), PrivacyLevel.L1_PUBLIC)
    if len(redacted) <= limit:
        return redacted
    return redacted[:limit] + "…"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 16), b""):
            digest.update(block)
    return digest.hexdigest()


def _rel(path: Path) -> str:
    """repo 內 → 相對路徑；repo 外 → **只給雜湊**（階段 9 外部程式審查 H-09）。

    原本 repo 外直接回 `path.as_posix()`，於是已提交的產物裡有
    `<內部路徑，未隨附>` 這種絕對本機路徑：它同時洩漏了
    開發機的目錄結構，以及一個刻意 gitignore 的敏感資料夾的存在與命名。
    """
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        digest = hashlib.sha256(path.as_posix().encode("utf-8")).hexdigest()[:16]
        return f"outside-repo:sha256:{digest}"


# ── 進版控產物的公開欄位（H-09 allowlist）─────────────────────────
#
# 原本 manifest 直接把 `run`／`versions`／`interventions` 的 DB 列原樣 dump 出去，
# 於是 `author`（承辦人姓名）、`actor`、`source_ref`（絕對本機路徑）、`notes`、
# `decision_reason` 全部進了版控。去識別化只套在欄位值上，等於鎖了大門開著側門。
#
# 改成 allowlist：**沒有列在這裡的欄位不會被輸出**。新增欄位時要主動決定它屬於
# 哪一類，而不是預設外流。

#: 身分欄位 → 化名。**這是化名不是匿名**：人名空間小，理論上可被暴力還原；
#: 它的作用是讓「不小心看到」與「刻意還原」變成兩件事，並讓同一個人在不同 run
#: 之間仍可比對。原文與對應關係只在未進版控的 sqlite 內。
_IDENTITY_FIELDS = frozenset({"author", "actor", "decided_by"})

#: 自由文字 → 先 `redact_text(L1_PUBLIC)` 再截斷。承辦人打字的地方一律當成
#: 可能含個資（電話、地址、姓名都曾經出現在備註欄）。
_FREE_TEXT_FIELDS = frozenset(
    {
        "notes", "decision_reason", "absent_reason", "reason", "detail",
        "label", "target", "cutoff_source", "not_comparable_reason",
    }
)

#: 路徑欄位 → repo 相對值或雜湊。
_PATH_FIELDS = frozenset({"source_ref"})

_RUN_PUBLIC_FIELDS = (
    "validation_run_id", "mode", "event_key", "report_seq",
    "data_cutoff", "cutoff_locked_at", "cutoff_source",
    "snapshot_digest", "snapshot_ref", "status", "notes",
    "final_decision", "decided_by", "decided_at", "decision_reason",
    "created_at", "updated_at",
)

_VERSION_PUBLIC_FIELDS = (
    "version_id", "validation_run_id", "side", "variant", "label",
    "author_kind", "author", "presence", "absent_reason",
    "content_sha256", "byte_size",
    "started_at", "completed_at", "duration_ms",
    "run_id", "source_ref", "recorded_at",
)

_INTERVENTION_PUBLIC_FIELDS = (
    "id", "validation_run_id", "occurred_at", "actor",
    "intervention_type", "target", "reason", "detail", "recorded_at",
)

#: 自由文字在產物裡的長度上限。比欄位值寬鬆（理由需要看得懂），但仍要有上限。
FREE_TEXT_LIMIT = 300


def identity_token(value: Optional[str]) -> Optional[str]:
    """姓名／帳號 → 穩定化名 `#xxxxxxxx`。空值維持空值（不要憑空生出一個人）。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return text
    return "#" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def _public_snapshot_ref(value: Optional[str]) -> Optional[str]:
    """`snapshot_ref` 是 `digest_files()` 產的 JSON 陣列，裡面每一筆都帶絕對路徑。"""
    if not value:
        return value
    try:
        entries = json.loads(value)
    except (TypeError, ValueError):
        return public_excerpt(value, FREE_TEXT_LIMIT)
    if not isinstance(entries, list):
        return public_excerpt(str(value), FREE_TEXT_LIMIT)
    cleaned = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        item = dict(entry)
        if "path" in item:
            item["path"] = _rel(Path(str(item["path"])))
        cleaned.append(item)
    return json.dumps(cleaned, ensure_ascii=False)


def collect_identities(rows: Sequence[dict]) -> dict[str, str]:
    """把這份卷宗裡出現過的身分值收集成「原文 → 化名」對照表。

    只把 `author` 欄位換成化名是不夠的：**同一個名字幾乎一定也會出現在自由文字裡**
    （「陳○○ 回頭訂正陸章」這種介入原因），而 `redact_text` 的 PII 偵測抓的是
    身分證號、電話、地址這類有格式的東西，**中文姓名不在它的守備範圍**。
    我們已經知道這幾個名字是誰了，就該一併換掉——這是唯一有把握做對的部分。

    長度 1 的值不收：一個字的代號（例如 `A`）拿去做字串取代會誤傷正常文字。
    """
    identities: dict[str, str] = {}
    for row in rows:
        for field in _IDENTITY_FIELDS:
            value = row.get(field)
            text = "" if value is None else str(value).strip()
            if len(text) < 2:
                continue
            token = identity_token(text)
            identities.setdefault(text, token)
            # 「陳○○（承辦）」在自由文字裡通常只寫「陳○○」，完整字串比對對不上。
            # 所以把去掉角色後綴／括號的變體也登記成同一個化名。
            for variant in _identity_variants(text):
                if len(variant) >= 2:
                    identities.setdefault(variant, token)
    return identities


def _identity_variants(text: str) -> list[str]:
    """姓名的常見寫法變體：去掉全形／半形括號後綴、去掉常見職稱後綴。"""
    variants: list[str] = []
    stripped = _ROLE_SUFFIX_RE.sub("", text).strip()
    if stripped and stripped != text:
        variants.append(stripped)
    return variants


def mask_identities(text: str, identities: dict[str, str]) -> str:
    """把已知的身分值換成化名。長的先換，避免短名字切斷長名字。"""
    if not text or not identities:
        return text
    for original in sorted(identities, key=len, reverse=True):
        text = text.replace(original, identities[original])
    return text


#: repo 根目錄的兩種寫法（Windows 反斜線／POSIX 斜線），連同結尾分隔符一起拿掉。
_ROOT_PREFIXES = (
    str(ROOT) + "\\", str(ROOT) + "/", ROOT.as_posix() + "/", str(ROOT), ROOT.as_posix(),
)

#: 角色後綴：`陳○○（承辦）` → `陳○○`。
_ROLE_SUFFIX_RE = re.compile(r"[（(][^）)]{0,12}[）)]\s*$")

#: 絕對路徑：Windows 磁碟機代號、UNC、以及使用者家目錄。
#: 這些會出現在錯誤訊息、fallback 來源說明這類**我們沒有預先設計過的自由文字**裡，
#: 而那正是 H-06 實測外洩的地方——只對已知欄位做處理，等於只鎖了想得到的那幾扇門。
_ABS_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|\\\\[^\s\\/]+[\\/]|/(?:home|Users|mnt|var)/)"
    r"[^\s\"\'<>|,;)）]*"
)


def scrub_text(value: str, identities: dict[str, str]) -> str:
    """自由文字 → 可進版控：換掉已知姓名，再把絕對路徑換成 repo 相對值或雜湊。

    repo 根目錄先整段拿掉。純靠正規表示式會被路徑裡的空白切斷——本專案的根目錄
    名稱含空白，切完會留下後半段目錄名，看起來像清乾淨了，其實把目錄結構
    漏出去一半。
    """
    text = mask_identities(str(value), identities)
    for root in _ROOT_PREFIXES:
        text = text.replace(root, "")
    return _ABS_PATH_RE.sub(lambda m: _rel(Path(m.group(0))), text)


def sanitize_public(value, identities: dict[str, str], *, limit: int = FREE_TEXT_LIMIT):
    """**遞迴**清洗任意結構（dict／list／字串），供沒有逐欄 allowlist 的區塊使用。

    `pipeline_evidence` 是從 `run_metrics` 與稽核帳本 join 出來的，欄位形狀會隨那兩邊
    演進；一個一個列 allowlist 遲早會漏。這裡改成「不管什麼形狀，所有字串都清洗」，
    新欄位預設是安全的而不是預設外流。

    數字、布林、None 原樣保留——那些是計數，不清洗才看得懂。
    """
    if isinstance(value, dict):
        return {
            key: sanitize_public(item, identities, limit=limit)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_public(item, identities, limit=limit) for item in value]
    if isinstance(value, str):
        return public_excerpt(scrub_text(value, identities), limit)
    return value


def public_row(
    row: dict, fields: Sequence[str], identities: Optional[dict[str, str]] = None
) -> dict:
    """DB 列 → 可進版控的公開列。allowlist ＋ 逐類處理。"""
    identities = identities or {}
    out: dict = {}
    for name in fields:
        if name not in row:
            continue
        value = row[name]
        if name == "snapshot_ref":
            out[name] = _public_snapshot_ref(value)
        elif name in _IDENTITY_FIELDS:
            out[name] = identity_token(value)
        elif name in _PATH_FIELDS:
            out[name] = _rel(Path(str(value))) if value else value
        elif name in _FREE_TEXT_FIELDS:
            out[name] = (
                public_excerpt(scrub_text(str(value), identities), FREE_TEXT_LIMIT)
                if value
                else value
            )
        else:
            out[name] = value
    return out


def build_manifest(
    validation_run_id: str, *, db_path: str | Path | None = None
) -> dict:
    """一次驗證的 manifest。**不含任何報告原文。**"""
    return build_manifest_with_identities(validation_run_id, db_path=db_path)[0]


def build_manifest_with_identities(
    validation_run_id: str, *, db_path: str | Path | None = None
) -> tuple[dict, dict]:
    """manifest ＋ 這份卷宗的身分化名表。

    化名表要交出去，因為 `findings.csv` 是另外寫的，它也必須套同一份對照——
    只在 manifest 上遮，姓名照樣會從逐欄判定那個檔漏出去（階段 10 H-06）。
    """
    dossier = pv.build_run_dossier(validation_run_id, db_path=db_path)
    run = dossier["run"]
    comparisons = dossier["comparisons"]
    # 先把這份卷宗裡的身分值收齊，才有辦法在自由文字裡一併換掉（見 collect_identities）。
    identities = collect_identities(
        [run, *dossier["versions"], *dossier["interventions"]]
    )

    detailed: list[dict] = []
    for comparison in comparisons:
        findings = pv.list_findings(
            comparison["comparison_id"], db_path=db_path
        )
        by_verdict: dict[str, list[dict]] = {verdict: [] for verdict in pv.VERDICTS}
        for finding in findings:
            by_verdict.setdefault(finding["verdict"], []).append(finding)
        detailed.append(
            {
                **{
                    key: (
                        public_excerpt(
                            mask_identities(str(value), identities), FREE_TEXT_LIMIT
                        )
                        if key == "not_comparable_reason" and value
                        else value
                    )
                    for key, value in comparison.items()
                    if key != "structure_summary"
                },
                "structure_summary": comparison.get("structure_summary") or {},
                "finding_total": len(findings),
                "samples": {
                    verdict: [
                        {
                            "locator": item["locator"],
                            "field_key": item["field_key"],
                            "baseline": public_excerpt(
                                scrub_text(item["baseline_value"] or "", identities)
                            ),
                            "candidate": public_excerpt(
                                scrub_text(item["candidate_value"] or "", identities)
                            ),
                        }
                        for item in rows[:SAMPLE_LIMIT]
                    ]
                    for verdict, rows in by_verdict.items()
                    if rows and verdict != pv.VERDICT_SAME
                },
            }
        )

    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "validation_run_id": validation_run_id,
        "mode": run["mode"],
        "mode_label": dossier["mode_label"],
        "mode_disclaimer": dossier["mode_disclaimer"],
        # 三處都走 allowlist：姓名化名、自由文字降級截斷、路徑轉相對值或雜湊。
        "run": public_row(run, _RUN_PUBLIC_FIELDS, identities),
        "versions": [
            public_row(version, _VERSION_PUBLIC_FIELDS, identities)
            for version in dossier["versions"]
        ],
        "comparisons": detailed,
        "interventions": [
            public_row(item, _INTERVENTION_PUBLIC_FIELDS, identities)
            for item in dossier["interventions"]
        ],
        # 要求 5 的固定規則攔截／fallback／最終核可。三態原樣帶出（present／absent／
        # not_applicable），這裡只做結構搬運，不把任何一種折成 0。
        # 這一塊沒有逐欄 allowlist（形狀會隨 run_metrics 與稽核帳本演進），
        # 所以整包遞迴清洗：所有字串都遮姓名、轉路徑，計數原樣保留。
        "pipeline_evidence": sanitize_public(
            dossier.get("pipeline_evidence") or [], identities
        ),
        "counts": {
            "version_count": len(dossier["versions"]),
            "present_version_count": sum(
                1
                for version in dossier["versions"]
                if version.get("presence") == pv.PRESENCE_PRESENT
            ),
            "absent_version_count": sum(
                1
                for version in dossier["versions"]
                if version.get("presence") == pv.PRESENCE_ABSENT
            ),
            "comparison_count": len(comparisons),
            "comparable_comparison_count": sum(
                1 for c in comparisons if c.get("comparable")
            ),
            "intervention_count": len(dossier["interventions"]),
        },
        "disclaimers": [
            dossier["mode_disclaimer"],
            "本檔由 backend/services/validation_report.py 產生，請勿手動編輯。",
            "所有數量均由實際資料計算，程式內沒有任何預期筆數常數。",
            "欄位值在寫入本目錄前已去識別化至 L1 並截斷；判定為「相同」的欄位"
            "不輸出值（見 validation_report.SAME_VALUE_PLACEHOLDER 的說明）。"
            "完整原文只在未進版控的 sqlite 內，供有權限者複驗。",
            "四類判定（相同／不同／缺漏／額外生成）與『不可比』不共用分母；"
            "本檔刻意不提供任何相同率百分比。",
        ],
    }
    # 兩邊輸入「同源但不同呈現」時，這件事必須寫進產物本身（階段 10 H-02）。
    # 只寫在技術文件的「已知限制」段，引用的人不會看到。
    if _has_manual_brief(run.get("snapshot_ref")):
        manifest["disclaimers"].append(
            "人工端與 AI 端的輸入**同源但不同呈現**：AI 讀完整的凍結看板資料，"
            "人工端讀由同一份資料產生的題目本。兩邊各自的指紋列於 run.snapshot_ref"
            "（role=ai_input／manual_brief）。因此**不得**宣稱「兩組使用相同輸入」；"
            "「缺漏」也可能是該欄未出現在題目本上，而非誰漏寫。"
        )
    return manifest, identities


def _has_manual_brief(snapshot_ref) -> bool:
    """run 的輸入清單裡有沒有登記人工端那一份（`role='manual_brief'`）。"""
    if not snapshot_ref:
        return False
    try:
        entries = json.loads(snapshot_ref)
    except (TypeError, ValueError):
        return False
    return isinstance(entries, list) and any(
        isinstance(entry, dict) and entry.get("role") == "manual_brief"
        for entry in entries
    )


def _verdict_table(chapter_summary: Sequence[dict]) -> list[str]:
    header = ["| 章 | 章名 | 相同 | 不同 | 缺漏 | 額外生成 | 合計 |",
              "|---|---|---:|---:|---:|---:|---:|"]
    rows = [
        "| {key} | {title} | {same} | {different} | {missing} | {extra} | {total} |".format(
            key=item.get("chapter_key"),
            title=item.get("chapter_title") or "",
            same=item.get(pv.VERDICT_SAME, 0),
            different=item.get(pv.VERDICT_DIFFERENT, 0),
            missing=item.get(pv.VERDICT_MISSING, 0),
            extra=item.get(pv.VERDICT_EXTRA, 0),
            total=item.get("total", 0),
        )
        for item in chapter_summary
    ]
    return header + rows


def _evidence_cell(block: Optional[dict], present_text) -> str:
    """證據三態 → 表格文字。

    `absent`（查不到）與 `not_applicable`（這條路上沒有這一關）**分別顯示原因**，
    絕不折成 0。把兩者寫成 0，讀的人會理解成「跑了，沒攔到」——那是一句假話。
    """
    if not isinstance(block, dict):
        return "—"
    status = block.get("status")
    if status == pv.EVIDENCE_NOT_APPLICABLE:
        return f"不適用（{block.get('reason') or '未說明'}）"
    if status == pv.EVIDENCE_ABSENT:
        return f"**查無紀錄**（{block.get('reason') or '未說明'}）"
    return present_text(block)


def _render_pipeline_evidence(evidence: Sequence[dict]) -> list[str]:
    """要求 5 的固定規則攔截／fallback 區塊。"""
    if not evidence:
        return [
            "（本次驗證的 AI 版沒有帶出對應的正式產報編號，因此查不到產報量測。"
            "這代表 AI 版不是經由已接量測的正式產報路徑登錄的，不是「沒有攔截」。）"
        ]
    lines: list[str] = []
    for item in evidence:
        lines += [
            f"### 產報 `{item.get('pipeline_run_id')}`",
            "",
            f"- 對應版本：`{item.get('version_id')}`",
            f"- 產報類別：`{item.get('run_kind') or '—'}`／"
            f"觸發：`{item.get('trigger_type') or '—'}`",
            f"- 草稿耗時：{item.get('draft_duration_ms') if item.get('draft_duration_ms') is not None else '—'} ms",
            "",
            "| 項目 | 內容 |",
            "|---|---|",
            "| 固定規則攔截 | {} |".format(
                _evidence_cell(
                    item.get("rule_blocks"),
                    lambda block: f"{block.get('count')} 筆",
                ).replace("|", "\\|")
            ),
            "| AI 品質提示 | {} |".format(
                _evidence_cell(
                    item.get("ai_hints"),
                    lambda block: f"{block.get('count')} 筆",
                ).replace("|", "\\|")
            ),
            "| fallback（用了備援／備援過期／無備援可用） | {} |".format(
                _evidence_cell(
                    item.get("fallback"),
                    lambda block: (
                        f"{block.get('fallback_used')}／{block.get('fallback_stale')}"
                        f"／{block.get('no_source_available')}"
                        f"；來源：{block.get('sources') or '無'}"
                    ),
                ).replace("|", "\\|")
            ),
            "| 產報端最終核可 | {} |".format(
                _evidence_cell(
                    item.get("final_approval"),
                    lambda block: (
                        f"{block.get('final_decision') or '（未記錄）'}"
                        f"；退回 {block.get('human_rejection_count')} 次"
                        f"；修改欄位 {block.get('modified_field_count')}"
                        f"（{block.get('modified_field_method') or '—'}）"
                    ),
                ).replace("|", "\\|")
            ),
            "",
        ]
        coverage = item.get("audit_coverage") or {}
        if coverage.get("status") == pv.EVIDENCE_ABSENT:
            lines += [f"- 稽核帳本涵蓋度：**查無**（{coverage.get('reason')}）", ""]
        elif coverage:
            lines += [
                "- 稽核帳本涵蓋度："
                + "、".join(
                    f"{name} {count}"
                    for name, count in (coverage.get("counts") or {}).items()
                )
                + (
                    f"；缺：{'、'.join(coverage.get('missing') or [])}"
                    if coverage.get("missing")
                    else "；五類必記事件齊備"
                ),
                "",
            ]
    return lines


def render_comparison_markdown(manifest: dict) -> str:
    """人可讀的比較報告。**開頭第一句就講清楚這是哪一種驗證**。"""
    run = manifest["run"]
    lines: list[str] = [
        f"# 平行驗證比較報告：{manifest['validation_run_id']}",
        "",
        f"> **驗證模式：{manifest['mode_label']}（`{manifest['mode']}`）**",
        f"> {manifest['mode_disclaimer']}",
        "",
        "## 一、驗證基本資料",
        "",
        "| 項目 | 內容 |",
        "|---|---|",
        f"| 驗證編號 | `{manifest['validation_run_id']}` |",
        f"| 事件 | {run.get('event_key') or '—'} |",
        f"| 報次 | {run.get('report_seq') if run.get('report_seq') is not None else '—'} |",
        f"| 鎖定資料截止時間 | {run.get('data_cutoff') or '—'} |",
        f"| 截止時間取自 | {run.get('cutoff_source') or '—'} |",
        f"| 鎖定時間 | {run.get('cutoff_locked_at') or '—'} |",
        f"| 輸入快照指紋 | `{run.get('snapshot_digest') or '—'}` |",
        f"| 狀態 | {run.get('status')} |",
        f"| 最終核可結果 | {run.get('final_decision') or '（未記錄）'} |",
        "",
        "## 二、版本（要求 3、4）",
        "",
        "| 邊 | 版本 | 作者類型 | 有無 | 開始 | 完成 | 耗時(ms) | 內容 SHA-256 |",
        "|---|---|---|---|---|---|---:|---|",
    ]
    for version in manifest["versions"]:
        sha = version.get("content_sha256")
        lines.append(
            "| {side} | {variant} | {author} | {presence} | {start} | {end} | "
            "{ms} | `{sha}` |".format(
                side=version.get("side"),
                variant=version.get("variant"),
                author=version.get("author_kind") or "—",
                presence=(
                    "有"
                    if version.get("presence") == pv.PRESENCE_PRESENT
                    else f"**無**（{version.get('absent_reason') or '未說明'}）"
                ),
                start=version.get("started_at") or "—",
                end=version.get("completed_at") or "—",
                ms=version.get("duration_ms") if version.get("duration_ms") is not None else "—",
                sha=(sha[:16] + "…") if sha else "—",
            )
        )

    lines += ["", "## 三、逐章逐欄比對（要求 5）", ""]
    if not manifest["comparisons"]:
        lines.append("（本次驗證尚未執行任何比對。）")
    for comparison in manifest["comparisons"]:
        lines += [
            f"### 比對 `{comparison['comparison_id']}`",
            "",
            f"- 基準方：`{comparison.get('baseline_version_id')}`",
            f"- 受測方：`{comparison.get('candidate_version_id')}`",
            f"- 配對型態：`{comparison.get('pair_kind')}`",
            "",
        ]
        if not comparison.get("comparable"):
            lines += [
                f"> **不可比**：{comparison.get('not_comparable_reason')}",
                ">",
                "> 不可比**不等於零差異**。這一組沒有產生任何「相同／不同」的計數，"
                "也不得被引用成「兩份一致」。",
                "",
            ]
            continue
        structure = comparison.get("structure_summary") or {}
        lines += [
            "| 判定 | 欄位數 |",
            "|---|---:|",
            f"| 相同 | {comparison.get('same_count')} |",
            f"| 不同 | {comparison.get('different_count')} |",
            f"| 缺漏（基準方有、受測方無） | {comparison.get('missing_count')} |",
            f"| 額外生成（受測方有、基準方無） | {comparison.get('extra_count')} |",
            f"| **可比欄位合計** | **{comparison.get('finding_total')}** |",
            "",
            f"- 基準方欄位數：{comparison.get('baseline_field_count')}；"
            f"受測方欄位數：{comparison.get('candidate_field_count')}",
            f"- 章節順序一致：{'是' if structure.get('chapter_order_identical') else '否'}",
            f"- 只有基準方有的章：{structure.get('chapters_only_in_baseline') or '無'}",
            f"- 只有受測方有的章：{structure.get('chapters_only_in_candidate') or '無'}",
            "",
            "#### 逐章",
            "",
        ]
        lines += _verdict_table(comparison.get("chapter_summary") or [])
        lines.append("")
        for verdict in (pv.VERDICT_DIFFERENT, pv.VERDICT_MISSING, pv.VERDICT_EXTRA):
            samples = (comparison.get("samples") or {}).get(verdict) or []
            if not samples:
                continue
            total = comparison.get(f"{verdict}_count") or 0
            lines += [
                f"#### {pv.VERDICT_LABELS[verdict]}樣本"
                f"（共 {total} 筆，以下列 {len(samples)} 筆）",
                "",
                "| 位置 | 基準方 | 受測方 |",
                "|---|---|---|",
            ]
            for sample in samples:
                lines.append(
                    "| {loc} | {base} | {cand} |".format(
                        loc=sample["locator"].replace("|", "\\|"),
                        base=(sample["baseline"] or "—").replace("|", "\\|"),
                        cand=(sample["candidate"] or "—").replace("|", "\\|"),
                    )
                )
            lines.append("")

    lines += ["## 四、人工介入紀錄（要求 6）", ""]
    if not manifest["interventions"]:
        lines.append("（本次驗證未記錄任何人工介入。）")
    else:
        lines += [
            "| 時間 | 操作者 | 類型 | 對象 | 原因 |",
            "|---|---|---|---|---|",
        ]
        for item in manifest["interventions"]:
            lines.append(
                "| {at} | {actor} | {kind} | {target} | {reason} |".format(
                    at=item.get("occurred_at"),
                    actor=item.get("actor") or "—",
                    kind=item.get("intervention_type"),
                    target=(item.get("target") or "整份").replace("|", "\\|"),
                    reason=public_excerpt(item.get("reason"), 120).replace("|", "\\|"),
                )
            )
    lines += ["", "## 五、正式產報證據：固定規則攔截與 fallback", ""]
    lines += _render_pipeline_evidence(manifest.get("pipeline_evidence") or [])
    lines += [
        "",
        "## 六、最終核可",
        "",
        f"- 結果：**{manifest['run'].get('final_decision') or '（未記錄）'}**",
        f"- 決定者（化名）：{manifest['run'].get('decided_by') or '—'}",
        f"- 決定時間：{manifest['run'].get('decided_at') or '—'}",
        f"- 理由：{public_excerpt(manifest['run'].get('decision_reason'), 200) or '—'}",
        "",
        "## 七、本報告不宣稱的事",
        "",
    ]
    lines += [f"- {item}" for item in manifest["disclaimers"]]
    lines.append("")
    return "\n".join(lines)


FINDINGS_HEADER = (
    "comparison_id", "chapter_key", "chapter_title", "section_title",
    "field_key", "label", "locator", "kind", "verdict",
    "baseline_excerpt", "candidate_excerpt", "positional",
)

#: 判定為「相同」的列**不輸出值**。
#:
#: 兩個理由，缺一不可：
#: ①**必要性**——這一份會進版控，而它的輸入（歷年處置報告、看板快照）是刻意
#:   gitignore 的真實災情資料。差異報告要回答的是「哪一欄不一樣」；相同的那幾欄
#:   把內容搬進 git 沒有增加任何說明力，只是把不該進版控的東西換個路徑帶進來。
#: ②**可驗證性沒有損失**——「相同」的定義就是兩邊正規化後相等，而兩份版本的
#:   完整 SHA-256 都寫在 manifest 上。有權限的人拿原始 sqlite 重算，
#:   任何一格對不上都會反映在計數與雜湊上。
SAME_VALUE_PLACEHOLDER = "（兩邊相同，值不輸出）"


def write_findings_csv(
    path: Path, validation_run_id: str, *,
    identities: Optional[dict[str, str]] = None,
    db_path: str | Path | None = None,
) -> int:
    """逐欄判定 CSV。回傳寫出筆數。

    值一律走 `public_excerpt`（去識別化 + 截斷）；判定為「相同」的列另外套
    `SAME_VALUE_PLACEHOLDER`（見該常數的說明）。**每一列都會輸出**——
    少列幾列會讓筆數與 manifest 對不上，`check_report` 會當場紅燈。
    """
    rows = 0
    # 換行一律 LF：`csv.writer` 的預設 `lineterminator` 是 CRLF，而 repo 的
    # `.gitattributes` 是 `* text=auto eol=lf`——git 會把它存成 LF，於是**別台機器
    # checkout 出來的位元組與產生當下算的 SHA-256 對不上**，`check_report` 在 CI 上
    # 必定紅燈，而且錯誤訊息會寫「疑似手改」，指向完全錯誤的方向。
    # 產出、儲存、checkout 三者的位元組必須相同，checksum 才有意義。
    # （`newline=""` 是關掉 Python 的換行轉換，真正決定換行的是 `lineterminator`。）
    with io.open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(FINDINGS_HEADER)
        for comparison in pv.list_comparisons(validation_run_id, db_path=db_path):
            for finding in pv.list_findings(
                comparison["comparison_id"], db_path=db_path
            ):
                if finding["verdict"] == pv.VERDICT_SAME:
                    baseline = candidate = SAME_VALUE_PLACEHOLDER
                else:
                    # 報告內文本身可能有承辦人簽名——這個檔會進版控（H-06）。
                    baseline = public_excerpt(
                        scrub_text(finding["baseline_value"] or "", identities or {})
                    )
                    candidate = public_excerpt(
                        scrub_text(finding["candidate_value"] or "", identities or {})
                    )
                writer.writerow(
                    [
                        finding["comparison_id"], finding["chapter_key"],
                        finding["chapter_title"], finding["section_title"],
                        finding["field_key"], finding["label"], finding["locator"],
                        finding["kind"], finding["verdict"],
                        baseline, candidate, finding["positional"],
                    ]
                )
                rows += 1
    return rows


def write_report(
    validation_run_id: str,
    *,
    out_root: Path = DEFAULT_OUT_ROOT,
    db_path: str | Path | None = None,
) -> dict:
    """產出比較報告與 evidence manifest（要求 8）。回傳寫出的檔案清單與摘要。"""
    manifest, identities = build_manifest_with_identities(
        validation_run_id, db_path=db_path
    )
    out_dir = Path(out_root) / validation_run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    with io.open(out_dir / MANIFEST_NAME, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    with io.open(out_dir / COMPARISON_NAME, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(render_comparison_markdown(manifest))
    finding_rows = write_findings_csv(
        out_dir / FINDINGS_NAME, validation_run_id,
        identities=identities, db_path=db_path,
    )

    checksum_lines = [
        f"{_sha256(out_dir / name)}  {name}"
        for name in CHECKSUMMED
        if (out_dir / name).exists()
    ]
    with io.open(out_dir / CHECKSUMS_NAME, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(checksum_lines) + "\n")

    return {
        # 真實路徑給程式用（呼叫端還要接著讀／驗這個目錄）；
        # `out_dir_display` 才是拿來印或寫進文件的那個值。分開是因為 `_rel()` 現在
        # 會把 repo 外的路徑換成雜湊，直接拿去 open() 會得到一個假的相對路徑。
        "out_dir": str(out_dir),
        "out_dir_display": _rel(out_dir),
        "files": [*CHECKSUMMED, CHECKSUMS_NAME],
        "finding_rows": finding_rows,
        "manifest": manifest,
    }


_SHA_LINE_PARTS = 2


def check_report(out_dir: Path) -> list[str]:
    """驗某一份驗證產物是否自洽。**不碰活資料**，供 CI 使用。

    三件事：①三個產物都在；②`checksums.txt` 列出的名稱集合恰等於產物集合
    （只驗「列出的都對」可以靠一起刪掉來繞過，這是階段 8 H-04 學到的）；
    ③manifest 的計數與 `findings.csv` 的實際列數對得上。
    """
    problems: list[str] = []
    out_dir = Path(out_dir)
    for name in (*CHECKSUMMED, CHECKSUMS_NAME):
        if not (out_dir / name).exists():
            problems.append(f"缺少產物：{name}")
    if problems:
        return problems

    listed: dict[str, str] = {}
    for line in (out_dir / CHECKSUMS_NAME).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split("  ")
        if len(parts) != _SHA_LINE_PARTS:
            problems.append(f"checksums 格式不合法：{line.strip()!r}")
            continue
        digest, name = parts[0].strip(), parts[1].strip()
        if name in listed:
            problems.append(f"checksums 有重複項目：{name}")
            continue
        listed[name] = digest

    missing = sorted(set(CHECKSUMMED) - set(listed))
    extra = sorted(set(listed) - set(CHECKSUMMED))
    if missing:
        problems.append("checksums 缺少必要產物：" + "、".join(missing))
    if extra:
        problems.append("checksums 有非預期項目：" + "、".join(extra))
    for name, digest in listed.items():
        target = out_dir / name
        if target.exists() and _sha256(target) != digest:
            problems.append(f"檔案內容與 checksums 不符（疑似手改）：{name}")

    manifest = json.loads((out_dir / MANIFEST_NAME).read_text(encoding="utf-8"))
    problems += _check_counts_against_csv(manifest, out_dir / FINDINGS_NAME)

    if manifest.get("mode") not in pv.MODES:
        problems.append(f"manifest 的 mode 不合法：{manifest.get('mode')!r}")
    elif manifest.get("mode_label") != pv.MODE_LABELS[manifest["mode"]]:
        problems.append(
            "manifest 的模式標籤（mode_label）與模式不符，疑似手改："
            f"{manifest.get('mode_label')!r} ≠ "
            f"{pv.MODE_LABELS[manifest['mode']]!r}"
        )
    return problems


def _recount_findings(csv_path: Path) -> tuple[dict, dict, list[str]]:
    """從 `findings.csv` 重算計數。回傳（逐比對計數, 逐比對逐章計數, 問題）。"""
    per_comparison: dict[str, dict] = {}
    per_chapter: dict[str, dict] = {}
    problems: list[str] = []
    with io.open(csv_path, encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        if tuple(header) != FINDINGS_HEADER:
            problems.append(
                f"findings.csv 欄位不符：{header} ≠ {list(FINDINGS_HEADER)}"
            )
            return per_comparison, per_chapter, problems
        for row in reader:
            comparison_id = (row.get("comparison_id") or "").strip()
            verdict = (row.get("verdict") or "").strip()
            if verdict not in pv.VERDICTS:
                problems.append(f"findings.csv 有不合法的判定：{verdict!r}")
                continue
            bucket = per_comparison.setdefault(
                comparison_id, {name: 0 for name in pv.VERDICTS}
            )
            bucket[verdict] += 1
            chapter_key = (row.get("chapter_key") or "").strip() or "?"
            chapters = per_chapter.setdefault(comparison_id, {})
            chapter = chapters.setdefault(
                chapter_key, {name: 0 for name in pv.VERDICTS}
            )
            chapter[verdict] += 1
            chapter["total"] = chapter.get("total", 0) + 1
    return per_comparison, per_chapter, problems


def _check_counts_against_csv(manifest: dict, csv_path: Path) -> list[str]:
    """manifest 的每一個計數都必須能從 `findings.csv` 重算出來（H-10）。

    原本只比「總列數」：改一筆 `same_count` 再重算該檔 checksum 就能過關，而
    `same_count` 正是對外會被引用的那個數字。checksum 只證明「檔案沒被改」，
    不證明「檔案之間說的是同一件事」——後者要靠交叉重算。

    重算四類判定、`not_comparable`、逐章合計，並驗交叉引用：
    CSV 裡不得出現 manifest 沒有的 `comparison_id`，反之亦然。
    """
    problems: list[str] = []
    per_comparison, per_chapter, parse_problems = _recount_findings(csv_path)
    problems += parse_problems
    if parse_problems:
        return problems

    comparisons = manifest.get("comparisons") or []
    run_id = manifest.get("validation_run_id")
    listed_ids = set()
    for comparison in comparisons:
        comparison_id = comparison.get("comparison_id")
        listed_ids.add(comparison_id)
        if comparison.get("validation_run_id") not in (None, run_id):
            problems.append(
                f"比對 {comparison_id} 的 validation_run_id "
                f"{comparison.get('validation_run_id')!r} 與 manifest 的 {run_id!r} 不符"
            )
        actual = per_comparison.get(comparison_id, {name: 0 for name in pv.VERDICTS})
        actual_total = sum(actual.values())

        if not comparison.get("comparable"):
            # 不可比的那一組不該有任何逐欄判定。有的話代表「不可比」是後來被改上去的。
            if actual_total:
                problems.append(
                    f"比對 {comparison_id} 標為不可比，findings.csv 卻有 "
                    f"{actual_total} 筆判定"
                )
            continue

        for verdict in pv.VERDICTS:
            declared = int(comparison.get(f"{verdict}_count") or 0)
            if declared != actual[verdict]:
                problems.append(
                    f"比對 {comparison_id} 的 {pv.VERDICT_LABELS[verdict]}計數不符："
                    f"manifest {declared}，findings.csv 重算 {actual[verdict]}"
                )
        declared_total = int(comparison.get("finding_total") or 0)
        if declared_total != actual_total:
            problems.append(
                f"比對 {comparison_id} 的 finding_total 不符："
                f"manifest {declared_total}，findings.csv 重算 {actual_total}"
            )

        chapters = per_chapter.get(comparison_id, {})
        declared_chapters = comparison.get("chapter_summary") or []
        declared_keys = {item.get("chapter_key") for item in declared_chapters}
        if declared_keys != set(chapters):
            problems.append(
                f"比對 {comparison_id} 的逐章清單不符："
                f"manifest {sorted(k for k in declared_keys if k)}，"
                f"findings.csv 重算 {sorted(chapters)}"
            )
        for item in declared_chapters:
            actual_chapter = chapters.get(item.get("chapter_key"))
            if actual_chapter is None:
                continue
            for verdict in pv.VERDICTS:
                if int(item.get(verdict) or 0) != actual_chapter[verdict]:
                    problems.append(
                        f"比對 {comparison_id} 第 {item.get('chapter_key')} 章的"
                        f"{pv.VERDICT_LABELS[verdict]}計數不符："
                        f"manifest {item.get(verdict)}，"
                        f"findings.csv 重算 {actual_chapter[verdict]}"
                    )
            if int(item.get("total") or 0) != actual_chapter.get("total", 0):
                problems.append(
                    f"比對 {comparison_id} 第 {item.get('chapter_key')} 章的合計不符："
                    f"manifest {item.get('total')}，"
                    f"findings.csv 重算 {actual_chapter.get('total', 0)}"
                )

    orphan = sorted(set(per_comparison) - listed_ids)
    if orphan:
        problems.append(
            "findings.csv 出現 manifest 沒有的比對編號：" + "、".join(orphan)
        )

    counts = manifest.get("counts") or {}
    if int(counts.get("comparison_count") or 0) != len(comparisons):
        problems.append(
            f"manifest.counts.comparison_count {counts.get('comparison_count')} "
            f"與實際比對數 {len(comparisons)} 不符"
        )
    comparable = sum(1 for item in comparisons if item.get("comparable"))
    if int(counts.get("comparable_comparison_count") or 0) != comparable:
        problems.append(
            f"manifest.counts.comparable_comparison_count "
            f"{counts.get('comparable_comparison_count')} 與實際 {comparable} 不符"
        )
    return problems


def summarize_all(
    *, out_root: Path = DEFAULT_OUT_ROOT, db_path: str | Path | None = None
) -> dict:
    """所有驗證的跨模式統計，供併入階段 8 的 evidence manifest。

    **每一個 run 都要通過與單份報告相同的模式守門**（階段 9 外部程式審查 H-01）。

    原本這裡直接讀 `validation_runs` / `validation_comparisons`，不經
    `build_run_dossier()` 也不叫 `assert_mode_claim()`。於是建立一個缺人工版的
    `live_parallel` run 之後：單份報告寫不出來（守門有效），但 CLI `list` 與正式
    evidence manifest 仍會把它列成「真實事件平行驗證」並把它的比較數字累計進去。
    守門只鎖了一扇門，摘要那扇是開的——而對外被引用的通常正是摘要。

    不符者進 `invalid_runs`（附理由），**完全不進任何模式統計**，也不列在 `runs`。
    """
    runs = pv.list_runs(db_path=db_path)
    valid_runs: list[dict] = []
    invalid_runs: list[dict] = []
    comparisons: list[dict] = []
    for run in runs:
        validation_run_id = run["validation_run_id"]
        run_comparisons = pv.list_comparisons(validation_run_id, db_path=db_path)
        try:
            pv.assert_mode_claim(
                run["mode"],
                pv.list_versions(validation_run_id, db_path=db_path),
                run_comparisons,
            )
        except pv.ValidationError as exc:
            invalid_runs.append(
                {
                    "validation_run_id": validation_run_id,
                    "mode": run.get("mode"),
                    "claim_invalid": True,
                    "reason": public_excerpt(public_reason(exc), FREE_TEXT_LIMIT),
                }
            )
            continue
        valid_runs.append(run)
        comparisons.extend(run_comparisons)

    summary = pv.summarize_runs(valid_runs, comparisons)
    summary["runs"] = [
        {
            "validation_run_id": run["validation_run_id"],
            "mode": run["mode"],
            "mode_label": pv.MODE_LABELS[run["mode"]],
            "event_key": run.get("event_key"),
            "report_seq": run.get("report_seq"),
            "data_cutoff": run.get("data_cutoff"),
            "snapshot_digest": run.get("snapshot_digest"),
            "status": run.get("status"),
            "final_decision": run.get("final_decision"),
            "report_dir": _rel(Path(out_root) / run["validation_run_id"]),
        }
        for run in valid_runs
    ]
    summary["invalid_runs"] = invalid_runs
    summary["invalid_run_count"] = len(invalid_runs)
    summary["note"] += (
        "　撐不起自己所宣稱模式的驗證列在 invalid_runs，"
        "不計入上面任何一個數字。"
    )
    return summary
