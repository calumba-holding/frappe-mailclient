.PHONY: verify check prove specs e2e db-trace mutation clean-proof release-check release-patch release-minor release-major

check:
	uv run python scripts/guard.py
	uv run python scripts/generate_contract.py --check
	uv run python scripts/release.py --check
ifeq ($(filter specs,$(MAKECMDGOALS)),)
	uv run python scripts/check_specs.py $(if $(filter prove,$(MAKECMDGOALS)),--fresh)
endif
	uv run ruff check mailclient scripts tests
	uv run mypy
	pnpm typecheck
	pnpm lint
	pnpm knip
	uv run pytest
	pnpm test:frontend

verify: check
	uv run python scripts/select_affected_tests.py --run

specs:
	uv run python scripts/check_specs.py --fresh

db-trace:
	uv run python scripts/verify_db_traces.py

mutation:
	uv run python scripts/run_mutation_proof.py

e2e:
	pnpm build
	pnpm test:e2e

prove: check $(filter specs,$(MAKECMDGOALS)) mutation db-trace e2e
	uv run python scripts/build_proof_manifest.py

release-check:
	uv run python scripts/release.py --check

release-patch:
	uv run python scripts/release.py bump patch --commit-tag

release-minor:
	uv run python scripts/release.py bump minor --commit-tag

release-major:
	uv run python scripts/release.py bump major --commit-tag
