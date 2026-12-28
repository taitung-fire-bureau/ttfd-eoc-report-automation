from pathlib import Path

import pytest

from backend.scripts._safe_paths import (
    explicit_file,
    explicit_output_dir,
    repo_relative,
    resolve_under,
    safe_child,
    validate_component,
)
from deploy.quick.acceptance import (
    _DOWNLOAD_TOKEN_CHARS,
    _IMPORT_ID_CHARS,
    _SNAPSHOT_ID_CHARS,
    _clean_token,
    validate_base_url,
)
from deploy.quick.build_release import validate_ref


def test_safe_paths_allow_normal_child(tmp_path):
    root = tmp_path / "root"
    assert safe_child(root, "event", label="event") == root.resolve() / "event"
    assert resolve_under(root / "event" / "seq_01.json", root) == (
        root.resolve() / "event" / "seq_01.json"
    )


@pytest.mark.parametrize(
    "value",
    ["..", "event/../outside", "event\\..\\outside", "bad\x00name", "bad:name"],
)
def test_safe_component_rejects_traversal_separators_and_symbols(value):
    with pytest.raises(ValueError):
        validate_component(value, label="event")


def test_resolve_under_rejects_absolute_escape(tmp_path):
    root = tmp_path / "root"
    outside = tmp_path / "outside.txt"
    with pytest.raises(ValueError):
        resolve_under(outside, root, label="input")


@pytest.mark.parametrize("ref", ["HEAD", "v1.0.2", "a6e2c4d", "0123456789abcdef0123456789abcdef01234567"])
def test_build_release_ref_allowlist(ref):
    assert validate_ref(ref) == ref


@pytest.mark.parametrize("ref", ["--help", "main", "v1.0", "../HEAD", "g" * 41, "zzzzzzz"])
def test_build_release_ref_rejects_untrusted_values(ref):
    with pytest.raises(ValueError):
        validate_ref(ref)


@pytest.mark.parametrize(
    "url",
    ["http://localhost:3000", "https://127.0.0.1:3311", "https://[::1]:3311/"],
)
def test_acceptance_host_allowlist_accepts_documented_targets(url):
    assert validate_base_url(url).startswith(("http://", "https://"))


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/x",
        "https://example.invalid",
        "https://127.0.0.1.evil.invalid",
        "https://user:pass@localhost",
        "https://emic.ttfd.gov.tw/",
    ],
)
def test_acceptance_host_allowlist_rejects_unsafe_targets(url):
    with pytest.raises(ValueError):
        validate_base_url(url)


def test_acceptance_allows_explicit_operator_host():
    assert validate_base_url("https://10.0.0.5:443", ["10.0.0.5"]).startswith("https://10.0.0.5")


@pytest.mark.parametrize("operation", [
    lambda value: validate_component(value),
    lambda value: resolve_under(value, value.parent),
    lambda value: safe_child(value.parent, value.name),
    lambda value: explicit_output_dir(value),
    lambda value: explicit_file(value),
    lambda value: repo_relative(value, value.parent),
])
def test_safe_paths_reject_characters_rejected_by_shared_sanitizer(tmp_path, operation):
    bad = tmp_path / "bad*name"
    with pytest.raises(ValueError):
        operation(bad)


def test_clean_token_rebuilds_actual_response_identifier_formats():
    assert _clean_token("LAYOUT-" + "a" * 32, _SNAPSHOT_ID_CHARS, 39) == "LAYOUT-" + "a" * 32
    assert _clean_token("A3A-" + "b" * 64, _IMPORT_ID_CHARS, 68) == "A3A-" + "b" * 64
    assert _clean_token("abc._-012", _DOWNLOAD_TOKEN_CHARS, 8192) == "abc._-012"


@pytest.mark.parametrize("value", ["bad/token", "x" * 5, 123])
def test_clean_token_rejects_illegal_too_long_and_non_string_values(value):
    with pytest.raises(ValueError):
        _clean_token(value, "abc", 4)


def test_raw_log_value_error_is_recorded_and_skipped(monkeypatch, tmp_path):
    from backend.scripts import evidence_manifest as em

    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "one.log").write_text("one", encoding="utf-8")
    original = em.resolve_under
    monkeypatch.setattr(em, "FAILURE_INJECTION_RESULTS", tmp_path / "missing.jsonl")

    def reject_raw_path(path, root, *, label="path"):
        if label == "raw log path":
            raise ValueError("outside raw directory")
        return original(path, root, label=label)

    monkeypatch.setattr(em, "resolve_under", reject_raw_path)
    entries = em.collect_raw_logs(raw_dir, None)
    assert len(entries) == 1
    assert entries[0]["bytes"] is None
    assert "error" in entries[0]


def test_checksums_invalid_filename_becomes_problem(tmp_path):
    from backend.scripts import evidence_manifest as em

    out_dir = tmp_path / "evidence"
    out_dir.mkdir()
    (out_dir / em.CHECKSUMS_NAME).write_text(
        "a" * 64 + "  ../outside.json\n", encoding="utf-8"
    )
    problems = em._check_checksums(out_dir)
    assert any("檔名不合法" in problem and "../outside.json" in problem for problem in problems)


def test_migrate_allows_external_sqlite_and_checks_extensions(tmp_path):
    from backend.scripts.migrate_json_to_sqlite import migrate_tickets

    json_path = tmp_path / "tickets.json"
    json_path.write_text("[]", encoding="utf-8")
    external_db = tmp_path / "outside" / "tickets.sqlite"
    assert migrate_tickets(json_path, external_db) == 0
    with pytest.raises(ValueError):
        migrate_tickets(json_path, tmp_path / "tickets.txt")
    with pytest.raises(ValueError):
        migrate_tickets(tmp_path / "tickets.txt", external_db)
