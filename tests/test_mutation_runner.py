from pathlib import Path
from subprocess import CompletedProcess

import pytest

from scripts import run_mutation_proof as runner


@pytest.mark.parametrize(
    ("status", "event", "expected"),
    [(1, "<failure/>", 0), (1, "<error/>", 1), (2, "", 1), (0, "", 1)],
)
def test_mutation_runs_in_snapshot_and_keeps_concurrent_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, event: str, expected: int
) -> None:
    target = tmp_path / "mailclient/source.py"
    target.parent.mkdir()
    target.write_text("original")
    (tmp_path / "mailclient/__pycache__").mkdir()
    (tmp_path / "mailclient/public").mkdir()
    (tmp_path / "mailclient/public/app.js").write_text("asset")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_fuzz_and_security.py").write_text("")
    (tmp_path / "pyproject.toml").write_text("")
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "REPORT_PATH", tmp_path / "report.json")
    monkeypatch.setattr(
        runner, "MUTANTS", [("sample", "test_example", "mailclient/source.py", "original", "changed")]
    )

    def invoke(cmd: list[str], *, cwd: Path, **_kwargs: object) -> CompletedProcess[str]:
        assert (cwd / "mailclient/source.py").read_text() == "changed"
        assert not (cwd / "mailclient/public").exists()
        assert not (cwd / "mailclient/__pycache__").exists()
        assert target.read_text() == "original"
        target.write_text("edited during run")
        xml = next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--junitxml="))
        Path(xml).write_text(f"<testsuite><testcase>{event}</testcase></testsuite>")
        return CompletedProcess(cmd, status, "", "")

    monkeypatch.setattr(runner.subprocess, "run", invoke)
    assert runner.main() == expected
    assert target.read_text() == "edited during run"
