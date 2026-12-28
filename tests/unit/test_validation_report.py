"""比較報告產出（`backend/services/validation_report.py`）單元測試。

這裡測的三件事，全部是「產物本身會不會說謊或漏東西」：

- **H-09**：產物會進版控。承辦人姓名、開發機絕對路徑不得跟著進去。
- **H-10**：`check` 是這份產物「可重複驗證」的唯一保證。只比列數的話，
  改一個對外會被引用的數字再更新 checksum 就能過關。
- **H-01**：跨驗證摘要必須走與單份報告相同的模式守門，否則守門只鎖了一扇門。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path

import pytest

from backend.services import parallel_validation as pv
from backend.services import validation_report as vr


@pytest.fixture()
def db_path(tmp_path):
    return tmp_path / "validation.sqlite"


BASELINE = """# 處置報告(第一報-18時)

## 壹、災情簡要

### 上班、上課情形
人事處：蘭嶼鄉停止上班。
### 人員傷亡情形：無

## 參、災害基本資料

### 風速

| 地區 | 平均風力或陣風（級） |
|---|---|
| 長濱漁港 | 平均風7級 |
"""

CANDIDATE = """# 處置報告(第一報-18時)

## 壹、災情簡要

### 上班、上課情形
人事處：蘭嶼鄉、綠島鄉停止上班。

## 參、災害基本資料

### 風速

