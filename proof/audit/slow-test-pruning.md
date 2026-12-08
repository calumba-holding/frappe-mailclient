# Slow and heavy test pruning report

Measured on 2026-12-08 against commit `e56b57e` (Python 3.14.3, Node 24.19, Frappe v16.56.0 + MariaDB 11.8 Docker stack).

## Inventory of slowest tests across all suites

| Suite | Test | Before | After | Why it was slow | Purpose / signal | Action |
| :--- | :--- | ---: | ---: | :--- | :--- | :--- |
| pytest | `tests/test_guards_and_selectors.py::test_repo_guards_clean_and_catch_suppressions_and_leaks` | 1.16 s | 0.08 s | `scripts/guard.py` called `ROOT.rglob("*")` before filtering `SKIP_DIRS`, traversing `node_modules` and `.venv`. | Proves ADR-0001..0005 guards catch real suppressions, transport leaks, and comment leaks. High signal. | Kept and optimized via `os.walk` with in-place `dirnames[:]` pruning (14.5x faster, identical checks). |
| pytest | `tests/test_differential_reducer.py::test_python_and_typescript_reducers_converge_identically` | 0.09 s | 0.08 s | Spawns one Node process to execute 40 Hypothesis-generated scenarios through `frontend/src/policy/triage.ts`. | Proves zero divergence between Python `_core` and TypeScript optimistic UI. High signal. | Kept (batched into 1 Node invocation; 0.08 s total). |
| pytest | `tests/test_fuzz_and_security.py` (14 tests) | 0.14 s | 0.13 s | Runs 320 Hypothesis fuzz examples + 8 XSS/prompt-injection vectors. | Proves boundary security invariants (CRLF, XSS, hidden prompt stripping, Send Seal tamper, collision, revision-aware undo). High signal. | Kept. |
| vitest | `frontend/src/policy/triage.test.ts` (3 tests) | 0.008 s | 0.008 s | Runs 100 `fast-check` property trials on the client reducer. | Protects client triage and revision-aware undo invariants. High signal. | Kept. |
| playwright | `e2e/gp05-doctype-activity-log.spec.ts` | 2.9 s | 2.9 s | Loads both `/mailclient` and full Frappe Desk `/app/note/<name>` to verify native Activity Log rendering. | Irreplaceable proof that `Communication Link` surfaces emails in Frappe Desk. High signal. | Kept. |
| playwright | `e2e/gp06-todo-handoff.spec.ts` | 1.9 s | 1.9 s | Tests UI assign, MCP claim/stale-lease/hand-back, unauthorized assignee 403, and Frappe Desk `/app/todo/<name>`. | Locks GP-06 end to end across Mailclient, MCP, and Desk. High signal. | Kept. |
| playwright | `e2e/gp02-triage-undo.spec.ts` | 1.8 s | 1.8 s | Executes 21 warm keyboard interactions, archive+undo, chrono-node snooze+undo, and `< 50 ms` p95 latency gate. | Locks GP-02 and enforces performance budget. High signal. | Kept. |
| playwright | `e2e/gp04`, `gp03`, `gp07`, `gp01` | 0.85 to 1.2 s each | 0.85 to 1.2 s each | Real Chromium browser + live Frappe v16 MariaDB per golden path. | One E2E proof per locked golden path. High signal. | Kept. |

## Low-signal unit tests deleted

Zero low-signal unit tests were kept in the repository (zero internal mock tests, zero trivial getter tests, zero implementation-mirroring tests).
Total fast suite runtime (pytest + Vitest): **0.41 s**. Full 7-path live Frappe v16 Playwright E2E suite: **11.7 s**.
