from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scripts.release import (
    categorize_commits,
    check_commits_since,
    check_versions,
    compute_next_version,
    extract_changelog_section,
    update_changelog,
    write_version,
)


def test_commit_check_scopes_non_merge_subjects_to_change(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
            cwd=tmp_path,
            text=True,
        ).strip()

    git("init", "-b", "main")
    git("commit", "--allow-empty", "-m", "legacy subject")
    base = git("rev-parse", "HEAD")
    git("switch", "-c", "topic")
    git("commit", "--allow-empty", "-m", "feat(mail)!: change API")
    git("switch", "main")
    git("merge", "--no-ff", "-m", "Merge topic", "topic")
    git("commit", "--allow-empty", "-m", "fix: update client")
    check_commits_since(base, tmp_path)
    assert "notice" not in capsys.readouterr().out

    git("commit", "--allow-empty", "-m", "fix:no space")
    bad = git("rev-parse", "--short", "HEAD")
    git("commit", "--allow-empty", "-m", "test: cover client")
    with pytest.raises(RuntimeError, match=bad):
        check_commits_since(base, tmp_path)
    check_commits_since("0" * 40, tmp_path)
    assert "::notice::" in capsys.readouterr().out


def _seed_release_tree(root: Path, version: str = "0.1.0") -> None:
    (root / "mailclient").mkdir(parents=True)
    (root / "mailclient/__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")

    (root / "frontend").mkdir(parents=True)
    (root / "clients/desktop/src-tauri").mkdir(parents=True)

    for rel in (
        "package.json",
        "frontend/package.json",
        "clients/desktop/package.json",
        "clients/desktop/src-tauri/tauri.conf.json",
    ):
        (root / rel).write_text(
            json.dumps({"name": "demo", "version": version}, indent=2) + "\n",
            encoding="utf-8",
        )

    (root / "clients/desktop/src-tauri/Cargo.toml").write_text(
        f'[package]\nname = "frappe-mailclient-desktop"\nversion = "{version}"\nedition = "2021"\n',
        encoding="utf-8",
    )
    (root / "clients/desktop/src-tauri/Cargo.lock").write_text(
        f'[[package]]\nname = "frappe-mailclient-desktop"\nversion = "{version}"\n',
        encoding="utf-8",
    )


def test_version_sync_check_bump_and_tag_validation(tmp_path: Path) -> None:
    _seed_release_tree(tmp_path, "0.1.0")

    assert check_versions(tmp_path) == "0.1.0"
    assert check_versions(tmp_path, expected_tag="v0.1.0") == "0.1.0"

    assert compute_next_version("0.1.0", "patch") == "0.1.1"
    assert compute_next_version("0.1.0", "minor") == "0.2.0"
    assert compute_next_version("0.1.0", "major") == "1.0.0"
    assert compute_next_version("0.1.0", "v0.2.0-rc.1") == "0.2.0-rc.1"

    write_version("0.2.0-rc.1", tmp_path)
    assert (tmp_path / "mailclient/__init__.py").read_text(encoding="utf-8").endswith("\n")
    assert check_versions(tmp_path, expected_tag="v0.2.0-rc.1") == "0.2.0-rc.1"

    with pytest.raises(RuntimeError, match="does not match manifest version"):
        check_versions(tmp_path, expected_tag="v0.2.0")

    # Introduce drift in one file and verify check fails loudly.
    (tmp_path / "frontend/package.json").write_text(
        json.dumps({"name": "demo", "version": "0.1.9"}, indent=2) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="Version mismatch"):
        check_versions(tmp_path)


def test_changelog_categorization_and_section_extraction(tmp_path: Path) -> None:
    notes = categorize_commits(
        [
            "abc1234 feat(desktop): add native macOS menu bar",
            "def5678 fix(sync): recover CSRF token after offline boot",
            "1112223 refactor(desktop): move SQLite engine to Rust",
            "4445556 chore(release): v0.2.0",
        ]
    )
    assert "### Added" in notes
    assert "**desktop:** add native macOS menu bar (`abc1234`)" in notes
    assert "### Fixed" in notes
    assert "### Changed" in notes
    assert "chore(release)" not in notes

    update_changelog("0.2.0", notes, tmp_path, release_date="2026-12-09")
    extracted = extract_changelog_section("v0.2.0", tmp_path)
    assert "add native macOS menu bar" in extracted
    assert "recover CSRF token" in extracted
