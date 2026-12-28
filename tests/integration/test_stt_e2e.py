"""Integration tests for STT e2e runner（TODO-C1）。

STT 修正管線測試 — 對照表 32 組已存在 agent_rules.yaml，
此檔驗證 e2e 修正管線可端到端跑通並回傳合理覆蓋率。

無實際語音檔（採購未到位、語音檔涉個資未取得），採 synthetic transcript 模式驗證 —
模擬 STT 輸出文字 → apply_stt_corrections → 對照修正結果。

未來取得 Whisper / Faster-Whisper 後可加實際語音 → STT → text 一步前置流程，
runner / 測試結構不需改動。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.stt_e2e_runner import (
    _detect_suspect_terms,
    run_from_whisper_json,
    run_stt_e2e,
)


_FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "stt"


# ── 純單句 ──────────────────────────────────────────────


def test_runner_corrects_typhoon_name():
    """颱風名類 — 三陀兒 → 山陀兒。"""
    report = run_stt_e2e("三陀兒颱風影響本縣")
    assert "山陀兒" in report["corrected"]
    assert "三陀兒" not in report["corrected"]
    cats = [c["category"] for c in report["corrections_applied"]]
    assert "typhoon" in cats


def test_runner_corrects_township_name():
    """鄉鎮類 — 北南 → 卑南、太瑪莉 → 太麻里。"""
    report = run_stt_e2e("北南鄉與太瑪莉鄉受影響")
    assert "卑南" in report["corrected"]
    assert "太麻里" in report["corrected"]
    cats = [c["category"] for c in report["corrections_applied"]]
    assert cats.count("township") == 2


def test_runner_corrects_disaster_term():
    """災情類 — 兔子流 → 土石流、淹醉 → 淹水。"""
    report = run_stt_e2e("地區發生兔子流且淹醉嚴重")
    assert "土石流" in report["corrected"]
    assert "淹水" in report["corrected"]
    cats = [c["category"] for c in report["corrections_applied"]]
    assert "disaster" in cats


def test_runner_corrects_action_term():
    """動作詞類 — 車力 → 撤離、書散 → 疏散。"""
    report = run_stt_e2e("已啟動車力與書散作業")
    assert "撤離" in report["corrected"]
    assert "疏散" in report["corrected"]
    cats = [c["category"] for c in report["corrections_applied"]]
    assert "action" in cats


def test_runner_no_corrections_for_clean_text():
    """乾淨文字不應產生修正記錄。"""
    report = run_stt_e2e("山陀兒颱風影響卑南鄉")
    assert report["corrected"] == "山陀兒颱風影響卑南鄉"
    assert report["corrections_applied"] == []


def test_runner_empty_input():
    report = run_stt_e2e("")
    assert report["corrected"] == ""
    assert report["corrections_applied"] == []


# ── 多錯字組合 ──────────────────────────────────────────


def test_runner_handles_multiple_categories_in_one_pass():
    """單次輸入含 4 類錯字 — 全部修正且 hit_categories 涵蓋。"""
    text = "三陀兒颱風影響太瑪莉鄉，地區發生兔子流，已啟動車力作業"
    report = run_stt_e2e(text)
    hit = set(report["coverage"]["hit_categories"])
    assert {"typhoon", "township", "disaster", "action"}.issubset(hit)


def test_runner_coverage_reports_total_and_hit_categories():
    """coverage 應同時帶 total 與 hit。"""
    report = run_stt_e2e("三陀兒颱風")
    assert report["coverage"]["available_entries"] >= 30
    assert report["coverage"]["applied_count"] == 1
    assert "typhoon" in report["coverage"]["hit_categories"]


def test_runner_idempotent():
    """連跑兩次 corrected 應該相同（修正後再跑無事可做）。"""
    text = "三陀兒颱風影響太瑪莉鄉"
    r1 = run_stt_e2e(text)
    r2 = run_stt_e2e(r1["corrected"])
    assert r1["corrected"] == r2["corrected"]
    assert r2["corrections_applied"] == []


# ── synthetic transcript 整檔 ────────────────────────────


def test_runner_against_synthetic_fixture():
    """整段 8 句模擬 STT 輸出含 14+ 處錯字 — 驗證能批次處理。"""
    text = (_FIXTURE_DIR / "typhoon_briefing_synthetic.txt").read_text(encoding="utf-8")
    report = run_stt_e2e(text)

    # 修正後不應再有任何已知錯字
    rules_wrongs = [
        "三陀兒", "卡蜜", "渡蘇芮",
        "北南", "太瑪莉", "大母", "金烽", "遲上", "藍嶼", "錄到",
        "嗨端", "答人", "言平", "程工", "冬河", "常彬", "觀山", "路野",
        "兔子流", "徒石流", "淹醉", "止水",
        "車力", "書散",
    ]
    for wrong in rules_wrongs:
        assert wrong not in report["corrected"], f"未修正：{wrong}"

    # 至少命中 4 類
    assert len(report["coverage"]["hit_categories"]) >= 4
    # 至少修了 12 處
    assert report["coverage"]["applied_count"] >= 12


# ── Whisper JSON 模式 ────────────────────────────────────


def test_runner_reads_whisper_json_text_field():
    report = run_from_whisper_json(_FIXTURE_DIR / "whisper_sample.json")
    assert "山陀兒" in report["corrected"]
    assert "太麻里" in report["corrected"]
    assert "大武" in report["corrected"]
    assert "撤離" in report["corrected"]
    assert "疏散" in report["corrected"]


def test_runner_whisper_json_falls_back_to_segments(tmp_path):
    """text 欄位缺漏時應從 segments 拼接。"""
    fake = tmp_path / "whisper_no_text.json"
    fake.write_text(json.dumps({
        "segments": [
            {"text": "三陀兒颱風"},
            {"text": "影響本縣"},
        ]
    }, ensure_ascii=False), encoding="utf-8")
    report = run_from_whisper_json(fake)
    assert "山陀兒" in report["corrected"]


# ── 可疑字偵測 ───────────────────────────────────────────


def test_suspect_detector_returns_empty_for_clean_text():
    """乾淨文字（白名單地名）不應誤報 suspect。"""
    suspects = _detect_suspect_terms("山陀兒颱風影響卑南鄉、太麻里鄉")
    assert suspects == []


# ── CLI 入口 ─────────────────────────────────────────────


def test_runner_cli_synthetic(tmp_path, capsys):
    """main() --transcript 模式應寫出 JSON 報告檔。"""
    from tools.stt_e2e_runner import main

    output = tmp_path / "report.json"
    rc = main([
        "--transcript", "三陀兒颱風影響太瑪莉鄉",
        "--output", str(output),
        "--quiet",
    ])
    assert rc == 0
    assert output.exists()
    data = json.loads(output.read_text(encoding="utf-8"))
    assert "山陀兒" in data["corrected"]
    assert "太麻里" in data["corrected"]


def test_runner_cli_whisper_json(tmp_path):
    from tools.stt_e2e_runner import main

    output = tmp_path / "report.json"
    rc = main([
        "--whisper-json", str(_FIXTURE_DIR / "whisper_sample.json"),
        "--output", str(output),
        "--quiet",
    ])
    assert rc == 0
    data = json.loads(output.read_text(encoding="utf-8"))
    assert "山陀兒" in data["corrected"]
    # synthetic fixture 都是已知錯字 → 應全部修正
    assert "三陀兒" not in data["corrected"]
