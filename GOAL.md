# Goal: Frappe Mailclient

Build a keyboard-first, collaborative, AI-native email client as a Frappe v16 app (`mailclient`) in this repository (`https://github.com/pasogott/frappe-mailclient`).
Target Superhuman-level speed and ergonomics while operating natively on existing Frappe `Email Account`, `Communication`, `Communication Link`, and `ToDo` records.

Git workflow: commit small atomic changes using Conventional Commits and push directly to `main`.

## 1. Product requirements

### 1.1 Frappe v16 native email accounts and permissions
- Use existing Frappe `Email Account` records configured on the site (IMAP, SMTP, OAuth, Frappe Mail, Gmail, Outlook, custom servers). Do not create a parallel shadow account table.
- Automatically expose to each logged-in Frappe `User` only the `Email Account` records granted to them via `User.user_emails` (`User Email` child table), `Email Account` DocType permissions, and `User Permission` rules.
- Enforce account access exclusively on the server for every read, search, triage, draft, send, realtime room join, MCP call, and WebMCP action.
- Read and write email items against Frappe `Communication` (`communication_medium = "Email"`), synchronizing with Frappe incoming email sync and `Communication` document hooks (`after_insert`, `on_update`, `on_trash`).
- Send outbound mail through Frappe's configured outgoing `Email Account` pipeline with valid RFC 5322 threading headers (`Message-ID`, `In-Reply-To`, `References`), account signatures, and attachments.

### 1.2 Superhuman-grade UI and speed
- Sub-50 ms local interaction latency for list navigation, opening cached conversations, archiving, starring, pinning, snoozing, and command palette filtering.
- Local-first frontend architecture using IndexedDB caching, optimistic mutations with server reconciliation and undo toast, conversation prefetching on selection/hover, and virtualized conversation rows (`@tanstack/vue-virtual`).
- Full keyboard-first control:
  - Navigation: `j`/`k` next/previous conversation, `Enter` open, `Esc` back/close, `g i` Inbox, `g s` Sent, `g d` Drafts, `g z` Snoozed, `g a` All Inboxes, `g t` Assigned ToDos.
  - Triage: `e` Archive/Done, `h` Snooze (natural-language time parsing via `chrono-node`), `Shift+H` Reply Reminder ("No reply yet"), `p` Pin in folder, `s` Star, `Shift+I` mark read, `Shift+U` mark unread, `#` Move to Trash, `z` Undo last filing action.
  - Authoring and collaboration: `c` Compose, `r` Reply, `a` Reply all, `f` Forward, `Cmd/Ctrl+Enter` Send (with configurable Undo Send window), `l` Link DocType, `t` Assign ToDo, `m` Internal team comment, `/` Instant search, `Cmd/Ctrl+K` Command Palette.
- Core inbox features:
  - Unified All Inboxes view plus per-account switching and Split Inbox categories (Primary, Updates, custom splits).
  - Snooze with timed return to Inbox as unread and automatic wake-up when a new reply arrives.
  - Reply Reminders on sent messages that resurface the conversation if no external reply arrives before the deadline.
  - Safe HTML email rendering using `dompurify` inside an isolated iframe/shadow boundary with remote-image controls and attachment preview.
  - Snippets/templates and scheduled send.

### 1.3 Multiplayer collaboration
- Live conversation presence via Frappe Socket.IO (`realtime/handlers.js` following `frappe/helpdesk`):
  - Gate every room join with server-side permission checks and race-safe join/leave tracking.
  - Show who is viewing a conversation and who is actively drafting a reply.
  - Warn before sending if another teammate is actively typing a reply or if a new reply arrived while composing (collision detection).
- Internal team comments and `@mentions` scoped to Frappe Users on any conversation. Internal comments never leak into outbound email bodies or headers.
- Live push updates across clients when a teammate archives, snoozes, links a DocType, adds a comment, or updates a ToDo.

