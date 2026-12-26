import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("paths", "runner"),
    [
        ([], "none"),
        (["mailclient/mail/api.py"], "none"),
        (["frontend/src/App.vue"], "linux"),
        (["frontend/src/App.vue", "clients/desktop/src-tauri/src/lib.rs"], "macos"),
        (["clients/desktop/bin/frappe-mail-mcp.mjs"], "macos"),
        (["frontend/package.json"], "macos"),
        (["pnpm-lock.yaml"], "macos"),
        ([".github/workflows/ci.yml"], "macos"),
    ],
)
def test_desktop_runner(paths: list[str], runner: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from select_desktop_checks import desktop_runner

    assert desktop_runner(paths) == runner


def test_unknown_base_runs_native_checks() -> None:
    output = subprocess.check_output(
        [sys.executable, "scripts/select_desktop_checks.py", "--base", "0" * 40, "--head", "HEAD"], text=True
    )
    assert output.strip() == "runner=macos"
