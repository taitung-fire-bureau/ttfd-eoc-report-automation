"""Small, explicit path and identifier guards for command-line scripts."""
from __future__ import annotations

import os
import re
from pathlib import Path

from backend.utils.safe_path import safe_path, sanitize_path_text

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_FORBIDDEN_COMPONENT_RE = re.compile(r"[\\/:*?\"<>|]")


def validate_component(value: str, *, label: str = "name") -> str:
    """Validate a user-supplied event/name component, preserving Unicode names."""
    text = sanitize_path_text(value, label).strip()
    if not text or text in {".", ".."}:
        raise ValueError(f"{label} must be a non-empty single path component")
    if ".." in text or _CONTROL_RE.search(text) or _FORBIDDEN_COMPONENT_RE.search(text):
        raise ValueError(f"invalid {label}: path traversal, separator, or control character")
    return text


def resolve_under(path: str | os.PathLike[str], root: str | os.PathLike[str], *, label: str = "path") -> Path:
    """Resolve *path* and require it to remain below the resolved *root*."""
    root_path = safe_path(root, "root").expanduser().resolve()
    candidate = safe_path(path, label).expanduser().resolve()
    if not candidate.is_relative_to(root_path):
        raise ValueError(f"{label} must stay under {root_path}")
    return candidate


def safe_child(root: str | os.PathLike[str], name: str, *, label: str = "name") -> Path:
    """Return a validated child path below *root*."""
    component = validate_component(name, label=label)
    root_path = safe_path(root, "root").expanduser().resolve()
    return resolve_under(root_path / component, root_path, label=label)


def explicit_output_dir(value: str | os.PathLike[str], *, label: str = "output directory") -> Path:
    """Resolve an operator-selected output directory without following ``..`` later."""
    candidate = safe_path(value, label).expanduser().resolve()
    if candidate == Path(candidate.anchor):
        raise ValueError(f"{label} cannot be a filesystem root")
    return candidate


def explicit_file(value: str | os.PathLike[str], *, label: str = "file") -> Path:
    """Resolve an operator-selected file while validating its final path component."""
    path = safe_path(value, label).expanduser()
    parent = explicit_output_dir(path.parent, label=f"{label} parent")
    return safe_child(parent, path.name, label=label)


def repo_relative(path: str | os.PathLike[str], repo_root: str | os.PathLike[str]) -> str:
    """Validate a path inside a repository and return its POSIX relative spelling."""
    resolved_root = safe_path(repo_root, "repository root").expanduser().resolve()
    resolved = resolve_under(path, resolved_root, label="repository path")
    return resolved.relative_to(resolved_root).as_posix()


def sequence_filename(seq: int, suffix: str, *, prefix: str = "") -> str:
    """Build a deterministic filename from an integer report sequence."""
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise ValueError("seq must be a non-negative integer")
    return f"{prefix}seq_{seq:02d}{suffix}"