### 1.4 DocType linking and Frappe Activity Log
- Link any conversation or message to one or more Frappe DocTypes (for example `Lead`, `CRM Deal`, `Customer`, `Issue`, `Project`, `Sales Order`, or any DocType the user may access).
- Persist links on `Communication.timeline_links` (`Communication Link` child table with `link_doctype`, `link_name`, `communication_date`) and primary `reference_doctype`/`reference_name` when appropriate, verified by `frappe.has_permission`.
- Linked messages appear natively in the linked DocType's Frappe Desk Activity Log / Timeline with zero manual duplication.
- Display a right-hand context pane in the mail client showing linked DocTypes, key summary fields, quick navigation to Desk, and one-keystroke (`l`) search-and-link.

### 1.5 Collaborative ToDo task assignment
- Create, assign, reassign, prioritize (`High`, `Medium`, `Low`), schedule (`date`), and close/reopen native Frappe `ToDo` records linked to conversations (`reference_type = "Communication"`) or linked business DocTypes.
- Synchronize with Frappe Desk assignments (`allocated_to`, `assigned_by`, `frappe.desk.form.assign_to`) so assigned tasks appear in both the mail client and Frappe Desk's native ToDo view and notification bell.
- Provide a dedicated "Assigned to me" / "Team ToDos" view and inline task strip inside each conversation with real-time updates.

### 1.6 AI-native parity (MCP, WebMCP, typed API)
- Humans and AI agents share the exact same domain operations, permissions, and validation rules through one canonical backend op spine (`mailclient.mail._core.apply`).
- **Agents as Frappe Users and policy intersection**: every server AI agent authenticates as a real Frappe `User` (inheriting native `User Email`, `ToDo`, `Comment`, `Version`, and `Assignment Rule` behavior). Effective authority is the intersection of the caller's Frappe permissions and `Mail Agent Policy` (`deny`, `propose`, `apply`). Outbound `send` can never be set to `apply` for an agent.
- **Typed HTTP/RPC API**: `@frappe.whitelist()` and structured HTTP routes backed by a machine-readable `contract.json` that generates frontend TypeScript types, runtime validators, MCP schemas, and WebMCP registrations.
- **Server-side MCP**: Streamable HTTP JSON-RPC 2.0 MCP endpoint served by the Frappe app, authenticated via Frappe API Key/Secret or OAuth2, enforcing the caller's exact Frappe User and `Email Account` permissions.
- **Browser-side WebMCP**: W3C WebMCP (`document.modelContext` with `navigator.modelContext` fallback adapter) tool registration in the Vue SPA exposing live UI context (active account, open conversation, thread revision, selected rows, open draft, linked DocTypes, assigned ToDos) and calling the exact same client actions bound to keyboard shortcuts.
- **Structural prompt-injection quarantine**: every MCP and WebMCP read separates trusted metadata from untrusted email content inside an explicit sanitized `untrusted_content` envelope (`content_trust: "untrusted_external"`). Even a hijacked agent cannot send mail without a human cryptographic seal.

