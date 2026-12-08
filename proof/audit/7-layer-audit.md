# Seven-layer architecture and verification audit (report-only)

Audited against repository `main` after Council Rounds 1..3 hardening with live Frappe v16.56.0 + MariaDB 11.8 Docker stack.

## Layer 1. Shape
- **What we have**:
  - Python `mypy --strict` across all 48 source files (`pyproject.toml` + Frappe stubs in `typings/frappe/`), zero `# type: ignore`.
  - Frontend `vue-tsc --noEmit` with `strict: true`, `noUncheckedIndexedAccess: true`, `exactOptionalPropertyTypes: true`, `noUnusedLocals: true`, zero `@ts-ignore` or `@ts-expect-error`.
  - Deep domain modules under `mailclient/mail/_core/` behind one lazy public facade `mailclient/mail/__init__.py` (ADR-0001, ADR-0002).
  - Single authoritative contract in `mailclient/mail/http/shapes.py` generating `frontend/src/client/contract.json` and `frontend/src/client/generated.ts`.
  - Discriminated unions (`TriageResult`, `UndoResult`, `DraftPatchOutcome`) and frozen dataclasses (`ThreadStateModel`, `TriageUndoToken`, `DraftBlock`).
- **What is missing**:
  - Branded nominal TypeScript types for `ThreadId` vs `DraftId` vs `EmailAccountName`.
  - Live SMTP MTA sink (e.g., Mailpit) integration test (Frappe `Email Queue` RFC 5322 UTF-8 enqueueing and recipient rows are verified in `GP-03` and DB trace replay, without an external SMTP relay container).
- **What is worth adding here**:
  - Branded string IDs in `frontend/src/client/types.ts` (cheap compile-time safety).
  - Optional Mailpit container in `docker/docker-compose.yml` for raw MIME header inspection.

## Layer 2. Static analysis
- **What we have**:
  - `ruff check` (`F, E, W, I, UP, B, RUF, SIM, C4`), `mypy --strict`, `oxlint` (178 rules, 0 warnings/errors in 66 ms), `vue-tsc`, `knip` (0 unused files, exports, or dependencies), and `scripts/generate_contract.py --check` in `make check`.
  - Unbypassable AST and structural guard in `scripts/guard.py` enforcing ADR-0001..0005 (blocks `noqa`, `type: ignore`, `@ts-expect-error`, `test.skip`, transport imports of `_core`, `compose.py` references to `Comment`, raw `fetch` in `webmcp/`, regex imports/literals in `mailclient/` and `frontend/src/policy/`, forbidden `utils`/`helpers` filenames, and fail-closed exact `GP-01..GP-07` golden path registry integrity).
- **What is missing**:
  - Out-of-band CI check requiring human approval when modifying `scripts/guard.py` or `specs/golden-paths.json` (`CODEOWNERS` / branch ruleset).
- **What is worth adding here**:
  - Add `.github/CODEOWNERS` on `scripts/guard.py`, `specs/golden-paths.json`, and `specs/tla/`.

## Layer 3. Tests
- **What we have**:
  - Zero low-signal unit tests; 18 fast Python tests (`0.40 s`) covering Hypothesis fuzzing (320 examples for CRLF, email parsing, thread IDs, Send Seal tamper), XSS/prompt-injection quarantine (9 attack vectors including void-tag hidden-depth regression), cross-language Python-vs-TypeScript differential reducer parity (40 random scenarios), guard self-tests, and changed-file selective test mapping.
  - Vitest `fast-check` property suite (`frontend/src/policy/triage.test.ts`, 100 trials in `8 ms`).
  - Targeted security mutation testing (`scripts/run_mutation_proof.py`, 6/6 mutants killed = 100%).
  - 7 live Playwright E2E golden path tests (`e2e/gp01`..`gp07`) passing in `11.7 s` against real Frappe v16 + MariaDB + Frappe Desk `/app/note` and `/app/todo`.
- **What is missing**:
  - Two-container live Socket.IO event delivery test (`socketio` service + real push without click refresh).
