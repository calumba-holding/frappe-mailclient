# Frappe Mailclient

Keyboard-first, collaborative, AI-native email client built as a Frappe v16 app.

## Done predicate

A change is done only when `make check` passes (guards, TLA+ specs + broken configs + drift lock, `ruff`, `mypy --strict`, `vue-tsc`, `oxlint`, `knip`, pytest fuzz/differential suite, Vitest property suite) and affected Playwright E2E tests pass against the live Frappe v16 stack (`docker compose -f docker/docker-compose.yml up -d`).

## Where truth lives

- Golden path registry: `specs/golden-paths.json` (`GP-01` through `GP-07`)
- Formal specs and drift lock: `specs/tla/` and `specs/drift-lock.json`
- Architectural laws: `docs/adr/ADR-0001.md` through `docs/adr/ADR-0005.md`
- Reproducible proof ledger: `proof/` and `proof/manifest.json`

## Commands

- Full static, formal, and fast test gate: `make check`
- Regenerate API/MCP/TS contract: `uv run python scripts/generate_contract.py`
- Update drift lock after verified spec change: `uv run python scripts/verify_specs.py --update-lock`
- Select affected E2E tests for changed files: `uv run python scripts/select_affected_tests.py`
- Run full proof bundle: `make prove`

## Irreducible engineering judgment

- Prefer native Frappe DocTypes (`Email Account`, `User Email`, `Communication`, `Communication Link`, `ToDo`, `Comment`) over parallel tables.
- Keep UI interactions under 50 ms locally and inspect live rendered screens before shipping UI changes.
- Commit small atomic Conventional Commits directly to `main`.