### 1.7 Council breakthroughs (100x over Superhuman, Zendesk, and Hiver)
1. **One op spine with revision-aware undo and claim fencing**: `Mail Thread State` (shared team state: `folder_state`, `snooze_until`, `reply_reminder_at`, monotonic `thread_rev`) is separated from per-user state (`seen`, `starred`, `pinned`). Every write records an idempotent `Mail Event Log` delta (`seq_id`, `op_id`) in the same DB transaction. Undo (`z`) compensates only while the original `op_id` still owns the changed field; if a new inbound reply woke a snoozed thread, undo refuses cleanly and explains why. A differential test proves the TypeScript `policy.ts` reducer matches Python `_core` identically.
2. **Reviewable multiplayer drafts and cryptographic Send Seal**: humans and agents co-author the same `Mail Draft` via typed block-level `Mail Proposal` patches carrying `base_revision` and block hashes. Untouched blocks apply cleanly while conflicting blocks render side by side. Pressing `Cmd+Enter` creates a human-only `Send Seal` bound to `sha256(draft_id, recipients, subject, body_html, attachment_hashes, base_thread_rev)`. Any post-seal edit, revoked account grant, or newly arrived inbound reply aborts send before creating the outbound `Communication` and `Email Queue` row.
3. **Agent Proposal Lane (`g p`)**: agent actions governed by `propose` policy land in a dedicated keyboard review queue (`j`/`k` move, `y` accept and execute as human, `n` reject with feedback, `Y` batch-accept same kind). Stale proposals whose `base_seq` is behind `thread_rev` become `superseded` automatically.
4. **Native ToDo handoff loop across WebMCP, Server MCP, and Desk**: a browser agent turns selected threads into a scoped native `ToDo` plus `Mail Handoff` assigned to an Agent User. The headless MCP agent claims it with a fenced lease even after the tab closes, proposes draft edits and DocType links, and hands the `ToDo` back to the human (`g t` Assigned to me and Frappe Desk). Assignee permissions are pre-checked before calling `frappe.desk.form.assign_to` so Frappe's helper can never widen access via `DocShare`.
5. **In-process Frappe Context Lens and keyboard DocType verbs**: opening a thread loads permission-filtered linked DocTypes (`Communication Link` plus `Contact` -> `Dynamic Link` graph) from IndexedDB in under 15 ms and prefetches the next three rows in `j` order. Pressing `Cmd+K` or `.` executes Frappe metadata and Workflow verbs directly from the keyboard (re-checking `modified` timestamp and field-level read/write permissions) and links back via `Communication Link`.
6. **Committed irrefutable proof pack (`proof/` and `specs/`)**: every claim is backed by reproducible artifacts committed to git and regenerable via one command (`make prove`): TLC passing + expected-fail broken `.cfg` outputs, MariaDB write traces replayed against TLA+ invariants, real Playwright traces/screenshots/videos against live Frappe v16 and Desk, keydown-to-paint latency histograms (`p95 < 50 ms`), live MCP + WebMCP transcripts, user-isolation leak matrices, injection fuzz reports, mutation-testing kill rates, and `proof/decisions.tsv` (`show-me-your-work` trail).

## 2. Technical architecture and upstream references

Follow Frappe v16 standards and proven patterns from these upstream repositories:

- **Frappe v16 (`frappe/frappe` `version-16`)**:
  - Python `>=3.14,<3.15`, `flit_core >=3.4,<4`, `[tool.bench.frappe-dependencies] frappe = ">=16.0.0"`.
  - `[tool.bench.assets]` with `build_dir = "./frontend"`, `out_dir = "../mailclient/public/frontend"`, `index_html_path = "../mailclient/www/mailclient.html"`.
  - Native DocTypes: `Email Account`, `User Email`, `Communication`, `Communication Link`, `ToDo`, `Comment`, `File`.
- **Deep module structure and mail client architecture (`frappe/suite` `suite/mail/` and `frappe/mail`)**:
  - Backend package layout:
    - `mailclient/hooks.py`: declarative Frappe composition root.
    - `mailclient/mail/__init__.py`: sole public Python interface (`__all__`, typed facades, domain errors).
    - `mailclient/mail/_core/`: private domain workflows (`accounts.py`, `conversations.py`, `triage.py`, `compose.py`, `links.py`, `todos.py`, `comments.py`, `search.py`, `errors.py`).
    - `mailclient/mail/framework.py`: Frappe permission, query, and `doc_events` hook adapters.
    - `mailclient/mail/http/`: `routes.py`, `shapes.py` (`TypedDict` contracts), `contract.json` generator.
    - `mailclient/mail/mcp/`: MCP JSON-RPC 2.0 transport adapter calling `mailclient.mail` facades only.
    - `mailclient/mail/jobs.py`: scheduler jobs (snooze wake-up, reply reminders, sync health).
    - `mailclient/mail/doctype/`: persistence-only controllers for minimal app-specific state (snooze/reminder/pin/split/preferences metadata that does not belong on core `Communication`).
  - Domain vocabulary aligned with `frappe/suite/suite/mail/CONTEXT.md`: `Mail`, `Message`, `Conversation`, `Draft`, `Folder`, `Account`, `All accounts`, `Pinned`, `Snoozed`, `Reply reminder`, `Category`, `Primary`.
  - Frontend architecture: Vue `3.5`, TypeScript `6` strict, Vite `8`, `pnpm`, Pinia `3`, Vue Router `4`, TipTap `3`, `client/contract.json` + generated TS types, pure client `policy.ts` for optimistic filing/pin/snooze/invalidation, `webmcp/` tool registry, and composables modeled on `suite/frontend/src/apps/mail/composables/`.
