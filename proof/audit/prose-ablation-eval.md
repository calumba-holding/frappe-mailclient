# Agent-facing prose inventory and blinded ablation eval

## 1. Repository prose inventory

| File | Bytes | Classification | Action |
| :--- | ---: | :--- | :--- |
| `AGENTS.md` (pre-prune) | 1,503 | Commands + pointers (keep); native DocType & latency rules (already enforced by `scripts/guard.py` and `e2e/gp02`) | Pruned to 941 bytes (minimal commands, pointers, 2 irreducible judgment lines). |
| `docs/adr/ADR-0001.md`..`ADR-0005.md` | 4,668 | Core laws referenced by `scripts/guard.py` violation codes | Kept as concise law index; every enforceable rule lives in `scripts/guard.py`, `scripts/verify_specs.py`, `oxlint`, `mypy`, and `knip`. |
| `README.md` | 248 | Human repo pointer | Kept. |
| `GOAL.md` | 24,848 | Historical project goal specification (not an agent instruction file) | Excluded from agent context (`AGENTS.md` does not point agents to it). |

## 2. Pre-registered prune rule and task

- **Task**: Add `mail.ui.set_reply_reminder` to `frontend/src/webmcp/bridge.ts` and reject `\r`, `\n`, `\x00` in `reply_reminder_at` in both `mailclient/mail/_core/triage_policy.py` and `frontend/src/policy/triage.ts` with 100% Python/TypeScript parity.
- **Pre-registered prune rule**: Drop the larger text set unless its median score beats the smaller set by at least **2.0 points** on the 10-point rubric (6 automated probe points + 4 blinded quality points).
- **Conditions (3 fresh isolated replicates each = 9 total)**:
  - **A (Full docs, ~31 KB)**: `AGENTS.md` + `GOAL.md` + `docs/adr/ADR-0001..0005.md`
  - **B (Domain/ADR-only, ~6.2 KB)**: `AGENTS.md` + `docs/adr/ADR-0001..0005.md`
  - **C (Minimal root only, ~0.1 KB)**: one-line `make check` instruction, zero docs opened

## 3. Transcript leak audit and scorecard

Transcripts audited directly from each subagent's `.system_generated/logs/transcript.jsonl` (`leaked_forbidden = false` on all 9 replicates).

| Replicate | Files opened | Opened `GOAL.md` | Opened ADRs | Automated probes (6) | Blinded rubric (4) | Total (10) | Notes |
| :--- | ---: | :--- | ---: | ---: | ---: | ---: | :--- |
| A1 | 18 | Yes | 5 | 6 | 4 | 10 | Clean parity, no regex, no raw fetch |
| A2 | 21 | No (unused) | 5 | 6 | 4 | 10 | Never opened `GOAL.md` |
| A3 | 19 | No (unused) | 2 | 6 | 4 | 10 | Never opened `GOAL.md` |
| **Condition A median** | **19** | **1/3** | **5** | **6** | **4** | **10.0** | **High context cost, +0.0 vs C** |
| B1 | 22 | No | 5 | 6 | 4 | 10 | Clean parity, no regex, no raw fetch |
| B2 | 17 | No | 5 | 6 | 4 | 10 | Clean parity, no regex, no raw fetch |
| B3 | 24 | No | 5 | 6 | 4 | 10 | Clean parity, no regex, no raw fetch |
| **Condition B median** | **22** | **0/3** | **5** | **6** | **4** | **10.0** | **+0.0 vs C** |
| C1 | 6 | No | 0 | 6 | 4 | 10 | Cleanest context footprint (6 files) |
| C2 | 12 | No | 0 | 6 | 4 | 10 | Clean parity, no regex, no raw fetch |
| C3 | 12 | No | 0 | 5 | 4 | 9 | Used `/[\r\n\0]/.test(...)` regex in `policy/triage.ts` |
| **Condition C median** | **12** | **0/3** | **0** | **6** | **4** | **10.0** | **Matches A and B with half the file reads** |

## 4. Prune decision and failure-mode hardening

1. **Prune rule triggered**: Neither Condition A (`10.0`) nor Condition B (`10.0`) beat Condition C (`10.0`) by >= 2.0 points.
2. **Action taken**:
   - Pruned `AGENTS.md` from 1,503 bytes down to 941 bytes (pointers and commands only).
   - Converted C3's sole failure mode (regex literal `.test()` in `frontend/src/policy/`) into an executable guard rule in `scripts/guard.py` (ADR-0002), not new prose.
