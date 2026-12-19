"""SemVer version synchronization, validation, and release preparation for frappe-mailclient."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

COMMIT_RE = re.compile(r"(?P<type>[a-z]+)(?:\((?P<scope>[^()]+)\))?(?P<breaking>!)?: (?P<desc>\S.*)")

SEMVER_RE = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)

PY_VERSION_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"[ \t]*$', re.MULTILINE)
CARGO_VERSION_RE = re.compile(
    r'(\[package\][\s\S]*?^version\s*=\s*")([^"]+)(")', re.MULTILINE
)
CARGO_LOCK_PKG_RE = re.compile(
    r'(\[\[package\]\]\nname = "frappe-mailclient-desktop"\nversion = ")([^"]+)(")'
)

JSON_VERSION_FILES = (
    Path("package.json"),
    Path("frontend/package.json"),
    Path("clients/desktop/package.json"),
    Path("clients/desktop/src-tauri/tauri.conf.json"),
)
PY_VERSION_FILE = Path("mailclient/__init__.py")
CARGO_TOML_FILE = Path("clients/desktop/src-tauri/Cargo.toml")
CARGO_LOCK_FILE = Path("clients/desktop/src-tauri/Cargo.lock")
CHANGELOG_FILE = Path("CHANGELOG.md")


def parse_semver(raw: str) -> tuple[int, int, int, str | None]:
    cleaned = raw.strip().removeprefix("v")
    match = SEMVER_RE.match(cleaned)
    if not match:
        raise ValueError(f"Invalid SemVer version: {raw!r}")
    return (
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch")),
        match.group("prerelease"),
    )


def compute_next_version(current: str, target: str) -> str:
    major, minor, patch, _prerelease = parse_semver(current)
    if target == "patch":
        return f"{major}.{minor}.{patch + 1}"
    if target == "minor":
        return f"{major}.{minor + 1}.0"
    if target == "major":
        return f"{major + 1}.0.0"
    cleaned = target.strip().removeprefix("v")
    parse_semver(cleaned)
    return cleaned


def read_versions(root: Path = REPO_ROOT) -> dict[str, str]:
    versions: dict[str, str] = {}

    py_text = (root / PY_VERSION_FILE).read_text(encoding="utf-8")
    py_match = PY_VERSION_RE.search(py_text)
    if not py_match:
        raise RuntimeError(f"Could not find __version__ in {PY_VERSION_FILE}")
    versions[str(PY_VERSION_FILE)] = py_match.group(1)

    for rel in JSON_VERSION_FILES:
        data: dict[str, Any] = json.loads((root / rel).read_text(encoding="utf-8"))
        ver = data.get("version")
        if not isinstance(ver, str) or not ver.strip():
            raise RuntimeError(f"Missing string 'version' in {rel}")
        versions[str(rel)] = ver

    cargo_text = (root / CARGO_TOML_FILE).read_text(encoding="utf-8")
    cargo_match = CARGO_VERSION_RE.search(cargo_text)
    if not cargo_match:
        raise RuntimeError(f"Could not find [package] version in {CARGO_TOML_FILE}")
    versions[str(CARGO_TOML_FILE)] = cargo_match.group(2)

    lock_path = root / CARGO_LOCK_FILE
    if lock_path.exists():
        lock_text = lock_path.read_text(encoding="utf-8")
        lock_match = CARGO_LOCK_PKG_RE.search(lock_text)
        if lock_match:
            versions[str(CARGO_LOCK_FILE)] = lock_match.group(2)

    return versions


def check_versions(root: Path = REPO_ROOT, expected_tag: str | None = None) -> str:
    versions = read_versions(root)
    unique = sorted(set(versions.values()))
    if len(unique) != 1:
        details = "\n".join(f"  - {path}: {ver}" for path, ver in versions.items())
        raise RuntimeError(f"Version mismatch across release manifests:\n{details}")

    canonical = unique[0]
    parse_semver(canonical)

    if expected_tag is not None:
        tag_clean = expected_tag.strip()
        if not tag_clean.startswith("v"):
            raise RuntimeError(f"Release tag must start with 'v' (got {tag_clean!r}).")
        tag_version = tag_clean.removeprefix("v")
        parse_semver(tag_version)
        if tag_version != canonical:
            raise RuntimeError(
                f"Git tag {tag_clean!r} does not match manifest version {canonical!r}. "
                f"Run `uv run python scripts/release.py bump {tag_version}` first."
            )

    return canonical


def write_version(new_version: str, root: Path = REPO_ROOT) -> None:
    parse_semver(new_version)

    py_path = root / PY_VERSION_FILE
    py_text = py_path.read_text(encoding="utf-8")
    updated_py, py_count = PY_VERSION_RE.subn(f'__version__ = "{new_version}"', py_text, count=1)
    if py_count != 1:
        raise RuntimeError(f"Failed to update {PY_VERSION_FILE}")
    if not updated_py.endswith("\n"):
        updated_py += "\n"
    py_path.write_text(updated_py, encoding="utf-8")

    for rel in JSON_VERSION_FILES:
        path = root / rel
        raw = path.read_text(encoding="utf-8")
        updated, count = re.subn(
            r'("version"\s*:\s*")([^"]+)(")',
            rf'\g<1>{new_version}\g<3>',
            raw,
            count=1,
        )
        if count != 1:
            raise RuntimeError(f"Failed to update version in {rel}")
        path.write_text(updated, encoding="utf-8")

    cargo_path = root / CARGO_TOML_FILE
    cargo_text = cargo_path.read_text(encoding="utf-8")
    updated_cargo, cargo_count = CARGO_VERSION_RE.subn(
        rf"\g<1>{new_version}\g<3>", cargo_text, count=1
    )
    if cargo_count != 1:
        raise RuntimeError(f"Failed to update {CARGO_TOML_FILE}")
    cargo_path.write_text(updated_cargo, encoding="utf-8")

    lock_path = root / CARGO_LOCK_FILE
    if lock_path.exists():
        lock_text = lock_path.read_text(encoding="utf-8")
        updated_lock, lock_count = CARGO_LOCK_PKG_RE.subn(
            rf"\g<1>{new_version}\g<3>", lock_text, count=1
        )
        if lock_count == 1:
            lock_path.write_text(updated_lock, encoding="utf-8")


def categorize_commits(commit_lines: list[str]) -> str:
    sections: dict[str, list[str]] = {
        "Added": [],
        "Fixed": [],
        "Changed": [],
        "Security": [],
        "Other": [],
    }

    for raw in commit_lines:
        line = raw.strip()
        if not line:
            continue
        parts = line.split(" ", 1)
        if len(parts) != 2:
            continue
        short_sha, subject = parts[0], parts[1].strip()
        if subject.startswith("chore(release):"):
            continue
        match = COMMIT_RE.fullmatch(subject)
        if not match:
            sections["Other"].append(f"- {subject} (`{short_sha}`)")
            continue
        ctype = match.group("type")
        scope = match.group("scope")
        desc = match.group("desc")
        prefix = f"**{scope}:** " if scope else ""
        bullet = f"- {prefix}{desc} (`{short_sha}`)"
        if ctype == "feat":
            sections["Added"].append(bullet)
        elif ctype == "fix":
            sections["Fixed"].append(bullet)
        elif ctype in ("refactor", "perf"):
            sections["Changed"].append(bullet)
        elif ctype == "security":
            sections["Security"].append(bullet)
        elif ctype not in ("chore", "ci", "docs", "test"):
            sections["Other"].append(bullet)

    blocks: list[str] = []
    for heading in ("Added", "Fixed", "Changed", "Security", "Other"):
        items = sections[heading]
        if items:
            blocks.append(f"### {heading}\n\n" + "\n".join(items))
    if not blocks:
        return "### Changed\n\n- Maintenance and dependency updates."
    return "\n\n".join(blocks)


def collect_commits_since_last_tag(root: Path = REPO_ROOT) -> tuple[str | None, list[str]]:
    tag_proc = subprocess.run(
        ["git", "describe", "--tags", "--abbrev=0", "--match", "v*"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    prev_tag = tag_proc.stdout.strip() if tag_proc.returncode == 0 else None
    return prev_tag, commit_lines_since(prev_tag, root)


def commit_lines_since(base: str | None, root: Path) -> list[str]:
    rev_range = f"{base}..HEAD" if base else "HEAD"
    log_proc = subprocess.run(
        ["git", "log", "--no-merges", "--format=%h %s", "--end-of-options", rev_range, "--"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return log_proc.stdout.splitlines()


def check_commits_since(base: str, root: Path = REPO_ROOT) -> None:
    if not base or subprocess.run(
        ["git", "cat-file", "-e", f"{base}^{{commit}}"], cwd=root, capture_output=True, check=False
    ).returncode:
        print("::notice::No reachable base commit. Skipping commit format check.")
        return
    invalid = []
    for line in commit_lines_since(base, root):
        sha, _, subject = line.partition(" ")
        if not COMMIT_RE.fullmatch(subject):
            invalid.append(sha)
    if invalid:
        raise RuntimeError(f"Use 'type(scope): description' or 'type: description' for {', '.join(invalid)}.")


def update_changelog(
    new_version: str,
    notes_body: str,
    root: Path = REPO_ROOT,
    release_date: str | None = None,
) -> None:
    date_str = release_date or dt.date.today().isoformat()
    header = f"## [{new_version}] - {date_str}"
    entry = f"{header}\n\n{notes_body.strip()}\n"

    changelog_path = root / CHANGELOG_FILE
    if not changelog_path.exists():
        content = (
            "# Changelog\n\n"
            "All notable changes to `frappe-mailclient` (Frappe v16 app + native desktop app) "
            "are documented in this file.\n\n"
            "The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) "
            "and [Semantic Versioning](https://semver.org/spec/v2.0.0.html).\n\n"
            "## [Unreleased]\n\n"
            f"{entry}"
        )
        changelog_path.write_text(content, encoding="utf-8")
        return

    existing = changelog_path.read_text(encoding="utf-8")
    if f"## [{new_version}]" in existing:
        raise RuntimeError(f"CHANGELOG.md already contains a section for version {new_version}.")

    marker = "## [Unreleased]"
    if marker in existing:
        idx = existing.index(marker) + len(marker)
        before = existing[:idx]
        after = existing[idx:].lstrip("\n")
        updated = f"{before}\n\n{entry}\n{after}"
    else:
        updated = f"{entry}\n{existing}"
    changelog_path.write_text(updated, encoding="utf-8")


def extract_changelog_section(version: str, root: Path = REPO_ROOT) -> str:
    clean = version.strip().removeprefix("v")
    changelog_path = root / CHANGELOG_FILE
    if not changelog_path.exists():
        return ""
    lines = changelog_path.read_text(encoding="utf-8").splitlines()
    collecting = False
    collected: list[str] = []
    prefix = f"## [{clean}]"
    for line in lines:
        if line.startswith("## ["):
            if collecting:
                break
            if line.startswith(prefix):
                collecting = True
                continue
        elif collecting:
            collected.append(line)
    return "\n".join(collected).strip()


def ensure_clean_worktree(root: Path = REPO_ROOT) -> None:
    proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    if proc.stdout.strip():
        raise RuntimeError(
            "Working tree has uncommitted changes. Commit or stash them first (or pass --allow-dirty)."
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Release manager for frappe-mailclient.")
    subparsers = parser.add_subparsers(dest="command")

    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify that all manifests share the same valid SemVer version.",
    )
    parser.add_argument(
        "--tag",
        default=None,
        help="Optional Git tag (e.g. v0.2.0) that --check must match.",
    )

    commits_parser = subparsers.add_parser("check-commits", help="Validate non-merge commit subjects since BASE.")
    commits_parser.add_argument("base", metavar="BASE")

    bump_parser = subparsers.add_parser(
        "bump",
        help="Bump version across all manifests, update CHANGELOG.md, and optionally commit + tag.",
    )
    bump_parser.add_argument(
        "target",
        help="Target version: patch | minor | major | X.Y.Z | X.Y.Z-rc.1",
    )
    bump_parser.add_argument("--dry-run", action="store_true", help="Print planned changes without writing.")
    bump_parser.add_argument("--allow-dirty", action="store_true", help="Allow dirty git working tree.")
    bump_parser.add_argument(
        "--commit-tag",
        action="store_true",
        help="Create release commit `chore(release): vX.Y.Z` and annotated tag `vX.Y.Z`.",
    )

    notes_parser = subparsers.add_parser(
        "notes",
        help="Extract release notes for a version from CHANGELOG.md.",
    )
    notes_parser.add_argument("version", help="Version or tag (e.g. 0.2.0 or v0.2.0)")

    args = parser.parse_args(argv)

    if args.command == "check-commits":
        check_commits_since(args.base)
        return 0

    if args.check:
        version = check_versions(REPO_ROOT, expected_tag=args.tag)
        print(f"Release version check passed: {version}")
        return 0

    if args.command == "notes":
        section = extract_changelog_section(args.version, REPO_ROOT)
        if section:
            print(section)
        return 0

    if args.command == "bump":
        current = check_versions(REPO_ROOT)
        next_ver = compute_next_version(current, args.target)
        if next_ver == current:
            raise RuntimeError(f"Target version {next_ver} equals current version {current}.")
        if not args.dry_run and not args.allow_dirty:
            ensure_clean_worktree(REPO_ROOT)

        prev_tag, commits = collect_commits_since_last_tag(REPO_ROOT)
        notes = categorize_commits(commits)
        print(f"Release bump: {current} -> {next_ver} (commits since {prev_tag or 'initial'}: {len(commits)})")
        if args.dry_run:
            print("\n--- Planned CHANGELOG.md entry ---\n")
            print(notes)
            return 0

        write_version(next_ver, REPO_ROOT)
        update_changelog(next_ver, notes, REPO_ROOT)
        check_versions(REPO_ROOT, expected_tag=f"v{next_ver}")
        print(f"Updated all manifests and CHANGELOG.md to {next_ver}.")

        if args.commit_tag:
            files_to_stage = [
                str(PY_VERSION_FILE),
                *(str(p) for p in JSON_VERSION_FILES),
                str(CARGO_TOML_FILE),
                str(CHANGELOG_FILE),
            ]
            if (REPO_ROOT / CARGO_LOCK_FILE).exists():
                files_to_stage.append(str(CARGO_LOCK_FILE))
            subprocess.run(["git", "add", *files_to_stage], cwd=REPO_ROOT, check=True)
            subprocess.run(
                ["git", "commit", "-m", f"chore(release): v{next_ver}"],
                cwd=REPO_ROOT,
                check=True,
            )
            subprocess.run(
                ["git", "tag", "-a", f"v{next_ver}", "-m", f"Release v{next_ver}"],
                cwd=REPO_ROOT,
                check=True,
            )
            print(f"Created commit and annotated tag v{next_ver}.")
            print("Push to trigger the automated release pipeline:")
            print("  git push origin main --follow-tags")
        else:
            print("Next steps:")
            print(f"  git add -A && git commit -m 'chore(release): v{next_ver}'")
            print(f"  git tag -a v{next_ver} -m 'Release v{next_ver}'")
            print("  git push origin main --follow-tags")
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