- **UI components (`frappe/frappe-ui` v1 and `frappe/crm`)**:
  - Use `frappe-ui` v1 components and conventions (`v-model:open`, `dismissible`, `variant`, `theme` using `amber` not `yellow`, `colorScheme`, `useReactiveSlots()`). Prefer existing `frappe-ui` controls before writing custom markup.
  - Borrow CRM patterns for linked-DocType sidebars, fast command/list interactions, and Playwright E2E infrastructure.
- **Realtime multiplayer (`frappe/helpdesk` `realtime/handlers.js`)**:
  - Custom Socket.IO handler module enforcing `socket.has_permission` before room join, tracking active viewers safely across async permission checks, emitting viewer presence, typing indicators, and live mutation broadcasts.

## 3. Mandatory engineering constraints

These constraints apply continuously during implementation and act as hard release gates.

### 3.1 High-signal tests only and slow-test pruning
- Never write low-signal unit tests (tests that mock internal helpers, test trivial getters/constants, or mirror implementation code).
- Test observable behavior through real public interfaces using expectations derived from requirements.
- Maintain a recurring **Slow and Heavy Test Pruning Gate**:
  - Profile the full Python and frontend test suites to identify the slowest and heaviest tests, why each is slow, and what regression it guards.
  - Delete any test that is low signal or redundant with broader behavioral/E2E coverage.
  - Refactor remaining heavy tests to run lighter and faster without weakening correctness or enforcement.

### 3.2 Seven-layer defense-in-depth and report-only audit gate
Build every layer below and execute a strict **report-only audit** (no code edits during the audit step) at the end of each major milestone and before final completion:

1. **Shape**: strict `mypy` and `vue-tsc`/`tsc --strict`, discriminated unions / frozen dataclasses / `TypedDict` making illegal states unrepresentable, deep modules, codemods where needed, zero dead code or legacy APIs.
2. **Static analysis**: `ruff`, `mypy`, `oxlint` (type-aware + anti-slop rules), `vue-tsc`, `knip` (unused files/exports/deps), prettier/ruff formatters, custom import-boundary and ADR lint checks.
3. **Tests**: real-DB integration tests, Playwright E2E tests on seeded DB, golden path proofs, property-based tests (Hypothesis / fast-check), input-boundary fuzzing, API contract tests, targeted mutation testing on core triage/permission logic.
4. **Formal**: TLA+ state machine specs checked by TLC (plus design-by-contract invariants).
5. **Runtime**: boundary assertions, invariants, deterministic offline/sync simulation, structured action/latency tracing (enforcing `< 50 ms` local UI budget), feature flags.
6. **Loop**: reproducible builds, containerized Frappe v16 / bench test sandbox, CI gates, changed-file selective test runner (full run on core changes), evals.
7. **Agent judgment**: lean `AGENTS.md`, concise ADRs, and review rules only where no automated tool can decide.

Each audit report must state for every layer:
- What we have
- What is missing
- What is worth adding here
- Ranked implementation list, cheapest win first

### 3.3 Golden user path locking
Lock all golden user paths so any future change that breaks one fails CI automatically, while changes touching none of them stay fast.

**Golden path registry** (one machine-readable file `specs/golden-paths.json` listing entry points, state changes, owner files, formal specs, and E2E tests):
- `GP-01`: Account discovery and authorization (`User Email` + `Email Account` permissions, zero cross-user leakage).
- `GP-02`: Inbox sync, read, and instant triage (archive, snooze/wake, reply reminder, pin, star, trash, undo).
- `GP-03`: Compose, reply, forward, and outbound send (drafts, threading headers, send/undo-send, collision warning).
- `GP-04`: Multiplayer presence, typing indicators, and internal comments/mentions (permission-gated rooms, zero outbound leak).
- `GP-05`: DocType linking and Frappe Activity Log sync (`Communication Link` creation/removal, target DocType permission check).
- `GP-06`: Collaborative ToDo assignment lifecycle (create, assign, reassign, close/reopen, Desk assignment sync, realtime push).
- `GP-07`: AI parity across MCP, WebMCP, and typed API (identical permissions, canonical `_core` path, injection resistance).

