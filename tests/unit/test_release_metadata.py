"""發布資訊一致性：版本號分散在多個檔案，發布時容易只改到其中幾處。"""
import json
import re
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
RELEASES = re.findall(r"^## \[(\d+\.\d+\.\d+)\] - (\d{4}-\d{2}-\d{2})$", CHANGELOG, re.M)
VERSION, DATE = RELEASES[0]


def _json(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def test_python_project_and_settings_use_latest_version():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    settings = yaml.safe_load((ROOT / "config/settings.yaml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == VERSION
    assert settings["project"]["version"] == VERSION


@pytest.mark.parametrize("folder", ["dashboard", "deploy/quick/node"])
def test_npm_packages_use_latest_version(folder):
    lock = _json(f"{folder}/package-lock.json")
    assert _json(f"{folder}/package.json")["version"] == VERSION
    assert lock["version"] == VERSION
    assert lock["packages"][""]["version"] == VERSION


def test_readme_shows_latest_version_and_date():
    assert f"**版本**：v{VERSION}（{DATE}）" in README
    assert f"*最後更新: {DATE}*" in README


def test_latest_changelog_release_has_a_link():
    linked = re.findall(r"^\[(\d+\.\d+\.\d+)\]: \S+/v(\d+\.\d+\.\d+)$", CHANGELOG, re.M)
    assert [label for label, _ in linked] == [VERSION]
    assert all(label == tag for label, tag in linked)
