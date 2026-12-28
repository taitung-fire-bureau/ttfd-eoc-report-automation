"""Unit tests for backend.utils.atomic_io（P1-3 原子寫檔）。"""
from __future__ import annotations

from backend.utils.atomic_io import atomic_write_text


def test_creates_file_and_parent_dir(tmp_path):
    p = tmp_path / "sub" / "deep" / "f.json"
    atomic_write_text(p, '{"a": 1}')
    assert p.read_text(encoding="utf-8") == '{"a": 1}'


def test_overwrites_existing(tmp_path):
    p = tmp_path / "f.txt"
    atomic_write_text(p, "old")
    atomic_write_text(p, "new")
    assert p.read_text(encoding="utf-8") == "new"


def test_no_leftover_tmp_files(tmp_path):
    p = tmp_path / "f.txt"
    atomic_write_text(p, "x")
    leftovers = [f.name for f in p.parent.iterdir() if f.name != "f.txt"]
    assert leftovers == []


def test_handles_unicode(tmp_path):
    p = tmp_path / "u.txt"
    atomic_write_text(p, "颱風 山陀兒 ○○○")
    assert p.read_text(encoding="utf-8") == "颱風 山陀兒 ○○○"
