# Frappe Mailclient

Frappe v16 email client.

## Done

Run `make check` and affected Playwright E2E tests (`uv run python scripts/select_affected_tests.py`).

## Truth

- Golden paths: `specs/golden-paths.json` (`GP-01`..`GP-07`)
- Formal specs and drift lock: `specs/tla/`, `specs/drift-lock.json`
- Laws: `docs/adr/ADR-0001.md`..`ADR-0005.md`
- Proof ledger: `proof/manifest.json`

## Commands

- `make check`: guards, TLC specs + broken configs + drift lock, negative and witness configs (`specs/tla/negative/`), ruff, mypy, vue-tsc, oxlint, knip, pytest, vitest
- `make prove`: full check, mutation proof, MariaDB trace replay, 7 E2E tests, manifest
- `uv run python scripts/generate_contract.py`: regenerate `contract.json` and `generated.ts`
- `uv run python scripts/verify_specs.py --update-lock`: refresh drift lock after spec update

## Judgment

- Push small atomic Conventional Commits directly to `main`.
- Read and follow [DESIGN.md](DESIGN.md) before designing, implementing or reviewing UI.
- Inspect live rendered UI in local Chromium (`http://mailclient.localhost:18000/mailclient`) on UI changes.
