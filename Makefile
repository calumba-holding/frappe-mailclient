.PHONY: check prove specs e2e db-trace mutation clean-proof

check:
	uv run python scripts/guard.py
	uv run python scripts/generate_contract.py --check
	uv run python scripts/verify_specs.py
	uv run ruff check mailclient scripts tests
	uv run mypy
	pnpm typecheck
	pnpm lint
	pnpm knip
	uv run pytest
	pnpm test:frontend

specs:
	uv run python scripts/verify_specs.py

db-trace:
	uv run python scripts/verify_db_traces.py

mutation:
	uv run python scripts/run_mutation_proof.py

e2e:
	pnpm build
	pnpm test:e2e

prove: check mutation db-trace e2e
	uv run python scripts/build_proof_manifest.py
