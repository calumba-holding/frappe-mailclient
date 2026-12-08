"""Self-tests proving unbypassable ADR guards and selective changed-file test mapping."""

from __future__ import annotations

from pathlib import Path

from scripts.guard import check_python_file, run_all_guards, scan_js_comments_and_skips
from scripts.select_affected_tests import select_tests


def test_repo_guards_clean_and_catch_suppressions_and_leaks(tmp_path: Path) -> None:
    assert run_all_guards() == []

    bad_py = tmp_path / "mailclient/mail/http/bad_route.py"
    bad_py.parent.mkdir(parents=True)
    bad_py.write_text(
        "from mailclient.mail._core.accounts import list_user_accounts  # noqa: F401\n",
        encoding="utf-8",
    )
    # Test relative path behavior by monkeypatching ROOT temporarily
    import scripts.guard as guard_mod

    orig_root = guard_mod.ROOT
    try:
        guard_mod.ROOT = tmp_path
        py_violations = check_python_file(bad_py)
        adrs = {v.adr for v in py_violations}
        assert "ADR-0001" in adrs
        assert "ADR-0004" in adrs

        bad_compose = tmp_path / "mailclient/mail/_core/compose.py"
        bad_compose.parent.mkdir(parents=True)
        bad_compose.write_text("from mailclient.mail._core import comments\n", encoding="utf-8")
        compose_violations = check_python_file(bad_compose)
        assert any(v.adr == "ADR-0005" for v in compose_violations)

        bad_ts = tmp_path / "e2e/bad.spec.ts"
        bad_ts.parent.mkdir(parents=True)
        bad_ts.write_text("// @ts-expect-error\ntest.skip('broken', () => {});\n", encoding="utf-8")
        js_violations = scan_js_comments_and_skips(bad_ts)
        assert len(js_violations) >= 2
        assert all(v.adr == "ADR-0004" for v in js_violations)
    finally:
        guard_mod.ROOT = orig_root


def test_changed_file_selector_stays_fast_on_single_path_and_full_on_core() -> None:
    single = select_tests(["mailclient/mail/_core/links.py"])
    assert single["mode"] == "selective"
    assert single["paths"] == ["GP-05"]
    assert single["tests"] == ["e2e/gp05-doctype-activity-log.spec.ts"]

    unrelated = select_tests(["README.md"])
    assert unrelated["mode"] == "selective"
    assert unrelated["tests"] == []

    core = select_tests(["mailclient/mail/_core/triage_policy.py"])
    assert core["mode"] == "full_core_change"
    assert isinstance(core["tests"], list)
    assert len(core["tests"]) == 7
