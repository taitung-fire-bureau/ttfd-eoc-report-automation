"""可重現的證據輸出工具（階段 8）。

## 為什麼要有這支程式

對外要引用的數字——產報幾次、平均多久、備援切過幾次、測試過幾項——目前全部是人工
寫進簡報 HTML 的。人工數字的問題不是懶，是**會過期而且無法當場證明**：程式改了、
測試改了，簡報上的數字不會自己跟著動，被問到「這個 97% 現在還成立嗎」時沒有人答得出來。

階段 7 的 `failure_injection_report.py` 已經證明這條路可行。這支是同一個想法的一般化：
**所有對外數字都必須能從 manifest 推導出來，而 manifest 必須能從原始資料重新產生。**

## 產出

    docs/evidence/latest/
        evidence_manifest.json   ← 單一事實來源（含它彙總的原始列，可自行重算）
        run_summary.csv          ← 一列一次產報
        test_summary.json        ← 逐套件 passed/failed/errors/skipped/absent
        raw_logs.csv             ← 原始 log 清單（檔案本身不進 git，但 SHA-256 進）
        deck_figures.json        ← 簡報可引用的具名數字
        checksums.txt            ← 以上檔案的 SHA-256

## 兩種模式，刻意分開

- **產生**（預設）：讀活的量測 DB、稽核帳本與測試輸出檔，寫出上面那組檔案。
  結果會因為機器上跑過什麼而不同，這是應該的。
- **`--check`**：**完全不碰活資料**。它只做四件事——
  ①用 manifest 內嵌的原始列重算統計，看是否與 manifest 寫的一致；
  ②驗 `checksums.txt` 與旁邊的檔案相符；
  ③驗測試四桶加得回總數；
  ④驗簡報 HTML 的數字與 manifest 一致。
  四件事全部只看 committed 檔案，所以在 CI 上是決定性的——它抓的是
  「有人手改了數字」與「簡報跟 manifest 走鐘了」，不是「這台機器今天跑了幾次」。

## 用法

    python backend/scripts/evidence_manifest.py            # 產生（寫 docs/evidence/latest/）
    python backend/scripts/evidence_manifest.py --check     # CI：漂移即非 0
    python backend/scripts/evidence_manifest.py --out docs/evidence/20260901-1200/
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.scripts._safe_paths import (  # noqa: E402
    explicit_file,
    explicit_output_dir,
    repo_relative,
    resolve_under,
    safe_child,
)
from backend.services import (  # noqa: E402
    evidence_stats,
    parallel_validation,
    run_metrics,
    validation_report,
)
from backend.utils.public_errors import public_error, public_reason  # noqa: E402

MANIFEST_SCHEMA_VERSION = 1

DEFAULT_OUT = ROOT / "docs" / "evidence" / "latest"
DEFAULT_RAW_DIR = ROOT / "data" / "evidence_raw"
DEFAULT_DECK_MAP = ROOT / "docs" / "evidence" / "deck_figures_map.json"
FAILURE_INJECTION_RESULTS = (
    ROOT / "tests" / "failure_injection" / "_artifacts" / "results.jsonl"
)

MANIFEST_NAME = "evidence_manifest.json"
RUN_CSV_NAME = "run_summary.csv"
TEST_JSON_NAME = "test_summary.json"
RAW_CSV_NAME = "raw_logs.csv"
DECK_JSON_NAME = "deck_figures.json"
CHECKSUMS_NAME = "checksums.txt"

#: `checksums.txt` 涵蓋的檔案。**不含它自己**——把自己的雜湊寫進自己裡面無法收斂。
CHECKSUMMED = (MANIFEST_NAME, RUN_CSV_NAME, TEST_JSON_NAME, RAW_CSV_NAME, DECK_JSON_NAME)

#: 產生時間每次都不同，不納入漂移比對；其餘一字不差才算同步。
VOLATILE_KEYS = ("generated_at",)


# ── 小工具 ──────────────────────────────────────────────────────

def rel(path) -> str:
    """repo 相對路徑（posix）；不在 repo 底下就回絕對路徑。

    Windows 上 `Path.relative_to()` 與 `os.path.relpath()` 對**跨磁碟**路徑都會丟
    `ValueError`。專案在 D 槽，而 pytest 的 `tmp_path` 在 C 槽——直接用會讓每一個以
    tmp 目錄當輸入的測試整批爆掉，而正式跑（全部在同一顆磁碟）看起來完全正常。
    """
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return Path(path).as_posix()


def sha256_of(path: Path, *, allowed_root: Path | None = None) -> str:
    safe_path = (
        resolve_under(path, allowed_root, label="hash input")
        if allowed_root is not None else Path(path).expanduser().resolve()
    )
    digest = hashlib.sha256()
    with safe_path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 16), b""):
            digest.update(block)
    return digest.hexdigest()


def _git_commit() -> Optional[str]:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT,
            capture_output=True, timeout=10, check=False,
        )
        # 明確以 utf-8 解，不吃主控台的 cp950（見 `is_git_tracked` 的同一個坑）。
        return out.stdout.decode("utf-8", "replace").strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _write_json(path: Path, payload: Any) -> None:
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


def _read_json(path: Path) -> Any:
    path = Path(path).expanduser().resolve()
    with io.open(path, encoding="utf-8") as handle:
        return json.load(handle)


# ── 蒐集：測試結果 ──────────────────────────────────────────────

def collect_test_suites(raw_dir: Path) -> list[dict]:
    """從原始 log 目錄收集各測試套件的結果。

    **檔案不在就是 `absent`，不是 0 通過。** 這個區別是本階段要求 2 的核心：
    缺一份輸入時通過數變小是誠實的；當成 0 通過會讓通過率被無聲稀釋，
    當成不存在則會讓人以為全部都跑過了。
    """
    suites: list[dict] = []
    junit_specs = (
        ("pytest-unit", "pytest-unit.xml"),
        ("pytest-integration", "pytest-integration.xml"),
        ("pytest-failure-injection", "pytest-failure-injection.xml"),
    )
    for name, filename in junit_specs:
        path = safe_child(raw_dir, filename, label="test result filename")
        if not path.exists():
            suites.append(evidence_stats.absent_suite(
                name, f"找不到 {rel(path)}（尚未以 --junitxml 產生）"
            ))
            continue
        suites.append(evidence_stats.parse_junit_xml(
            name, path.read_text(encoding="utf-8"),
            source=rel(path),
        ))

    jest_path = safe_child(raw_dir, "jest.json", label="jest result filename")
    if jest_path.exists():
        suites.append(evidence_stats.parse_jest_json(
            "jest", _read_json(jest_path),
            source=rel(jest_path),
        ))
    else:
        suites.append(evidence_stats.absent_suite(
            "jest", f"找不到 {rel(jest_path)}"
            "（尚未以 npm test -- --json --outputFile 產生）"
        ))
    return suites


def collect_scenario_matrix(path: Path = FAILURE_INJECTION_RESULTS) -> Optional[dict]:
    """階段 7 的失敗注入情境矩陣。缺席時回 `None`，不以 0 充數。"""
    if not path.exists():
        return None
    rows = []
    with io.open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return evidence_stats.summarize_scenario_matrix(
        rows, source=rel(path)
    )


# ── 蒐集：產報列與稽核帳本 ──────────────────────────────────────

#: 寫進 manifest 的量測欄位。白名單而非「全部」——manifest 會進版控，
#: 欄位一旦寫出去就很難收回，寧可明確列舉。
RUN_FIELDS = (
    "run_id", "run_kind", "trigger_type", "event", "report_seq",
    "attempt_no", "retry_of_run_id",
    "collection_started_at", "draft_completed_at", "draft_duration_ms",
    "stopped_at",
    "fallback_triggered", "fallback_stale", "fallback_unavailable",
    "rule_block_count", "ai_hint_count",
    "review_started_at", "review_ended_at", "review_duration_ms",
    "human_rejection_count", "modified_field_count", "modified_field_method",
    "final_decision", "created_at", "updated_at",
)


def collect_runs(db_path: Optional[Path]) -> list[dict]:
    rows = run_metrics.list_run_metrics(db_path=db_path)
    collected = []
    for row in rows:
        record = {field: row.get(field) for field in RUN_FIELDS}
        record["agent_durations"] = row.get("agent_durations") or []
        record["fallback_sources"] = row.get("fallback_sources") or {}
        record["rule_blocks"] = row.get("rule_blocks") or []
        record["ai_hints"] = row.get("ai_hints") or []
        collected.append(record)
    return collected


def collect_parallel_validation(db_path: Optional[Path]) -> dict:
    """平行驗證的跨模式摘要。讀不到就誠實說讀不到，**不回一個空的成功樣子**。"""
    try:
        return validation_report.summarize_all(db_path=db_path)
    except Exception as exc:  # noqa: BLE001 — 讀不到驗證資料不該讓證據產不出來
        return {"status": "unavailable", "reason": public_reason(exc), "by_mode": [], "runs": []}


def collect_audit_summary() -> dict:
    """稽核帳本的完整性與規則執行統計。讀不到就誠實說讀不到。"""
    try:
        from backend.services.audit_ledger import read_ledger, verify_ledger

        ledger = read_ledger()
        verdict = verify_ledger(ledger)
        return {
            "status": "read",
            "entry_count": len(ledger),
            "integrity": verdict["status"],
            "broken_at": verdict.get("broken_at"),
            "rule_checks": evidence_stats.count_rule_blocks(ledger),
            "note": (
                "鏈完整不等於沒有被截斷尾端——尾端截斷偵測仍是已知缺口"
                "（H-08）。"
            ),
        }
    except Exception as exc:  # noqa: BLE001 — 讀不到帳本不該讓證據產不出來
        return {"status": "unavailable", "reason": public_reason(exc)}


# ── 蒐集：原始 log 清單 ─────────────────────────────────────────

def collect_raw_logs(raw_dir: Path, db_path: Optional[Path]) -> list[dict]:
    """原始 log 的清單與指紋。

    **檔案本身不進 git**（可能含真實災情資料與大型 sqlite），但路徑、大小、
    SHA-256 與產生時間進 manifest——要複驗的人拿得到指紋去比對他手上那份。
    """
    safe_raw_dir = explicit_output_dir(raw_dir, label="raw log directory")
    entries: list[dict] = []
    candidates: list[Path] = []
    if safe_raw_dir.exists():
        candidates.extend(sorted(p for p in safe_raw_dir.rglob("*") if p.is_file()))
    if FAILURE_INJECTION_RESULTS.exists():
        candidates.append(resolve_under(FAILURE_INJECTION_RESULTS, ROOT,
                                       label="failure injection result"))
    resolved_db = explicit_file(db_path, label="SQLite path") if db_path else None
    if resolved_db and resolved_db.exists():
        candidates.append(resolved_db)

    for path in candidates:
        try:
            if resolved_db is not None and path == resolved_db:
                allowed_root = resolved_db.parent
            elif path.is_relative_to(safe_raw_dir):
                allowed_root = safe_raw_dir
            else:
                allowed_root = ROOT
            safe_path = resolve_under(
                path, allowed_root,
                label="raw log path",
            )
            stat = safe_path.stat()
            entries.append({
                "path": rel(safe_path),
                "bytes": stat.st_size,
                "sha256": sha256_of(safe_path),
                "modified_at": datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(),
                "committed": False,
            })
        except (OSError, ValueError) as exc:
            entries.append({
                "path": rel(path),
                "bytes": None, "sha256": None, "modified_at": None,
                "committed": False, **public_error(exc),
            })
    return entries


# ── 簡報數字 ────────────────────────────────────────────────────

def _resolve_pointer(payload: Any, pointer: str) -> Any:
    """以 `a.b.c` 取值。取不到回哨兵物件，讓呼叫端能分辨「值是 None」與「路徑錯」。"""
    current = payload
    for part in pointer.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return _MISSING
    return current


class _Missing:
    def __repr__(self) -> str:  # pragma: no cover - 只為錯誤訊息好讀
        return "<missing>"


_MISSING = _Missing()


def build_deck_figures(manifest: dict, deck_map: dict) -> dict:
    """把簡報要引用的數字從 manifest 抽出來，成為具名清單。

    路徑取不到值時記 `"unresolved"`，**不填 0 也不省略**——簡報上少一個數字很明顯，
    多一個錯的 0 沒人會發現。
    """
    figures: dict[str, Any] = {}
    for figure_id, spec in (deck_map.get("figures") or {}).items():
        pointer = spec.get("manifest_path") if isinstance(spec, dict) else spec
        value = _resolve_pointer(manifest, str(pointer))
        figures[figure_id] = {
            "manifest_path": pointer,
            "value": None if value is _MISSING else value,
            "status": "unresolved" if value is _MISSING else "ok",
            "label": spec.get("label") if isinstance(spec, dict) else None,
        }
    return {
        "deck": deck_map.get("deck"),
        "figures": figures,
        "note": (
            "簡報數字一律由此檔產生。手改簡報 HTML 而未重跑本工具，"
            "`evidence_manifest.py --check` 會紅燈。"
        ),
    }


def is_git_tracked(path: Path) -> bool:
    """這個檔有沒有進版控。

    `--check` 必須是決定性的：同一個 checkout 在任何機器上都要得到同一個結論。
    成果展簡報**不在版控內**，所以某台機器上剛好有那個檔、別台沒有，就會得到不同
    結果（階段 8 code review M-02）。未追蹤的檔一律不納入比對。
    """
    try:
        # 只看 return code，**不解碼輸出**：git 會把含中文的路徑原樣印回來，
        # 在 cp950 主控台上以 text=True 讀會在 reader thread 裡丟 UnicodeDecodeError。
        relative_path = repo_relative(path, ROOT)
        out = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", relative_path], cwd=ROOT,
            capture_output=True, timeout=10, check=False,
        )
        return out.returncode == 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def check_deck_html(deck_path: Path, figures: dict, *, require_tracked: bool = True) -> dict:
    """比對簡報 HTML 內 `data-figure="<id>"` 元素的文字與 manifest 數字。

    **找不到標記時回報 `unmapped`，不得當成通過。** 這是誠實與方便之間唯一站得住的
    折衷：本階段依裁示不改已定案的簡報版面，所以現況多半是「比不了」——
    那就明說比不了，而不是讓 CI 綠燈假裝已經連動。
    """
    if not deck_path.exists():
        return {"status": "deck_missing", "deck": rel(deck_path), "checked": 0}
    if require_tracked and not is_git_tracked(deck_path):
        return {"status": "deck_untracked", "deck": rel(deck_path), "checked": 0}
    html = deck_path.read_text(encoding="utf-8", errors="replace")
    results: list[dict] = []
    for figure_id, figure in (figures.get("figures") or {}).items():
        pattern = re.compile(
            r'data-figure="' + re.escape(figure_id) + r'"[^>]*>(.*?)<',
            re.DOTALL,
        )
        match = pattern.search(html)
        if not match:
            results.append({"figure": figure_id, "status": "unmapped"})
            continue
        rendered = match.group(1).strip()
        expected = "" if figure["value"] is None else str(figure["value"])
        results.append({
            "figure": figure_id,
            "status": "ok" if rendered == expected else "drift",
            "deck_value": rendered,
            "manifest_value": expected,
        })
    return {
        "status": "checked",
        "deck": rel(deck_path),
        "checked": len(results),
        "unmapped": sum(1 for r in results if r["status"] == "unmapped"),
        "drift": sum(1 for r in results if r["status"] == "drift"),
        "results": results,
    }


# ── 產生 ────────────────────────────────────────────────────────

def build_manifest(
    *,
    db_path: Optional[Path],
    raw_dir: Path,
    deck_map: dict,
    deck_path: Optional[Path] = None,
) -> dict:
    runs = collect_runs(db_path)
    suites = collect_test_suites(raw_dir)
    matrix = collect_scenario_matrix()
    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "generated_at": datetime.now().astimezone().isoformat(),
        # 刻意叫「產生時的 HEAD」而不是 `git_commit`：這份證據是在**它自己被 commit
        # 之前**產生的，所以這裡永遠是父 commit。宣稱它是「本 commit」是不誠實的，
        # 而 commit 前不可能知道自己的 hash（階段 8 code review M-01）。
        "generated_at_head": _git_commit(),
        "generated_at_head_note": (
            "這是產生本證據時的 HEAD，**不是**包含本證據的那個 commit——"
            "證據在被 commit 之前產生，不可能記錄自己的 hash。"
        ),
        "source": {
            "metrics_db": rel(Path(db_path) if db_path else run_metrics.db.get_db_path()),
            "raw_log_dir": rel(raw_dir),
        },
        "runs": runs,
        "statistics": evidence_stats.aggregate_runs(runs),
        "tests": evidence_stats.summarize_tests(suites, scenario_matrix=matrix),
        "audit_ledger": collect_audit_summary(),
        # 階段 9：人工×AI 平行驗證。**依模式分組、刻意不給合計**——歷史回溯、
        # 模擬演練、真實事件平行驗證是三種強度不同的證據，合併呈現就是灌水。
        "parallel_validation": collect_parallel_validation(db_path),
        "raw_logs": collect_raw_logs(raw_dir, db_path),
        "disclaimers": [
            "本檔由 backend/scripts/evidence_manifest.py 產生，請勿手動編輯。",
            "統計一律依 run_kind 分組：正式實戰、模擬演練、歷史回溯是三種不同的東西，"
            "刻意不提供合計。",
            "測試 skipped 自成一桶，不計入 passed；缺席的輸入列在 tests.absent，"
            "不以 0 通過充數。",
            "失敗注入情境矩陣的格數不等於通過數，另計於 tests.scenario_matrix。",
            "raw_logs 的檔案本身不進版控，只保留路徑與 SHA-256 供複驗。",
        ],
    }
    deck_figures: dict = build_deck_figures(manifest, deck_map)
    manifest["deck_figures"] = deck_figures
    # 簡報有沒有真的被比對過，要寫進證據本身。
    # 成果展簡報**不在版控內**（會議文件不進 git），所以 CI 上這個檔根本不存在——
    # 若只讓 `check_deck_html` 回一句 `deck_missing` 就當作沒事，CI 會安靜地綠燈，
    # 而「沒比對」與「比對通過」在報表上長得一模一樣。那正是這支工具存在的理由。
    deck_figures["verification"] = (
        check_deck_html(deck_path, deck_figures)
        if deck_path is not None
        else {"status": "deck_not_configured", "checked": 0}
    )
    return manifest


def write_outputs(out_dir: Path, manifest: dict) -> list[Path]:
    safe_out_dir = explicit_output_dir(out_dir, label="manifest output directory")
    safe_out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = safe_child(safe_out_dir, MANIFEST_NAME, label="manifest filename")
    test_path = safe_child(safe_out_dir, TEST_JSON_NAME, label="test report filename")
    deck_path = safe_child(safe_out_dir, DECK_JSON_NAME, label="deck report filename")
    run_path = safe_child(safe_out_dir, RUN_CSV_NAME, label="run report filename")
    raw_path = safe_child(safe_out_dir, RAW_CSV_NAME, label="raw report filename")
    _write_json(manifest_path, manifest)
    _write_json(test_path, manifest["tests"])
    _write_json(deck_path, manifest["deck_figures"])
    _write_run_csv(run_path, manifest["runs"])
    _write_raw_csv(raw_path, manifest["raw_logs"])

    checksum_path = safe_child(safe_out_dir, CHECKSUMS_NAME, label="checksum filename")
    lines = []
    for name in CHECKSUMMED:
        target = safe_child(safe_out_dir, name, label="checksum target")
        if target.exists():
            lines.append(f"{sha256_of(target)}  {name}")
    with io.open(checksum_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")
    return [safe_child(safe_out_dir, name, label="output filename")
            for name in (*CHECKSUMMED, CHECKSUMS_NAME)]


def _write_run_csv(path: Path, runs: list[dict]) -> None:
    """一列一次產報。逐 agent 耗時攤平成 `agent_<名稱>_ms` 欄，方便直接開 Excel 看。"""
    agent_names = sorted({
        str(agent.get("agent"))
        for run in runs for agent in (run.get("agent_durations") or [])
        if isinstance(agent, dict) and agent.get("agent")
    })
    header = [*RUN_FIELDS, *(f"agent_{name}_ms" for name in agent_names)]
    # 換行一律 LF：見 validation_report.write_findings_csv 的同一段說明——
    # `csv.writer` 預設寫 CRLF，會被 `.gitattributes`（`eol=lf`）存成 LF，
    # 於是 checkout 出來的位元組與 checksums.txt 對不上，`--check` 在 CI 上必紅。
    with io.open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        for run in runs:
            durations = {
                str(agent.get("agent")): agent.get("durationMs")
                for agent in (run.get("agent_durations") or [])
                if isinstance(agent, dict)
            }
            writer.writerow(
                [run.get(field) for field in RUN_FIELDS]
                + [durations.get(name) for name in agent_names]
            )


def _write_raw_csv(path: Path, entries: list[dict]) -> None:
    header = ("path", "bytes", "sha256", "modified_at", "committed")
    with io.open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        for entry in entries:
            writer.writerow([entry.get(field) for field in header])


# ── 檢查 ────────────────────────────────────────────────────────

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _check_checksums(out_dir: Path) -> list[str]:
    """驗 `checksums.txt`：名稱集合恰等於 `CHECKSUMMED`、每個恰一筆、內容相符。"""
    safe_out_dir = explicit_output_dir(out_dir, label="manifest output directory")
    checksum_path = safe_child(safe_out_dir, CHECKSUMS_NAME, label="checksum filename")
    if not checksum_path.exists():
        return [f"找不到 {CHECKSUMS_NAME}"]

    problems: list[str] = []
    listed: dict[str, str] = {}
    for line in checksum_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        expected, _, name = line.partition("  ")
        name = name.strip()
        expected = expected.strip()
        if not name or not _SHA256_RE.match(expected):
            problems.append(f"checksums 格式不合法：{line.strip()!r}")
            continue
        if name in listed:
            problems.append(f"checksums 有重複項目：{name}")
            continue
        listed[name] = expected

    missing = sorted(set(CHECKSUMMED) - set(listed))
    extra = sorted(set(listed) - set(CHECKSUMMED))
    if missing:
        problems.append(
            "checksums 缺少必要產物（清單本身被動過，或產物被刪）："
            + "、".join(missing)
        )
    if extra:
        problems.append("checksums 有非預期項目：" + "、".join(extra))

    for name, expected in listed.items():
        try:
            target = safe_child(safe_out_dir, name, label="checksum target")
        except ValueError:
            problems.append(f"checksums 檔名不合法：{name}")
            continue
        if not target.exists():
            problems.append(f"checksums 列出的檔案不存在：{name}")
        elif sha256_of(target) != expected:
            problems.append(f"檔案內容與 checksums 不符（疑似手改）：{name}")
    return problems


def _check_parallel_validation(manifest: dict) -> list[str]:
    """驗平行驗證區塊的自洽性：模式合法、標籤未被手改、分組計數與列出的 run 相符。

    這裡刻意檢查 `mode_label`：本階段最容易發生的造假不是改數字，是把
    「歷史回溯驗證」四個字改成「真實事件平行驗證」。標籤只有一個合法來源
    （`parallel_validation.MODE_LABELS`），改了就對不上。
    """
    section = manifest.get("parallel_validation")
    if not isinstance(section, dict):
        return ["manifest 缺少 parallel_validation 區塊"]
    if section.get("status") == "unavailable":
        return []  # 讀不到已經寫在 manifest 上，不再重複報成錯

    problems: list[str] = []
    runs = section.get("runs") or []
    counted: dict[str, int] = {}
    for run in runs:
        mode = run.get("mode")
        if mode not in parallel_validation.MODES:
            problems.append(
                f"平行驗證 {run.get('validation_run_id')} 的模式不合法：{mode!r}"
            )
            continue
        expected_label = parallel_validation.MODE_LABELS[mode]
        if run.get("mode_label") != expected_label:
            problems.append(
                f"平行驗證 {run.get('validation_run_id')} 的模式標籤被改過："
                f"{run.get('mode_label')!r} ≠ {expected_label!r}"
            )
        counted[mode] = counted.get(mode, 0) + 1
    for bucket in section.get("by_mode") or []:
        mode = bucket.get("mode")
        if bucket.get("run_count") != counted.get(mode, 0):
            problems.append(
                f"平行驗證統計對不上：{mode} 的 run_count "
                f"{bucket.get('run_count')} ≠ 實際列出的 {counted.get(mode, 0)}"
            )
    return problems


def _strip_volatile(payload: Any) -> Any:
    if isinstance(payload, dict):
        return {
            key: _strip_volatile(value)
            for key, value in payload.items()
            if key not in VOLATILE_KEYS
        }
    if isinstance(payload, list):
        return [_strip_volatile(item) for item in payload]
    return payload


def check_manifest(
    out_dir: Path, deck_map: dict, deck_path: Optional[Path],
    *, require_deck: bool = False, notes: Optional[list[str]] = None,
) -> list[str]:
    """回傳問題清單（空 list = 通過）。**完全不碰活資料**，所以在 CI 上是決定性的。

    `notes` 收「不算失敗、但一定要說出口」的事——最典型的就是簡報不在版控內、
    這次根本沒比對到。`require_deck=True` 會把那些事升級成失敗（本機有簡報時可用）。
    """
    problems: list[str] = []
    notes = notes if notes is not None else []
    safe_out_dir = explicit_output_dir(out_dir, label="manifest output directory")
    manifest_path = safe_child(safe_out_dir, MANIFEST_NAME, label="manifest filename")
    if not manifest_path.exists():
        return [f"找不到 {manifest_path}；請先執行 evidence_manifest.py 產生。"]
    manifest = _read_json(manifest_path)

    # ① 統計必須能從 manifest 自己內嵌的原始列重算出來
    recomputed = evidence_stats.aggregate_runs(manifest.get("runs") or [])
    if _strip_volatile(recomputed) != _strip_volatile(manifest.get("statistics")):
        problems.append(
            "statistics 與 runs 對不上：有人手改了統計數字，或 runs 被改過。"
            "請重跑 evidence_manifest.py。"
        )

    # ② 測試四桶必須加得回總數
    totals = ((manifest.get("tests") or {}).get("totals") or {})
    bucket_sum = sum(int(totals.get(bucket) or 0) for bucket in evidence_stats.TEST_BUCKETS)
    if bucket_sum != int(totals.get("total") or 0):
        problems.append(
            f"測試統計對不上：四桶合計 {bucket_sum} ≠ total {totals.get('total')}"
        )

    # ②-2 平行驗證的分組統計必須與它自己列出的 run 對得上（階段 9）。
    #     這一段**只看 manifest 自己的內容**，所以在 CI 上仍然是決定性的。
    problems.extend(_check_parallel_validation(manifest))

    # ③ checksums.txt：不只要「列出的都對」，還要**恰好列出全部**。
    #
    #    只驗「仍列在檔內」的項目是可以繞過的：把 run_summary.csv 連同它在
    #    checksums 裡的那一行一起刪掉，檢查照樣回綠燈，產物就這樣消失了
    #    （階段 8 code review H-04 實測）。清單本身也是要被驗的東西。
    problems.extend(_check_checksums(safe_out_dir))

    # ④ 簡報數字
    figures = manifest.get("deck_figures") or {}
    rebuilt = build_deck_figures(manifest, deck_map)
    if _strip_volatile(rebuilt["figures"]) != _strip_volatile(figures.get("figures") or {}):
        problems.append("deck_figures 與 manifest 對不上：請重跑 evidence_manifest.py。")
    unresolved = [
        name for name, figure in (figures.get("figures") or {}).items()
        if figure.get("status") == "unresolved"
    ]
    if unresolved:
        problems.append(
            "以下簡報數字在 manifest 找不到對應路徑（對照表寫錯或欄位改名）："
            + "、".join(sorted(unresolved))
        )
    deck_result: dict = (
        check_deck_html(deck_path, figures) if deck_path is not None
        else {"status": "deck_not_configured", "checked": 0}
    )
    drifted: list = [
        item for item in (deck_result.get("results") or [])
        if isinstance(item, dict) and item.get("status") == "drift"
    ]
    if drifted:
        problems.append(
            f"簡報 HTML 有 {len(drifted)} 個數字與 manifest 不一致："
            + "、".join(
                f"{r['figure']}（簡報 {r['deck_value']} ≠ manifest {r['manifest_value']}）"
                for r in drifted
            )
        )
    # 「沒比對到」不等於「比對通過」。簡報不在版控內時 CI 拿不到檔案，這件事必須
    # 每次都被說出來，而不是變成一個安靜的綠燈。
    unverified = None
    if deck_result["status"] == "deck_missing":
        unverified = (
            f"簡報檔不在此環境（{deck_result['deck']}）——本次**未比對**簡報數字。"
            "成果展簡報不進版控，CI 上一律如此。"
        )
    elif deck_result["status"] == "deck_untracked":
        unverified = (
            f"簡報檔沒有進版控（{deck_result['deck']}）——本次**未比對**簡報數字。"
            "未追蹤的檔在別台機器上不存在，納入比對會讓同一個 checkout 得到不同結論。"
        )
    elif deck_result["status"] == "deck_not_configured":
        unverified = "對照表未指定簡報檔——本次**未比對**簡報數字。"
    elif deck_result.get("unmapped"):
        unverified = (
            f"簡報有 {deck_result['unmapped']} 個數字尚未加上 data-figure 標記——"
            "這幾個**比不了**，不是通過。"
        )
    if unverified:
        (problems if require_deck else notes).append(unverified)
    return problems


# ── CLI ────────────────────────────────────────────────────────

def load_deck_map(path: Path) -> dict:
    if not path.exists():
        return {"deck": None, "figures": {}}
    return _read_json(path)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="產生／檢查成效與測試證據 manifest")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    parser.add_argument("--db", type=Path, default=None, help="量測 sqlite（預設同帳本）")
    parser.add_argument("--deck-map", type=Path, default=DEFAULT_DECK_MAP)
    parser.add_argument(
        "--deck", type=Path, default=None,
        help="要比對數字的簡報 HTML；未給時取對照表裡的 deck 欄",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="只檢查既有產物是否自洽且與簡報一致（不讀活資料；CI 用）",
    )
    parser.add_argument(
        "--require-deck", action="store_true",
        help="把「沒比對到簡報」升級成失敗（本機簡報在手時可用；CI 上簡報不在版控內故預設關）",
    )
    args = parser.parse_args(argv)

    deck_map = load_deck_map(args.deck_map)
    deck_path = args.deck
    if deck_path is None and deck_map.get("deck"):
        deck_path = ROOT / str(deck_map["deck"])

    if args.check:
        notes: list[str] = []
        problems = check_manifest(
            args.out, deck_map, deck_path,
            require_deck=args.require_deck, notes=notes,
        )
        for note in notes:
            print(f"⚠ 未驗證：{note}", file=sys.stderr)
        if problems:
            print("證據 manifest 檢查未通過：", file=sys.stderr)
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
            return 1
        # 措辭刻意不寫「簡報數字一致」——沒比對到的時候那句話是假的。
        print(f"OK：{rel(args.out)} 自洽（統計可由內嵌原始列重算、checksums 相符）。")
        return 0

    manifest = build_manifest(
        db_path=args.db, raw_dir=args.raw_dir, deck_map=deck_map, deck_path=deck_path,
    )
    written = write_outputs(args.out, manifest)
    print(f"已產出 {rel(args.out)}／")
    for path in written:
        if path.exists():
            print(f"  - {path.name}")
    tests = manifest["tests"]
    if tests["absent"]:
        print(
            "⚠ 以下測試輸入缺席，已標為 absent（**不是 0 通過**）："
            + "、".join(item["name"] for item in tests["absent"]),
            file=sys.stderr,
        )
    verification = manifest["deck_figures"]["verification"]
    if verification.get("unmapped"):
        print(
            f"⚠ 簡報 {verification.get('deck')} 有 {verification['unmapped']} 個數字"
            "尚未加上 data-figure 標記，本工具無法比對（不是通過，是比不了）。",
            file=sys.stderr,
        )
    elif verification["status"] != "checked":
        print(f"⚠ 本次未比對簡報數字（{verification['status']}）。", file=sys.stderr)
        if verification["status"] == "deck_untracked":
            print(
                "  簡報未進版控，比對結果無法在別台機器重現，故不納入。"
                "要讓簡報數字真正受 manifest 約束，需把可驗證的簡報納入版控或 CI artifact。",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
