"""Model results can be shared, but owner drift and failed controls must never be skipped."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import check_specs

    monkeypatch.setattr(check_specs, "CACHE", tmp_path / "passed")
    monkeypatch.setattr(check_specs.subprocess, "check_output", lambda *_a, **_kw: "java-17")
    return check_specs


def test_reuse_requires_both_suites_and_current_owner_lock(
    runner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[str] = []
    results = iter([0, 1, 0, 0, 0, 0])

    def run(cmd: list[Any], **kwargs: Any) -> Any:
        runs.append(cmd[1].name)
        return SimpleNamespace(returncode=next(results))

    monkeypatch.setattr(runner.subprocess, "run", run)
    assert runner.check(fresh=False) == 1
    assert not runner.CACHE.exists()
    assert runner.check(fresh=False) == 0
    assert runner.check(fresh=False) == 0
    assert runner.check(fresh=True) == 0
    assert runs == ["verify_specs.py", "verify_negative_specs.py"] * 3

    monkeypatch.setattr(runner, "verify_drift_lock", lambda _: ["owner changed"])
    assert runner.check(fresh=False) == 1
    runner.CACHE.unlink()
    assert runner.check(fresh=False) == 1


def test_key_includes_controls_verifiers_and_java(runner: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    original = runner.sha256_file
    before = runner.fingerprint()
    for path in [
        "scripts/ensure-tla.sh",
        "scripts/verify_negative_specs.py",
        "scripts/verify_specs.py",
        "specs/golden-paths.json",
        "specs/tla/GP03_SealedSend.tla",
        "specs/tla/negative/GP03_SealedSend_no_recovery.cfg",
    ]:
        monkeypatch.setattr(
            runner, "sha256_file", lambda p, path=path: "changed" if p == runner.ROOT / path else original(p)
        )
        assert runner.fingerprint() != before
    monkeypatch.setattr(runner, "sha256_file", original)
    monkeypatch.setattr(runner.subprocess, "check_output", lambda *_a, **_kw: "java-21")
    assert runner.fingerprint() != before


def test_concurrent_edit_never_seeds_cache(runner: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    keys = iter(["before", "after"])
    monkeypatch.setattr(runner, "fingerprint", lambda: next(keys))
    monkeypatch.setattr(runner.subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=0))
    assert runner.check(fresh=False) == 1
    assert not runner.CACHE.exists()
