"""Self-tests proving unbypassable ADR guards and selective changed-file test mapping."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import guard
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
    assert len(core["paths"]) == 7
    assert "e2e/imap-folders.spec.ts" in core["tests"]


@pytest.mark.parametrize(
    ("path", "body", "adr"),
    [
        ("mailclient/mail/framework.py", "from ._core import accounts", "ADR-0001"),
        ("mailclient/mail/jobs.py", "from . import _core", "ADR-0001"),
        ("mailclient/mail/http/route.py", "from mailclient.mail import _core as private", "ADR-0001"),
        ("mailclient/mail/mcp/server.py", "import frappe as f\nf.get_doc('ToDo', 'x').save()", "ADR-0001"),
        ("mailclient/mail/http/route.py", "from frappe import db as d\nd.commit()", "ADR-0001"),
        ("mailclient/mail/framework.py", "frappe.db.set_value('ToDo', 'x', 'status', 'Closed')", "ADR-0001"),
        ("mailclient/mail/_core/compose.py", "from . import comments", "ADR-0005"),
        ("mailclient/mail/_core/compose.py", "import mailclient.mail._core.comments as notes", "ADR-0005"),
        ("tests/test_bad.py", "def test_something(): pytest.skip('later')", "ADR-0004"),
        ("tests/test_bad.py", "@unittest.skip('later')\nclass TestCase: pass", "ADR-0004"),
        ("e2e/example.spec.ts", "test.describe.only ('incomplete', () => {});", "ADR-0004"),
        ("frontend/src/example.test.ts", "it.skip.each([1])('invalid', () => {});", "ADR-0004"),
        ("frontend/src/policy/example.ts", "const value = /x/.test(input)", "ADR-0002"),
        ("frontend/src/webmcp/tool.ts", "await fetch('/x')", "ADR-0001"),
    ],
)
def test_guard_rejects_bypasses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, body: str, adr: str
) -> None:
    monkeypatch.setattr(guard, "ROOT", tmp_path)
    source = tmp_path / path
    source.parent.mkdir(parents=True)
    source.write_text(body, encoding="utf-8")
    check = check_python_file if source.suffix == ".py" else scan_js_comments_and_skips
    assert {v.adr for v in check(source)} == {adr}


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("entry_point", []),
        ("state_changes", []),
        ("owner_files", []),
        ("owner_files", ["mailclient"]),
        ("owner_files", ["missing.py"]),
        ("owner_files", ["/etc/hosts"]),
        ("tla_cfg", 42),
    ],
)
def test_registry_requires_real_artifacts(monkeypatch: pytest.MonkeyPatch, field: str, bad: object) -> None:
    registry = json.loads((guard.ROOT / "specs/golden-paths.json").read_text())
    registry["paths"][0][field] = bad
    monkeypatch.setattr(Path, "read_text", lambda *args, **kwargs: json.dumps(registry))
    violations = guard.check_golden_path_registry()
    assert len(violations) == 1
    assert "GP-01" in violations[0].message and field in violations[0].message


def test_native_records_remain_links() -> None:
    links = {
        "email_account": "Email Account",
        "todo_name": "ToDo",
        "root_communication": "Communication",
        "sent_communication": "Communication",
    }
    found = set()
    for path in (guard.ROOT / "mailclient/mail/doctype").glob("*/*.json"):
        schema = json.loads(path.read_text())
        assert schema["name"] not in {*links.values(), "User Email", "Communication Link", "Comment"}
        for field in schema["fields"]:
            name = field["fieldname"]
            if name in links:
                assert field["fieldtype"] == "Link" and field["options"] == links[name], path
                found.add(name)
    assert found == links.keys()


def test_selector_covers_broken_controls_and_shared_browser_code() -> None:
    assert select_tests(["specs/tla/GP02_TriageAndUndo_broken.cfg"])["paths"] == ["GP-02"]
    specs = {p.relative_to(guard.ROOT).as_posix() for p in (guard.ROOT / "e2e").glob("*.spec.ts")}
    for path in ["frontend/src/App.vue", "frontend/src/index.css", "e2e/support.ts"]:
        assert set(select_tests([path])["tests"]) == specs
    assert select_tests(["mailclient/mail/_core/imap_sync.py"])["tests"] == ["e2e/imap-folders.spec.ts"]


def test_selector_range_and_working_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from scripts import select_affected_tests as selector

    monkeypatch.setattr(selector, "ROOT", tmp_path)

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "user.email=test@example.com", "-c", "user.name=Test", *args],
            cwd=tmp_path,
            text=True,
        ).strip()

    git("init", "--quiet")
    for name in ("original", "first", "second"):
        (tmp_path / name).write_text(name)
        git("add", name)
        git("commit", "-qm", name)
    git("mv", "first", "renamed")
    (tmp_path / "second").unlink()
    (tmp_path / "new file").touch()
    assert selector.changed_files("HEAD~2", "HEAD") == ["first", "second"]
    assert selector.changed_files("0" * 40, "HEAD") == ["first", "original", "second"]
    assert selector.changed_files("HEAD", None) == ["first", "new file", "renamed", "second"]


def test_no_selection_never_runs_every_test(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import select_affected_tests as selector

    monkeypatch.setattr(selector.subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected command"))
    selector.playwright([], discover=False)
    selector.playwright([], discover=True)
