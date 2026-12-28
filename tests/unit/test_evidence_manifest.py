"""證據輸出工具的單元測試（階段 8）。

守的是三件事：

1. **產物自洽**：manifest 內嵌的原始列重算得回它宣稱的統計；checksums 與檔案相符。
2. **`--check` 抓得到手改**：改一個數字就要紅燈，否則這道關卡等於不存在。
3. **缺席不等於 0**：測試輸入檔不在時標 `absent`，不得讓通過數看起來仍然完整。
"""
from __future__ import annotations

import contextlib
import csv
import io
import json

import pytest

from backend.scripts import evidence_manifest as em
from backend.services import run_metrics


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("EOC_RUN_METRICS", "on")
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    db_path = tmp_path / "eoc.sqlite"
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    out_dir = tmp_path / "out"
    return {"db": db_path, "raw": raw_dir, "out": out_dir}


DECK_MAP = {
    "deck": None,
    "figures": {
        "live_production_count": {
            "label": "正式實戰產報次數",
            "manifest_path": "statistics.by_run_kind.live.production_count",
        },
        "tests_passed": {
            "label": "測試通過數",
            "manifest_path": "tests.totals.passed",
        },
    },
}

JUNIT = (
    '<testsuite name="pytest" errors="0" failures="0" skipped="3" tests="20"/>'
)


@contextlib.contextmanager
def _pretend_tracked():
    """讓 tmp 目錄裡的簡報暫時「算是進版控」，好測到真正的比對邏輯。

    正式行為是「未追蹤的簡報一律不比對」（M-02），但那條規則本身另有測試；
    這裡要測的是比對邏輯，不能被那條規則擋在門外。
    """
    original = em.is_git_tracked
    em.is_git_tracked = lambda _path: True
    try:
        yield
    finally:
        em.is_git_tracked = original


def _seed_runs(db_path):
    run_metrics.start_run(
        "EV-1", run_kind="live", event="測試颱風", report_seq=1,
        collection_started_at="2026-09-01T10:00:00+08:00", db_path=db_path,
    )
    run_metrics.finish_draft(
        "EV-1",
        draft_completed_at="2026-09-01T10:01:00+08:00",
        collection_started_at="2026-09-01T10:00:00+08:00",
        stopped_at="complete",
        degradations=[{"item": "rainfall", "status": "fallback_used"}],
        rule_blocks=[{"stage": "A3", "blocked": True, "violation_count": 1}],
        ai_hints=[{"ai_quality_status": "SCORED", "verdict": "PASS"}],
        agents=[{"agent": "A5", "duration_ms": 4200, "status": "done"}],
        db_path=db_path,
    )
    run_metrics.start_run("EV-2", run_kind="drill", db_path=db_path)


def _build(workspace, deck_map=DECK_MAP):
    return em.build_manifest(
        db_path=workspace["db"], raw_dir=workspace["raw"], deck_map=deck_map
    )


def test_manifest_embeds_the_rows_it_summarised(workspace):
    """統計必須能從 manifest 自己內嵌的原始列重算——這就是「可重現」的定義。"""
    _seed_runs(workspace["db"])
    manifest = _build(workspace)

    assert {run["run_id"] for run in manifest["runs"]} == {"EV-1", "EV-2"}
    live = manifest["statistics"]["by_run_kind"]["live"]
    assert live["production_count"] == 1
    assert live["draft_duration_ms"]["median"] == 60000
    assert manifest["statistics"]["by_run_kind"]["drill"]["production_count"] == 1


def test_absent_test_inputs_are_named_not_counted_as_zero(workspace):
    manifest = _build(workspace)
    absent = {item["name"] for item in manifest["tests"]["absent"]}
    assert {"pytest-unit", "jest"} <= absent
    assert manifest["tests"]["totals"]["total"] == 0
    assert manifest["tests"]["complete"] is False