**Mandatory locking mechanics**:
1. **Audit**: map every golden path's entry points, state transitions, owner files, and test coverage; report gaps before locking.
2. **One core truth**: eliminate every duplicate path, helper, or source of truth on any golden path; move all callers onto one owner and delete replacements.
3. **Formal verification (TLA+ and TLC)**:
   - Write one TLA+ spec per golden path state machine under `specs/tla/`.
   - Add one intentionally broken `.cfg` per spec that MUST fail TLC, proving the model checker catches invariant violations.
   - Add a drift lock (`specs/drift-lock.json`) mapping each TLA+ spec to the exact code files it models; CI fails if modeled code changes without a verified spec update.
   - Where a golden path writes to the database, record real DB write traces in integration tests and verify them against the TLA+ spec invariants/transitions.
4. **Targeted E2E and fuzz tests**:
   - One Playwright E2E test per golden path running against a seeded Frappe database.
   - Changed-file-to-golden-path mapper in CI so edits run only affected golden path tests, plus a full run when core/shared files change.
   - Input-boundary fuzz tests covering prompt injection (email bodies/subjects flowing into MCP/WebMCP), SQL/ORM query injection, HTML/XSS/email-header injection, and logic injection, while proving valid inputs pass.
5. **Core ADRs (`docs/adr/`)**:
   - `ADR-0001`: One canonical path per domain action (UI, WebMCP, MCP, HTTP API share `_core`).
   - `ADR-0002`: One owner per concept (deep modules, no catch-all `utils`/`helpers`).
   - `ADR-0003`: Golden paths change only when formal specs, drift lock, and E2E proofs pass.
   - `ADR-0004`: Unbypassable linters and CI guards.
   - `ADR-0005`: Native Frappe DocTypes (`Email Account`, `User Email`, `Communication`, `Communication Link`, `ToDo`) are the sole source of truth.
6. **Unbypassable enforcement in code and CI**:
   - Turn each ADR into executable lint rules (`oxlint`, `ruff`, `ast-grep` or Python/JS AST checkers) and CI checks.
   - Fail CI on lint/type disable comments (`noqa`, `type: ignore`, `eslint-disable`, `oxlint-disable`, `@ts-ignore`, `@ts-expect-error`), skipped tests (`skip`, `xfail`, `test.skip`, `test.fixme`), modified guard configs without explicit unlock policy, and bypass flags.
   - Protect guard scripts, lint configs, CI workflows, and drift lock files as protected paths.
   - Every failure message must name the concrete fix.
7. **Lean `AGENTS.md`**:
   - Rewrite root `AGENTS.md` as one concise file containing only: what done looks like, pointer to the golden path registry, exact verification commands, and where ADRs live. Move every machine-checkable rule out of prose and into code.

### 3.4 Agent-facing prose pruning and blinded ablation eval
Audit all unstructured agent-facing text in the repository (`AGENTS.md`, skills, rules, architecture/spec markdown docs) and prove empirically what text earns its context window:

1. **Inventory**: list every doc, rule, and skill file with byte size and classify every claim into:
   - Restates code or types (delete).
   - Mechanically enforceable (convert into linter, compiler check, typed API, or test, then delete prose).
   - Irreducible judgment call (candidate to keep only if concise).
2. **Prune and enforce**: move enforceable rules into CI/lints/tests first, delete dead prose, and shrink root instructions to what automated checks cannot catch.
3. **Blinded ablation eval**:
   - Select 1 to 2 representative real tasks from this repository with an objective rubric and automated stress tests.
   - Pre-register the prune rule before running: drop the larger text set unless its median score beats the smaller set by at least 2 points.
   - Run 3 fresh isolated replicates per condition on clean commits that differ ONLY in the text under test:
     - Condition A: full current instructions and docs.
     - Condition B: domain-only instructions.
     - Condition C: minimal root instructions only (zero extra skills/docs).
   - Audit transcripts for leaks (verify which files were actually opened vs injected into the system prompt).
   - Grade blinded diffs and built artifacts only (strip branch names, SHAs, and notes) using a separate judge model plus automated probe tests.
