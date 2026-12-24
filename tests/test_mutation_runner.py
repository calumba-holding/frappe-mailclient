import importlib.util
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from scripts import run_mutation_proof as runner


@pytest.mark.parametrize(
    ("status", "event", "expected"),
    [(1, "<failure/>", 0), (1, "<error/>", 1), (2, "", 1), (0, "", 1)],
)
def test_mutation_requires_test_failure_and_restores_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, event: str, expected: int
) -> None:
    target = tmp_path / "source.py"
    target.write_text("original")
    cached = Path(importlib.util.cache_from_source(str(target)))
    cached.parent.mkdir()
    cached.write_bytes(b"stale")
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "REPORT_PATH", tmp_path / "report.json")
    monkeypatch.setattr(runner, "MUTANTS", [("sample", "test_example", target.name, "original", "changed")])

    def invoke(cmd: list[str], **_kwargs: object) -> CompletedProcess[str]:
        assert target.read_text() == "changed"
        assert not cached.exists()
        assert "-B" in cmd
        assert cmd[-1] == "tests/test_fuzz_and_security.py::test_example"
        xml = next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--junitxml="))
        Path(xml).write_text(f"<testsuite><testcase>{event}</testcase></testsuite>")
        return CompletedProcess(cmd, status, "", "")

    monkeypatch.setattr(runner.subprocess, "run", invoke)
    assert runner.main() == expected
    assert target.read_text() == "original"
