"""Select, discover or run Playwright specs affected by a Git range or a list of files."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import TypedDict

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = ROOT / "specs/golden-paths.json"


class Selection(TypedDict):
    mode: str
    tests: list[str]
    paths: list[str]


def select_tests(changed_files: list[str]) -> Selection:
    registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    changed = set(changed_files)
    owners = {file for gp in registry["paths"] for file in gp["owner_files"]}
    shared = {"e2e/support.ts", "playwright.config.ts", "specs/golden-paths.json"}
    shared_ui = any(
        file.startswith("frontend/") and not file.endswith(".test.ts") for file in changed - owners
    )
    full = shared_ui or bool(changed & shared or changed.intersection(registry["core_shared_files"]))
    tests = []
    paths = []
    for gp in registry["paths"]:
        watched = {*gp["owner_files"], gp["tla_spec"], gp["tla_cfg"], gp["tla_broken_cfg"], gp["e2e_test"]}
        if full or changed & watched:
            paths.append(gp["id"])
            tests.append(gp["e2e_test"])

    # Include standalone specs (currently IMAP) when the browser shell or its fixtures change.
    specs = {p.relative_to(ROOT).as_posix() for p in (ROOT / "e2e").rglob("*.spec.ts")}
    standalone = specs - {gp["e2e_test"] for gp in registry["paths"]}
    include_all = shared_ui or bool(changed & (shared | {"mailclient/mail/_core/imap_sync.py"}))
    tests.extend(sorted(standalone if include_all else standalone & changed))
    return {"mode": "full_core_change" if full else "selective", "tests": tests, "paths": paths}


def changed_files(base: str | None, head: str | None) -> list[str]:
    def git(*args: str) -> list[str]:
        names = subprocess.check_output(["git", *args], cwd=ROOT, text=True)
        return names.rstrip("\0").split("\0") if names else []

    def commit(ref: str) -> str | None:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else None

    end = commit(head or "HEAD")
    if not end:
        raise ValueError(f"Unknown head: {head or 'HEAD'}")
    diff = ("diff", "--name-only", "-z", "--no-renames")
    files: set[str] = set()
    if head is None:
        files.update(git(*diff, "--cached", end, "--"))
        files.update(git(*diff, "--"))
        files.update(git("ls-files", "-z", "--others", "--exclude-standard"))
    if base is None:
        upstream = commit("@{upstream}")
        start = upstream if upstream and upstream != end else commit(end + "^")
    else:
        start = commit(base)
    # A new branch or a force push may have no reachable base. Select the full tree.
    files.update(git(*diff, start, end, "--") if start else git("ls-tree", "-r", "--name-only", "-z", end))
    return sorted(files)


def playwright(tests: list[str], *, discover: bool) -> None:
    if not tests:
        return
    command = ["pnpm", "exec", "playwright", "test", "--forbid-only"]
    filters = [re.escape("/" + file) + "$" for file in tests]
    if discover:
        raw = subprocess.check_output([*command, "--list", "--reporter=json", *filters], cwd=ROOT)
        found = {"e2e/" + suite["file"] for suite in json.loads(raw)["suites"]}
        if found != set(tests):
            raise RuntimeError(f"Playwright discovery mismatch: {found ^ set(tests)}")
    else:
        subprocess.run(["pnpm", "build"], cwd=ROOT, check=True)
        subprocess.run([*command, *filters], cwd=ROOT, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*")
    parser.add_argument("--base")
    parser.add_argument("--head", help="Limit selection to commits, excluding the working tree")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="Verify Playwright discovery without a server")
    mode.add_argument("--run", action="store_true", help="Build and run the selected specs")
    args = parser.parse_args()
    if args.files and (args.head or args.base):
        parser.error("Choose either changed files or a Git range")
    selection = select_tests(args.files or changed_files(args.base, args.head))
    print(json.dumps(selection, indent=2), flush=True)
    if args.run or args.list:
        playwright(selection["tests"], discover=args.list)


if __name__ == "__main__":
    main()