4. **Enforce outcome**: publish the scorecard, list unused docs/skills, report where extra text helped or hurt, delete every text file failing the pre-registered prune rule, and convert recurring failure modes into tests or lints rather than new prose.

## 4. Execution phases

- **Phase 0. Bootstrap and Frappe v16 skeleton**: initialize Frappe v16 app layout (`pyproject.toml`, `mailclient/`, `frontend/`, `realtime/`, Docker/bench dev and test runner), strict typing, `ruff`, `mypy`, `oxlint`, `vue-tsc`, `knip`, CI workflow, core ADRs (`ADR-0001` through `ADR-0005`), and unbypassable guard scripts.
- **Phase 1. Core domain and native Frappe account/mail engine (`GP-01`, `GP-02`, `GP-03`)**: implement deep `_core` modules for automatic user `Email Account` resolution, `Communication` conversation grouping/search, triage state (archive, snooze, reply reminders, pin, star, trash, undo), compose/reply/forward/send, and typed HTTP API + `contract.json` codegen.
- **Phase 2. Superhuman-grade Vue 3 + `frappe-ui` v1 frontend**: build virtualized split-inbox UI, IndexedDB local-first cache, optimistic mutations + prefetching, full keyboard shortcut engine, `Cmd+K` command palette, natural-language snooze/reminder modal, TipTap composer with undo-send, and isolated HTML viewer.
- **Phase 3. Multiplayer, DocType linking, and collaborative ToDos (`GP-04`, `GP-05`, `GP-06`)**: implement permission-gated Socket.IO presence/typing/collision detection (`realtime/handlers.js`), internal comments & `@mentions`, `Communication Link` DocType linking with Activity Log verification and context sidebar, and native `ToDo` assignment views + Desk sync.
- **Phase 4. AI parity layer (`GP-07`)**: implement server-side Streamable HTTP MCP endpoint over `mailclient.mail` facades and browser-side W3C WebMCP (`navigator.modelContext`) registration over client actions, plus injection fuzzing at every input boundary.
- **Phase 5. Golden path locking and formal verification**: author `specs/golden-paths.json`, TLA+ specs + TLC verification + negative broken `.cfg` proofs + `specs/drift-lock.json` + DB write trace verification, Playwright E2E suite on seeded Frappe DB, and changed-file selective CI runner.
- **Phase 6. Quality gates and empirical cleanup**:
  1. Run the Slow and Heavy Test Pruning Gate (profile, delete low-signal tests, accelerate heavy tests).
  2. Run the Report-Only 7-Layer Audit and execute every high-value item from the ranked list.
  3. Run the Agent-Facing Prose Inventory and Blinded 3-Condition Ablation Eval, delete everything failing the pre-registered prune rule, and finalize lean `AGENTS.md`.

## 5. Definition of done

This goal is complete only when all of the following hold on `main`:
- A Frappe v16 user opens `/mailclient`, automatically sees their enabled Frappe `Email Account` inboxes, triages with `< 50 ms` local keyboard interactions, collaborates via live presence/comments, links emails into Frappe DocType Activity Logs, assigns/closes Frappe `ToDo` tasks, and operates alongside MCP and WebMCP AI agents with identical permissions.
- All 7 golden user paths (`GP-01` through `GP-07`) live in `specs/golden-paths.json`, each backed by one canonical owner, one passing TLA+ spec, one failing broken TLA+ config, one DB write-trace check, one drift lock, boundary fuzz tests, and one Playwright E2E test on a seeded Frappe database.
- A simulated regression on any golden path fails CI automatically, while an unrelated change runs only the fast affected checks.
- Unbypassable lint and guard checks block disable comments, skipped tests, and unapproved guard edits, with every failure naming its fix.
- Slow/heavy test pruning, the 7-layer audit, and the blinded agent-prose ablation eval are completed, scored, and reflected in the final codebase and lean `AGENTS.md`.
