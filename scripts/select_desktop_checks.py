"""Choose the runner for desktop checks using the same Git range as Playwright."""

import argparse

from select_affected_tests import changed_files

NATIVE_INPUTS = {
    ".github/workflows/ci.yml",
    ".github/workflows/release.yml",
    "scripts/select_desktop_checks.py",
    "scripts/select_affected_tests.py",
    "package.json",
    "frontend/package.json",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
}


def desktop_runner(files: list[str]) -> str:
    if any(path.startswith("clients/desktop/") or path in NATIVE_INPUTS for path in files):
        return "macos"
    if any(path.startswith("frontend/") for path in files):
        return "linux"
    return "none"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    args = parser.parse_args()
    print(f"runner={desktop_runner(changed_files(args.base, args.head))}")