- **What is worth adding here**:
  - Start the `socketio` service in `docker/docker-compose.yml` and assert live push delivery in `GP-04`.

## Layer 4. Formal verification
- **What we have**:
  - 7 TLA+ specs (`specs/tla/GP01`..`GP07`) checked by real TLC 2026.12.06, each paired with a passing `.cfg` AND an intentionally broken `_broken.cfg` proven to fail TLC with an invariant violation (`proof/tla/tla-results.json`).
  - SHA-256 drift lock (`specs/drift-lock.json`) enforced in `scripts/verify_specs.py`.
  - Real Frappe MariaDB write-trace replay (`scripts/verify_db_traces.py`, 44 real DB writes across `GP-01..GP-07` including `ReleaseSealedDraft` + `Email Queue` check, 0 invariant violations).
- **What is missing**:
  - Formal TLC trace-file replay (`-loadTrace`) directly inside Java TLC in addition to the Python invariant replay.
- **What is worth adding here**:
  - Keep Python replay for sub-second CI speed; add TLC trace-spec export when state machines grow beyond 7 modules.

## Layer 5. Runtime
- **What we have**:
  - Boundary validation and untrusted external content quarantine (`content_trust: "untrusted_external"`, hidden CSS stripping, `nh3` + `DOMPurify`).
  - Built-in client frame-timing telemetry (`window.mailclientPerf`) gated in CI/E2E at `p95 < 50 ms` (measured `p50 = 7.2 ms`, `p95 = 15.0 ms` in `proof/perf/latency-budget.json`).
  - Per-user isolated IndexedDB local-first cache + causal pending-op serialization for optimistic undo + transactional `Mail Event Log` delta stream.
- **What is missing**:
  - Runtime feature flags (`Mail Client Settings` singleton) for gradual rollout of allowlisted agent auto-actions.
- **What is worth adding here**:
  - Keep per-user/account `Mail Agent Policy` as the single policy mechanism (avoids duplicate flag sources).

## Layer 6. Loop
- **What we have**:
  - One-command local checks (`make check`, `13 s`) and full proof regeneration (`make prove`).
  - Reproducible Frappe v16 + MariaDB 11.8 + Redis 7.4 Docker sandbox (`docker/docker-compose.yml`).
  - Changed-file-to-golden-path selective E2E runner (`scripts/select_affected_tests.py`).
  - GitHub Actions CI workflow (`.github/workflows/ci.yml`).
- **What is missing**:
  - Containerized E2E job inside `.github/workflows/ci.yml` (currently CI runs all fast static/formal/fuzz/mutation checks without pulling a 7 GB Frappe image).
- **What is worth adding here**:
  - Dedicated nightly E2E workflow using published Frappe v16 image.

## Layer 7. Agent judgment
- **What we have**:
  - Empirically pruned root `AGENTS.md` (941 bytes), concise ADRs (`ADR-0001..0005`), blinded 3-condition ablation eval (`proof/audit/prose-ablation-eval.md` + 9 extracted replicate logs in `proof/audit/prose-ablation-transcripts.json`), and append-only decision trail (`proof/decisions.tsv`).
- **What is missing**:
  - Nothing urgent; every recurring failure mode (including C3's regex literal in `policy/`) was converted to a lint rule in `scripts/guard.py`.
- **What is worth adding here**:
  - Re-run the ablation eval whenever `AGENTS.md` grows above 1,500 bytes.

## Ranked implementation list (cheapest win first)

1. Brand semantic ID types (`ThreadId`, `DraftId`, `AccountName`) in `frontend/src/client/types.ts` (20 min).
2. Add `.github/CODEOWNERS` for `scripts/guard.py`, `specs/golden-paths.json`, and `specs/tla/` (10 min).
3. Add Mailpit SMTP sink container to `docker/docker-compose.yml` to assert raw MIME headers and absence of internal comments on the wire (45 min).
4. Wire live `socketio` service in E2E `GP-04` for push-without-refresh multiplayer assertions (60 min).
5. Add nightly GitHub Actions E2E job against Frappe v16 Docker image (60 min).