def test_present_suite_keeps_skipped_out_of_passed(workspace):
    (workspace["raw"] / "pytest-unit.xml").write_text(JUNIT, encoding="utf-8")
    manifest = _build(workspace)
    suite = next(s for s in manifest["tests"]["suites"] if s["name"] == "pytest-unit")
    assert (suite["passed"], suite["skipped"], suite["total"]) == (17, 3, 20)
    assert manifest["tests"]["totals"]["passed"] == 17


def test_raw_logs_carry_a_fingerprint_even_though_files_stay_out_of_git(workspace):
    (workspace["raw"] / "pytest-unit.xml").write_text(JUNIT, encoding="utf-8")
    manifest = _build(workspace)
    entry = next(e for e in manifest["raw_logs"] if e["path"].endswith("pytest-unit.xml"))
    assert len(entry["sha256"]) == 64
    assert entry["bytes"] > 0
    assert entry["committed"] is False


def test_deck_figures_resolve_from_the_manifest(workspace):
    _seed_runs(workspace["db"])
    manifest = _build(workspace)
    figures = manifest["deck_figures"]["figures"]
    assert figures["live_production_count"]["value"] == 1
    assert figures["live_production_count"]["status"] == "ok"


def test_unknown_figure_path_is_unresolved_not_zero(workspace):
    """對照表寫錯路徑時要說「找不到」。填 0 沒有人會發現。"""
    bad_map = {"deck": None, "figures": {"nope": {"manifest_path": "does.not.exist"}}}
    manifest = _build(workspace, deck_map=bad_map)
    assert manifest["deck_figures"]["figures"]["nope"]["status"] == "unresolved"
    assert manifest["deck_figures"]["figures"]["nope"]["value"] is None


# ── 產物與 --check ───────────────────────────────────────────────

def test_write_outputs_produces_every_artifact_with_matching_checksums(workspace):
    _seed_runs(workspace["db"])
    manifest = _build(workspace)
    em.write_outputs(workspace["out"], manifest)

    for name in (em.MANIFEST_NAME, em.RUN_CSV_NAME, em.TEST_JSON_NAME,
                 em.RAW_CSV_NAME, em.DECK_JSON_NAME, em.CHECKSUMS_NAME):
        assert (workspace["out"] / name).exists(), f"缺少 {name}"

    for line in (workspace["out"] / em.CHECKSUMS_NAME).read_text(encoding="utf-8").splitlines():
        expected, _, name = line.partition("  ")
        assert em.sha256_of(workspace["out"] / name.strip()) == expected.strip()
    # checksums 不含自己——把自己的雜湊寫進自己裡面無法收斂
    assert em.CHECKSUMS_NAME not in (workspace["out"] / em.CHECKSUMS_NAME).read_text(
        encoding="utf-8"
    )