| 地區 | 平均風力或陣風（級） |
|---|---|
| 長濱漁港 | 平均風7級 |
| 綠島鄉 | 平均風5級 |
"""

AUTHOR_NAME = "陳美玲"
#: 人工版常常放在承辦人自己的桌面上——路徑本身就帶著姓名。
OUTSIDE_PATH = "C:/Users/chen.meiling/Desktop/康芮第11報_人工版.md"


def _run_with_two_versions(db_path, run_id="VAL-REPORT-1"):
    pv.create_run(
        run_id,
        mode=pv.MODE_HISTORICAL_REPLAY,
        event_key="測試事件",
        report_seq=1,
        data_cutoff="2026-07-10T18:00:00+08:00",
        cutoff_source="test",
        notes=f"承辦 {AUTHOR_NAME} 備註",
        db_path=db_path,
    )
    baseline = pv.register_version(
        run_id, side=pv.SIDE_MANUAL, variant="handwritten", content=BASELINE,
        author_kind=pv.AUTHOR_HUMAN, author=AUTHOR_NAME,
        started_at="2026-07-10T18:00:00+08:00",
        completed_at="2026-07-10T20:00:00+08:00",
        source_ref=OUTSIDE_PATH,
        event_key="測試事件", report_seq=1, db_path=db_path,
    )
    candidate = pv.register_version(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        author_kind=pv.AUTHOR_SYSTEM,
        started_at="2026-07-10T18:00:00+08:00",
        completed_at="2026-07-10T18:00:20+08:00",
        run_id="BOARD-測試事件-01",
        event_key="測試事件", report_seq=1, db_path=db_path,
    )
    pv.run_comparison(
        run_id, baseline_version_id=baseline, candidate_version_id=candidate,
        db_path=db_path,
    )
    pv.record_intervention(
        run_id, intervention_type="correction",
        reason=f"{AUTHOR_NAME} 回頭訂正陸章", actor=AUTHOR_NAME,
        target="陸、災情統計", db_path=db_path,
    )
    return run_id


# ── H-09：進版控的產物不得帶出姓名與本機路徑 ────────────────────


def test_manifest_does_not_leak_operator_name(db_path, tmp_path):
    run_id = _run_with_two_versions(db_path)
    written = vr.write_report(run_id, out_root=tmp_path / "out", db_path=db_path)

    for name in written["files"]:
        text = (Path(written["out_dir"]) / name).read_text(encoding="utf-8-sig")
        assert AUTHOR_NAME not in text, f"{name} 帶出了承辦人姓名"


def test_manifest_replaces_names_with_stable_pseudonyms(db_path, tmp_path):
    run_id = _run_with_two_versions(db_path)
    vr.write_report(run_id, out_root=tmp_path / "out", db_path=db_path)
    manifest = json.loads(
        (tmp_path / "out" / run_id / vr.MANIFEST_NAME).read_text(encoding="utf-8")
    )
    manual = next(v for v in manifest["versions"] if v["side"] == pv.SIDE_MANUAL)

    assert manual["author"] == vr.identity_token(AUTHOR_NAME)
    assert manual["author"].startswith("#")
    # 同一個人在不同欄位要得到同一個化名，否則跨紀錄比對不了。
    assert manifest["interventions"][0]["actor"] == manual["author"]


def test_manifest_does_not_leak_absolute_local_paths(db_path, tmp_path):
    run_id = _run_with_two_versions(db_path)
    written = vr.write_report(run_id, out_root=tmp_path / "out", db_path=db_path)

    for name in written["files"]:
        text = (Path(written["out_dir"]) / name).read_text(encoding="utf-8-sig")
        assert "C:/Users" not in text
        assert "chen.meiling" not in text
        assert "Desktop" not in text


def test_public_row_only_emits_allowlisted_fields():
    """allowlist：沒列在清單上的欄位不會被輸出，新欄位必須主動決定分類。"""
    row = {"version_id": "V1", "author": AUTHOR_NAME, "content": "報告原文不得外流"}
    out = vr.public_row(row, vr._VERSION_PUBLIC_FIELDS)

    assert "content" not in out
    assert out["author"] == vr.identity_token(AUTHOR_NAME)


def test_identity_token_keeps_empty_values_empty():
    """空值維持空值——不要憑空生出一個「有人」。"""
    assert vr.identity_token(None) is None
    assert vr.identity_token("") == ""


def test_rel_hashes_paths_outside_the_repo():
    outside = vr._rel(Path(OUTSIDE_PATH))
    assert outside.startswith("outside-repo:sha256:")
    inside = vr._rel(vr.ROOT / "docs" / "evidence")
    assert inside == "docs/evidence"
    # repo 內的敏感目錄輸出相對路徑即可——那不是本機路徑，換一台機器一樣是它。
    assert vr._rel(vr.ROOT / "歷年處置報告_依事件" / "康芮" / "seq_11.md") == (
        "歷年處置報告_依事件/康芮/seq_11.md"
    )


# ── H-10：check 必須從 CSV 重算，不能只比列數 ───────────────────


def _rewrite_checksums(out_dir: Path) -> None:
    """竄改者會做的事：改完內容順手把 checksum 更新掉。"""
    lines = []
    for name in vr.CHECKSUMMED:
        digest = hashlib.sha256((out_dir / name).read_bytes()).hexdigest()
        lines.append(f"{digest}  {name}")
    (out_dir / vr.CHECKSUMS_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_check_report_passes_on_untouched_output(db_path, tmp_path):
    run_id = _run_with_two_versions(db_path)
    written = vr.write_report(run_id, out_root=tmp_path / "out", db_path=db_path)
    assert vr.check_report(Path(written["out_dir"])) == []


def test_check_report_catches_edited_count_with_refreshed_checksum(db_path, tmp_path):
    """改一個對外會被引用的數字、再更新 checksum——舊版的 check 會放行。"""
    run_id = _run_with_two_versions(db_path)
    written = vr.write_report(run_id, out_root=tmp_path / "out", db_path=db_path)
    out_dir = Path(written["out_dir"])

    manifest_path = out_dir / vr.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    comparison = manifest["comparisons"][0]
    comparison["same_count"] = int(comparison["same_count"]) + 5
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _rewrite_checksums(out_dir)

    problems = vr.check_report(out_dir)
    assert any("相同計數不符" in problem for problem in problems)


def test_check_report_catches_edited_chapter_summary(db_path, tmp_path):
    run_id = _run_with_two_versions(db_path)
    written = vr.write_report(run_id, out_root=tmp_path / "out", db_path=db_path)
    out_dir = Path(written["out_dir"])

    manifest_path = out_dir / vr.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["comparisons"][0]["chapter_summary"][0]["total"] += 3
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _rewrite_checksums(out_dir)

    assert any("章的合計不符" in problem for problem in vr.check_report(out_dir))


def test_check_report_catches_deleted_csv_rows(db_path, tmp_path):
    """刪掉幾列逐欄判定、更新 checksum：計數會對不上。"""
    run_id = _run_with_two_versions(db_path)
    written = vr.write_report(run_id, out_root=tmp_path / "out", db_path=db_path)
    out_dir = Path(written["out_dir"])

    csv_path = out_dir / vr.FINDINGS_NAME
    with io.open(csv_path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    with io.open(csv_path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerows(rows[:-1])
    _rewrite_checksums(out_dir)

    assert vr.check_report(out_dir)


def test_check_report_catches_orphan_comparison_rows(db_path, tmp_path):
    run_id = _run_with_two_versions(db_path)
    written = vr.write_report(run_id, out_root=tmp_path / "out", db_path=db_path)
    out_dir = Path(written["out_dir"])

    csv_path = out_dir / vr.FINDINGS_NAME
    with io.open(csv_path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    forged = list(rows[1])
    forged[0] = "VAL-OTHER::cmp::deadbeef"
    rows.append(forged)
    with io.open(csv_path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerows(rows)
    _rewrite_checksums(out_dir)

    assert any("沒有的比對編號" in problem for problem in vr.check_report(out_dir))


def test_check_report_still_catches_mode_label_edit(db_path, tmp_path):
    run_id = _run_with_two_versions(db_path)
    written = vr.write_report(run_id, out_root=tmp_path / "out", db_path=db_path)
    out_dir = Path(written["out_dir"])

    manifest_path = out_dir / vr.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["mode_label"] = "真實事件平行驗證"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _rewrite_checksums(out_dir)

    assert any("模式標籤" in problem for problem in vr.check_report(out_dir))


# ── H-01：摘要必須走同一道模式守門 ─────────────────────────────


def test_summarize_all_excludes_runs_that_cannot_support_their_claim(
    db_path, tmp_path,
):
    """缺人工版的 `live_parallel`：單份報告寫不出來，摘要也不得列它。"""
    good = _run_with_two_versions(db_path, run_id="VAL-GOOD")
    pv.create_run(
        "VAL-FAKE-LIVE",
        mode=pv.MODE_LIVE_PARALLEL,
        event_key="測試事件", report_seq=1,
        data_cutoff="2026-07-10T18:00:00+08:00", cutoff_source="test",
        db_path=db_path,
    )
    ai_only = pv.register_version(
        "VAL-FAKE-LIVE", side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        author_kind=pv.AUTHOR_SYSTEM,
        started_at="2026-07-10T18:00:00+08:00",
        completed_at="2026-07-10T18:00:20+08:00",
        event_key="測試事件", report_seq=1, db_path=db_path,
    )
    other = pv.register_version(
        "VAL-FAKE-LIVE", side=pv.SIDE_AI, variant="pipeline2", content=BASELINE,
        author_kind=pv.AUTHOR_SYSTEM,
        started_at="2026-07-10T18:00:00+08:00",
        completed_at="2026-07-10T18:00:20+08:00",
        event_key="測試事件", report_seq=1, db_path=db_path,
    )
    pv.run_comparison(
        "VAL-FAKE-LIVE", baseline_version_id=ai_only, candidate_version_id=other,
        db_path=db_path,
    )

    summary = vr.summarize_all(out_root=tmp_path / "out", db_path=db_path)

    listed = {item["validation_run_id"] for item in summary["runs"]}
    assert good in listed
    assert "VAL-FAKE-LIVE" not in listed

    invalid = {item["validation_run_id"] for item in summary["invalid_runs"]}
    assert invalid == {"VAL-FAKE-LIVE"}
    assert summary["invalid_run_count"] == 1

    live_bucket = next(
        item for item in summary["by_mode"] if item["mode"] == pv.MODE_LIVE_PARALLEL
    )
    assert live_bucket["run_count"] == 0
    assert live_bucket["comparison_count"] == 0
    assert live_bucket["same_fields"] == 0


def test_summarize_all_keeps_valid_runs_and_their_counts(db_path, tmp_path):
    run_id = _run_with_two_versions(db_path)
    summary = vr.summarize_all(out_root=tmp_path / "out", db_path=db_path)

    replay = next(
        item for item in summary["by_mode"]
        if item["mode"] == pv.MODE_HISTORICAL_REPLAY
    )
    assert replay["run_count"] == 1
    assert replay["comparable_count"] == 1
    assert replay["same_fields"] > 0
    assert summary["runs"][0]["validation_run_id"] == run_id
    assert summary["invalid_runs"] == []


# ── 要求 5：卷宗要看得到固定規則攔截與 fallback ─────────────────


def test_manifest_carries_pipeline_evidence_block(db_path, tmp_path):
    run_id = _run_with_two_versions(db_path)
    vr.write_report(run_id, out_root=tmp_path / "out", db_path=db_path)
    manifest = json.loads(
        (tmp_path / "out" / run_id / vr.MANIFEST_NAME).read_text(encoding="utf-8")
    )

    evidence = manifest["pipeline_evidence"]
    assert len(evidence) == 1
    assert evidence[0]["pipeline_run_id"] == "BOARD-測試事件-01"
    # 這個測試環境沒有量測列 → 必須是「查無」，不是一堆 0。
    assert evidence[0]["status"] == pv.EVIDENCE_ABSENT

    comparison_md = (tmp_path / "out" / run_id / vr.COMPARISON_NAME).read_text(
        encoding="utf-8"
    )
    assert "固定規則攔截" in comparison_md
    assert "查無紀錄" in comparison_md


# ── 階段 10 H-06：姓名與路徑不得從任何一個產物漏出去 ──────────────


def _drill_run_with_name_inside_content(db_path, run_id="VAL-LEAK-1"):
    """人工版**內文**含承辦人姓名——真實情況：報告最後會簽名。"""
    pv.create_run(
        run_id, mode=pv.MODE_HISTORICAL_REPLAY, event_key="測試事件", report_seq=1,
        data_cutoff="2026-07-10T18:00:00+08:00", cutoff_source="test", db_path=db_path,
    )
    baseline = pv.register_version(
        run_id, side=pv.SIDE_MANUAL, variant="handwritten",
        content=BASELINE + f"\n\n填表人：{AUTHOR_NAME}\n",
        author_kind=pv.AUTHOR_HUMAN, author=AUTHOR_NAME,
        started_at="2026-07-10T18:00:00+08:00",
        completed_at="2026-07-10T20:00:00+08:00",
        event_key="測試事件", report_seq=1, db_path=db_path,
    )
    candidate = pv.register_version(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        author_kind=pv.AUTHOR_SYSTEM,
        started_at="2026-07-10T18:00:00+08:00",
        completed_at="2026-07-10T18:00:20+08:00",
        event_key="測試事件", report_seq=1, db_path=db_path,
    )
    pv.run_comparison(
        run_id, baseline_version_id=baseline, candidate_version_id=candidate,
        db_path=db_path,
    )
    return run_id


def test_name_inside_report_body_does_not_reach_any_artifact(db_path, tmp_path):
    """差異樣本與 findings.csv 直接抄報告內文——那裡也可能有姓名。"""
    run_id = _drill_run_with_name_inside_content(db_path)
    written = vr.write_report(run_id, out_root=tmp_path / "out", db_path=db_path)

    for name in written["files"]:
        text = (Path(written["out_dir"]) / name).read_text(encoding="utf-8-sig")
        assert AUTHOR_NAME not in text, f"{name} 帶出了報告內文裡的姓名"


def test_pipeline_evidence_is_recursively_scrubbed(db_path, tmp_path, monkeypatch):
    """`pipeline_evidence` 沒有逐欄 allowlist，必須整包遞迴清洗。"""
    run_id = _run_with_two_versions(db_path)

    def _fake_evidence(versions, *, db_path=None):
        return [
            {
                "version_id": "V1",
                "pipeline_run_id": "BOARD-X-01",
                "status": pv.EVIDENCE_PRESENT,
                "fallback": {
                    "status": pv.EVIDENCE_PRESENT,
                    "sources": [
                        {"reason": f"{AUTHOR_NAME} 改用 {OUTSIDE_PATH}",
                         "fallback_used": 1},
                    ],
                },
                "metrics_error": f"讀不到 {OUTSIDE_PATH}",
            }
        ]

    monkeypatch.setattr(pv, "collect_pipeline_evidence", _fake_evidence)
    written = vr.write_report(run_id, out_root=tmp_path / "out", db_path=db_path)

    for name in written["files"]:
        text = (Path(written["out_dir"]) / name).read_text(encoding="utf-8-sig")
        assert AUTHOR_NAME not in text
        assert "C:/Users" not in text
        assert "chen.meiling" not in text
    manifest = json.loads(
        (Path(written["out_dir"]) / vr.MANIFEST_NAME).read_text(encoding="utf-8")
    )
    # 計數不得被當成字串清洗掉。
    assert manifest["pipeline_evidence"][0]["fallback"]["sources"][0]["fallback_used"] == 1


def test_identity_variants_cover_role_suffixes():
    """`陳○○（承辦）` 與內文只寫 `陳○○` 必須對到同一個化名。"""
    identities = vr.collect_identities([{"author": f"{AUTHOR_NAME}（承辦）"}])
    assert vr.mask_identities(f"{AUTHOR_NAME} 回頭訂正", identities) != (
        f"{AUTHOR_NAME} 回頭訂正"
    )
    assert AUTHOR_NAME not in vr.scrub_text(f"{AUTHOR_NAME} 回頭訂正", identities)


def test_scrub_text_strips_repo_root_even_with_spaces():
    """repo 根目錄含空白，純正規表示式會切一半（留下後段目錄名）。"""
    path = (vr.ROOT / "data" / "x.tsv").as_posix()
    scrubbed = vr.scrub_text(f"見 {path} 這份", {})
    assert "data/x.tsv" in scrubbed
    assert str(vr.ROOT) not in scrubbed and vr.ROOT.as_posix() not in scrubbed
