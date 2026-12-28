# -*- coding: utf-8 -*-
"""DEVLOG-054 守護測試：處置報告 docx 承辦友善檔名。

正確行為：docx 檔名＝`YYYYMMDD_HHMM_事件名_第NN報_來源.docx`（來源=看板DB／離線快照）。
改壞的樣子：檔名退回固定 seq_NN.docx、日期/時刻/報次補零消失、或來源標籤判錯。
"""
from backend.scripts.board_replay_generate import (
    _build_docx_name,
    _source_label,
    _sanitize,
)


def test_docx_name_full_with_date_time():
    assert (
        _build_docx_name("山陀兒", 21, "2024-10-02T15:00:00+08:00", "看板DB")
        == "20241002_1500_山陀兒_第21報_看板DB.docx"
    )


def test_docx_name_seq_zero_padded():
    # 個位報次補零成兩位，排序才對齊
    name = _build_docx_name("巴威", 3, "2024-07-19T08:00:00+08:00", "離線快照")
    assert name == "20240719_0800_巴威_第03報_離線快照.docx"


def test_docx_name_falls_back_without_cutoff():
    # 缺統計時間不得中斷：退回事件_報次_來源，仍是 .docx
    name = _build_docx_name("山陀兒", 22, None, "看板DB")
    assert name == "山陀兒_第22報_看板DB.docx"


def test_source_label_db_vs_snapshot():
    assert _source_label({"source_used": "db"}) == "看板DB"
    assert _source_label({"source_used": "tsv"}) == "離線快照"
    assert _source_label(None) == "離線快照"


def test_sanitize_strips_illegal_filename_chars():
    # 事件名若含 / : 空白等，不得產生非法檔名
    assert _sanitize("山陀兒/測 試:1") == "山陀兒測試1"