def test_run_summary_csv_has_one_row_per_run_with_agent_columns(workspace):
    _seed_runs(workspace["db"])
    em.write_outputs(workspace["out"], _build(workspace))

    with io.open(workspace["out"] / em.RUN_CSV_NAME, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert {row["run_id"] for row in rows} == {"EV-1", "EV-2"}
    assert "agent_A5_ms" in rows[0]
    ev1 = next(row for row in rows if row["run_id"] == "EV-1")
    assert ev1["agent_A5_ms"] == "4200"
    assert ev1["run_kind"] == "live"


def test_check_passes_on_freshly_written_outputs(workspace):
    _seed_runs(workspace["db"])
    em.write_outputs(workspace["out"], _build(workspace))
    assert em.check_manifest(workspace["out"], DECK_MAP, None) == []


def test_check_detects_a_hand_edited_statistic(workspace):
    """有人把統計數字改大——這是本階段最想防的事，必須紅燈。"""
    _seed_runs(workspace["db"])
    em.write_outputs(workspace["out"], _build(workspace))

    path = workspace["out"] / em.MANIFEST_NAME
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["statistics"]["by_run_kind"]["live"]["production_count"] = 999
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    problems = em.check_manifest(workspace["out"], DECK_MAP, None)
    assert any("statistics 與 runs 對不上" in problem for problem in problems)


def test_check_detects_a_hand_edited_csv(workspace):
    _seed_runs(workspace["db"])
    em.write_outputs(workspace["out"], _build(workspace))
    csv_path = workspace["out"] / em.RUN_CSV_NAME
    csv_path.write_text(csv_path.read_text(encoding="utf-8-sig") + "偷加一列\n",
                        encoding="utf-8-sig")

    problems = em.check_manifest(workspace["out"], DECK_MAP, None)
    assert any("checksums 不符" in problem for problem in problems)


def test_check_reports_missing_manifest_clearly(workspace):
    problems = em.check_manifest(workspace["out"], DECK_MAP, None)
    assert len(problems) == 1
    assert "找不到" in problems[0]


def test_check_flags_a_figure_path_that_no_longer_exists(workspace):
    """欄位改名後對照表失效，必須紅燈而不是安靜地少一個數字。"""
    _seed_runs(workspace["db"])
    em.write_outputs(workspace["out"], _build(workspace, deck_map={
        "deck": None, "figures": {"gone": {"manifest_path": "statistics.nope"}},
    }))
    problems = em.check_manifest(
        workspace["out"],
        {"deck": None, "figures": {"gone": {"manifest_path": "statistics.nope"}}},
        None,
    )
    assert any("找不到對應路徑" in problem for problem in problems)


# ── 簡報 HTML 比對 ──────────────────────────────────────────────

def test_deck_without_markers_reports_unmapped_not_pass(tmp_path, workspace):
    """比不了就說比不了。找不到標記卻回綠燈，等於假裝已經連動。"""
    _seed_runs(workspace["db"])
    manifest = _build(workspace)
    deck = tmp_path / "deck.html"
    deck.write_text("<h1>成果展</h1><p>產報 3 次</p>", encoding="utf-8")

    result = em.check_deck_html(deck, manifest["deck_figures"], require_tracked=False)
    assert result["unmapped"] == 2
    assert result["drift"] == 0
    assert all(r["status"] == "unmapped" for r in result["results"])


def test_deck_with_matching_marker_passes(tmp_path, workspace):
    _seed_runs(workspace["db"])
    manifest = _build(workspace)
    deck = tmp_path / "deck.html"
    deck.write_text(
        '<p>正式產報 <span data-figure="live_production_count">1</span> 次</p>',
        encoding="utf-8",
    )
    result = em.check_deck_html(deck, manifest["deck_figures"], require_tracked=False)
    hit = next(r for r in result["results"] if r["figure"] == "live_production_count")
    assert hit["status"] == "ok"


def test_deck_drift_is_detected(tmp_path, workspace):
    _seed_runs(workspace["db"])
    manifest = _build(workspace)
    deck = tmp_path / "deck.html"
    deck.write_text(
        '<p>正式產報 <span data-figure="live_production_count">42</span> 次</p>',
        encoding="utf-8",
    )
    result = em.check_deck_html(deck, manifest["deck_figures"], require_tracked=False)
    hit = next(r for r in result["results"] if r["figure"] == "live_production_count")
    assert hit["status"] == "drift"
    assert (hit["deck_value"], hit["manifest_value"]) == ("42", "1")

    em.write_outputs(workspace["out"], manifest)
    # 假裝這份簡報有進版控，好走到真正的比對邏輯（未追蹤的檔會被刻意跳過）。
    with _pretend_tracked():
        problems = em.check_manifest(workspace["out"], DECK_MAP, deck)
    assert any("與 manifest 不一致" in problem for problem in problems)


def test_missing_deck_file_is_reported(tmp_path, workspace):
    manifest = _build(workspace)
    result = em.check_deck_html(tmp_path / "nope.html", manifest["deck_figures"], require_tracked=False)
    assert result["status"] == "deck_missing"


# ── CLI ────────────────────────────────────────────────────────

def test_cli_generate_then_check_round_trip(workspace, tmp_path, capsys):
    _seed_runs(workspace["db"])
    deck_map_path = tmp_path / "map.json"
    deck_map_path.write_text(json.dumps(DECK_MAP, ensure_ascii=False), encoding="utf-8")
    args = [
        "--out", str(workspace["out"]),
        "--raw-dir", str(workspace["raw"]),
        "--db", str(workspace["db"]),
        "--deck-map", str(deck_map_path),
    ]
    assert em.main(args) == 0
    assert em.main([*args, "--check"]) == 0


def test_cli_check_returns_nonzero_on_drift(workspace, tmp_path):
    _seed_runs(workspace["db"])
    deck_map_path = tmp_path / "map.json"
    deck_map_path.write_text(json.dumps(DECK_MAP, ensure_ascii=False), encoding="utf-8")
    args = [
        "--out", str(workspace["out"]),
        "--raw-dir", str(workspace["raw"]),
        "--db", str(workspace["db"]),
        "--deck-map", str(deck_map_path),
    ]
    assert em.main(args) == 0

    path = workspace["out"] / em.MANIFEST_NAME
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["tests"]["totals"]["passed"] = 12345
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    assert em.main([*args, "--check"]) == 1


# ── 「沒比對到」不得看起來像「比對通過」 ─────────────────────────

def test_manifest_records_that_an_untracked_deck_was_not_verified(tmp_path, workspace):
    """未進版控的簡報不納入比對，而且證據本身要說出這件事。

    `--check` 必須是決定性的：某台機器上剛好有那個檔、別台沒有，不能得到不同結論
    （階段 8 code review M-02）。
    """
    deck = tmp_path / "deck.html"
    deck.write_text("<p>沒有標記</p>", encoding="utf-8")
    manifest = em.build_manifest(
        db_path=workspace["db"], raw_dir=workspace["raw"],
        deck_map=DECK_MAP, deck_path=deck,
    )
    verification = manifest["deck_figures"]["verification"]
    assert verification["status"] == "deck_untracked"
    assert verification["checked"] == 0


def test_manifest_marks_deck_as_not_configured_when_none_given(workspace):
    manifest = _build(workspace)
    assert manifest["deck_figures"]["verification"]["status"] == "deck_not_configured"


def test_missing_deck_is_reported_as_a_note_not_a_silent_pass(tmp_path, workspace):
    """成果展簡報不進版控，CI 上檔案根本不存在。

    這種情況不能讓 `--check` 安靜綠燈——「沒比對」與「比對通過」必須分得出來。
    """
    _seed_runs(workspace["db"])
    em.write_outputs(workspace["out"], _build(workspace))

    notes: list[str] = []
    problems = em.check_manifest(
        workspace["out"], DECK_MAP, tmp_path / "not-in-repo.html", notes=notes
    )
    assert problems == []                       # 不擋 CI
    assert any("未比對" in note for note in notes)  # 但一定說出口


def test_require_deck_turns_an_unverified_deck_into_a_failure(tmp_path, workspace):
    _seed_runs(workspace["db"])
    em.write_outputs(workspace["out"], _build(workspace))
    problems = em.check_manifest(
        workspace["out"], DECK_MAP, tmp_path / "not-in-repo.html", require_deck=True
    )
    assert any("未比對" in problem for problem in problems)


def test_unmapped_figures_are_reported_as_cannot_compare(tmp_path, workspace):
    _seed_runs(workspace["db"])
    em.write_outputs(workspace["out"], _build(workspace))
    deck = tmp_path / "deck.html"
    deck.write_text("<p>產報 1 次</p>", encoding="utf-8")

    notes: list[str] = []
    with _pretend_tracked():
        problems = em.check_manifest(workspace["out"], DECK_MAP, deck, notes=notes)
    assert problems == []
    assert any("比不了" in note for note in notes)


def test_untracked_deck_is_never_reported_as_verified(tmp_path, workspace):
    """未追蹤的簡報就算數字剛好對，也不得算成「已比對」。"""
    _seed_runs(workspace["db"])
    em.write_outputs(workspace["out"], _build(workspace))
    deck = tmp_path / "deck.html"
    deck.write_text(
        '<span data-figure="live_production_count">1</span>', encoding="utf-8",
    )
    notes: list[str] = []
    problems = em.check_manifest(workspace["out"], DECK_MAP, deck, notes=notes)
    assert problems == []
    assert any("沒有進版控" in note for note in notes)


# ── H-04：checksums 清單本身也要被驗 ─────────────────────────────

def test_deleting_a_product_and_its_checksum_line_is_still_caught(workspace):
    """把產物連同它在 checksums 裡的那一行一起刪掉，仍然必須紅燈。

    只驗「仍列在檔內」的項目是可以繞過的：清單本身也是要被驗的東西
    （階段 8 code review H-04 實測——刪掉後 `check_manifest` 回 `[]`）。
    """
    _seed_runs(workspace["db"])
    em.write_outputs(workspace["out"], _build(workspace))

    (workspace["out"] / em.RUN_CSV_NAME).unlink()
    checksum_path = workspace["out"] / em.CHECKSUMS_NAME
    kept = [
        line for line in checksum_path.read_text(encoding="utf-8").splitlines()
        if em.RUN_CSV_NAME not in line
    ]
    checksum_path.write_text("\n".join(kept) + "\n", encoding="utf-8")

    problems = em.check_manifest(workspace["out"], DECK_MAP, None)
    assert any("缺少必要產物" in problem for problem in problems)


def test_extra_checksum_entry_is_rejected(workspace):
    _seed_runs(workspace["db"])
    em.write_outputs(workspace["out"], _build(workspace))
    checksum_path = workspace["out"] / em.CHECKSUMS_NAME
    checksum_path.write_text(
        checksum_path.read_text(encoding="utf-8") + f"{'0' * 64}  intruder.json\n",
        encoding="utf-8",
    )
    problems = em.check_manifest(workspace["out"], DECK_MAP, None)
    assert any("非預期項目" in problem for problem in problems)


def test_malformed_checksum_line_is_rejected(workspace):
    _seed_runs(workspace["db"])
    em.write_outputs(workspace["out"], _build(workspace))
    checksum_path = workspace["out"] / em.CHECKSUMS_NAME
    checksum_path.write_text("not-a-hash  evidence_manifest.json\n", encoding="utf-8")
    problems = em.check_manifest(workspace["out"], DECK_MAP, None)
    assert any("格式不合法" in problem for problem in problems)


def test_manifest_labels_the_commit_honestly(workspace):
    """證據在被 commit 之前產生，不可能記錄自己的 hash——欄位名要說實話。"""
    manifest = _build(workspace)
    assert "git_commit" not in manifest
    assert "generated_at_head" in manifest
    assert "不是" in manifest["generated_at_head_note"]


def test_generated_csv_artifacts_use_lf(tmp_path):
    """階段 8 的 CSV 產物同樣不得含 CRLF（見 validation_report 的同名測試）。

    `.gitattributes` 是 `* text=auto eol=lf`：CRLF 會被存成 LF，
    checkout 出來的位元組與 `checksums.txt` 對不上，`--check` 在 CI 上必紅。
    """
    import backend.scripts.evidence_manifest as em

    em._write_run_csv(tmp_path / "run_summary.csv", [])
    em._write_raw_csv(tmp_path / "raw_logs.csv", [])
    for name in ("run_summary.csv", "raw_logs.csv"):
        assert b"\r\n" not in (tmp_path / name).read_bytes(), f"{name} 含 CRLF"
