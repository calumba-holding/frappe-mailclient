# Council Review Scorecard

Independent cross-provider reviews run read-only against committed `main` revisions.

| Reviewer | Model | Round 1 (`e56b57e`) | Round 2 (`a4891e4`) | Round 3 (`fa071fb`) | Status |
|---|---|---|---|---|---|
| Claude Opus 5.5 | `claudeAgent/claude-opus-5-5` (high) | 5/10 (block) | 7/10 (block: R2-1 TOCTOU) | **8.5/10 (SHIP)** | Approved; R3-1, R3-2, R3-4 fixed in follow-up pass |
| GPT-6.2 Sol | `codex/gpt-6.2-sol` (high) | 4/10 (block) | 6/10 (block) | **7/10** + 4 final fixes applied | All 4 remaining edge items fixed in follow-up pass |

## Round 1 -> Round 3 Fix Summary

- **Outbound delivery & concurrency**: Added real RFC 5322 UTF-8 `EmailMessage` (with `Date`, `In-Reply-To`, `References`, `To`/`Cc`, envelope-only `Bcc`) enqueued into Frappe `Email Queue`, `FOR UPDATE` locked row state reads, and per-draft commit/rollback isolation in `jobs.py` (clears `after_commit` realtime hooks on failure).
- **Send Seal & agent policy enforcement**: Forced `via="mcp"` on API-key requests, blocked API-key/agent callers on `seal_and_send`/`release_send`/`cancel_send`/`decide_proposal`, enforced `check_op_policy` across all write operations (`triage`, `undo_triage`, `patch_draft_block`, `create_or_update_draft`, `link_doctype`, `unlink_doctype`, `execute_doctype_verb`, `create_thread_todo`, `update_todo_status`, `add_internal_comment`), diverted agent edits on human drafts into `Mail Proposal`, blocked agent edits on `queued_undo` drafts, added `expected_payload_sha256` TOCTOU verification on `seal_and_send`, and preserved `draft_id`/`cc`/`bcc` and targeted `undo_triage` on proposal approval.
- **Cross-mailbox & UI isolation**: Deterministic SHA-256 fallback thread IDs with legacy fallback lookup and `email_account` ownership checks in `conversations.py`, void-tag hidden-depth fix in `sanitize.py`, per-user IndexedDB isolation with plain-object cloning and `thread_id`-based rollback in `stores/mail.ts`.
- **Realtime & delta consistency**: Lock-free MariaDB `SEQUENCE` (`frappe.db.get_next_sequence_val`), no DDL inside retry loops, `op_id` deduplication in `realtime.ts`, and 64-seq overlap window with `seen_op_ids` across HTTP and MCP `get_deltas`.
- **Verification & guards**: Fail-closed SHA-256 check pinned to TLA+ `v1.8.0`, exact unique `GP-01..GP-07` check in `guard.py`, `generate_contract.py --check` in `Makefile` and GitHub Actions CI, exported 9 ablation subagent transcript logs (`proof/audit/prose-ablation-transcripts.json`, 0 leaks), and verified live R2-1 TOCTOU + zero-500 multiplayer assertions in Playwright E2E.
