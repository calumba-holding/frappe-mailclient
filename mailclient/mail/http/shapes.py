"""Authoritative API, MCP, and TypeScript contract definitions (ADR-0002)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mailclient import mail


def parse_expected_draft_revision(value: Any, *, form_encoded: bool) -> int | None:
    if value is None or (form_encoded and value == ""):
        return None
    invalid = mail.ValidationError(
        "expected_draft_revision must be a positive integer.",
        details={"field": "expected_draft_revision"},
    )
    if form_encoded and isinstance(value, str) and value.isascii() and value.isdigit():
        try:
            value = int(value)
        except ValueError:
            # Past sys.get_int_max_str_digits(); no draft revision is that large.
            raise invalid from None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise invalid
    return value


CONTRACT_SCHEMA: dict[str, Any] = {
    "version": "1.0.0",
    "base_path": "/api/method/mailclient.mail.http.routes",
    "mcp_path": "/api/method/mailclient.mail.mcp.server.handle_rpc",
    "operations": [
        {
            "name": "get_boot_context",
            "method": "GET",
            "tier": "read_only",
            "description": "Return authenticated user profile, Frappe brand/apps, teammates, user settings, and session CSRF token.",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "list_accounts",
            "method": "GET",
            "tier": "read_only",
            "description": "List Frappe Email Accounts enabled for the authenticated user.",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "set_account_enabled",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Enable or disable a permitted Email Account for Frappe Mail without modifying the global Frappe Email Account.",
            "input_schema": {
                "type": "object",
                "required": ["email_account", "enabled"],
                "properties": {
                    "email_account": {"type": "string"},
                    "enabled": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "save_user_settings",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Persist per-user Frappe Mail UI settings, feature flags, and custom split inboxes.",
            "input_schema": {
                "type": "object",
                "required": ["settings"],
                "properties": {
                    "settings": {"type": "object"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "list_imap_sync_configs",
            "method": "GET",
            "tier": "read_only",
            "description": "Read per-Email-Account IMAP folder and flag writeback settings for the caller's permitted accounts.",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "save_imap_sync_config",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Save IMAP folder and flag writeback settings for a permitted Email Account.",
            "input_schema": {
                "type": "object",
                "required": ["email_account", "config"],
                "properties": {
                    "email_account": {"type": "string"},
                    "config": {"type": "object"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "discover_imap_folders",
            "method": "POST",
            "tier": "read_only",
            "description": "Probe the Email Account's IMAP server via LIST and SPECIAL-USE to detect available folders and special folders.",
            "input_schema": {
                "type": "object",
                "required": ["email_account"],
                "properties": {
                    "email_account": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "restore_sent",
            "method": "POST",
            "tier": "external_irreversible",
            "description": "Preview or restore missing IMAP copies of the user's own sent mail in a human UI session.",
            "input_schema": {
                "type": "object",
                "required": ["email_account"],
                "properties": {
                    "email_account": {"type": "string"},
                    "action": {"type": "string", "enum": ["preview", "restore"]},
                    "digest": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "read_imap_folder",
            "method": "POST",
            "tier": "read_only",
            "description": "Browse Sent or Spam on the IMAP server in a human UI session.",
            "input_schema": {
                "type": "object",
                "required": ["email_account", "folder"],
                "properties": {
                    "email_account": {"type": "string"},
                    "folder": {"type": "string", "enum": ["sent", "junk"]},
                    "before": {"type": "integer"},
                    "uid": {"type": "integer"},
                    "uidvalidity": {"type": "string"},
                    "mailbox": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "list_conversations",
            "method": "GET",
            "tier": "read_only",
            "description": "List conversations across allowed Email Accounts with split and folder filtering.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "email_account": {"type": "string"},
                    "folder": {
                        "type": "string",
                        "enum": ["inbox", "archived", "snoozed", "trashed", "all", "starred", "pinned"],
                    },
                    "split_category": {
                        "type": "string",
                        "enum": ["primary", "updates", "forums", "promotions"],
                    },
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "get_conversation",
            "method": "GET",
            "tier": "read_only",
            "description": "Fetch full conversation messages inside an untrusted_content envelope, drafts, proposals, comments, ToDos, and Context Lens entities.",
            "input_schema": {
                "type": "object",
                "required": ["thread_id"],
                "properties": {
                    "thread_id": {"type": "string"},
                    "include_linked_context": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "get_deltas",
            "method": "GET",
            "tier": "read_only",
            "description": "Fetch Mail Event Log deltas since a sequence ID for local-first sync. Each call re-reads the 64 sequence IDs below since_seq to catch late commits; an event that commits later than that is not replayed, so clients must also re-run the full list_sync_threads walk periodically.",
            "input_schema": {
                "type": "object",
                "required": ["since_seq"],
                "properties": {
                    "since_seq": {"type": "integer", "minimum": 0},
                    "seen_op_ids": {"type": "array", "items": {"type": "string"}},
                    "limit": {"type": "integer", "minimum": 100, "maximum": 500, "default": 200},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "list_sync_threads",
            "method": "GET",
            "tier": "read_only",
            "description": "Page every conversation across all allowed Email Accounts by thread_id ascending for complete-history sync. Pass next_after back as after_thread_id until it is null, then replay get_deltas from the first page's as_of_seq; later pages report a newer as_of_seq that skips threads created mid-walk below the cursor. Resume an interrupted walk from the last next_after and keep the first page's as_of_seq. A completed walk returns every thread's current state, including writes that committed too late for get_deltas.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "after_thread_id": {"type": "string", "default": ""},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 500},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "get_conversations_batch",
            "method": "POST",
            "tier": "read_only",
            "description": "Fetch up to 20 full conversations in one call. Threads that do not exist or are not accessible are listed in missing.",
            "input_schema": {
                "type": "object",
                "required": ["thread_ids"],
                "properties": {
                    "thread_ids": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1},
                        "minItems": 1,
                        "maxItems": 20,
                        "uniqueItems": True,
                    },
                    "include_linked_context": {"type": "boolean", "default": False},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "triage",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Apply shared triage action (archive, move_to_inbox, snooze, trash, set_reply_reminder, clear_reply_reminder, set_split).",
            "input_schema": {
                "type": "object",
                "required": ["thread_id", "action"],
                "properties": {
                    "thread_id": {"type": "string"},
                    "action": {
                        "type": "string",
                        "enum": [
                            "archive",
                            "move_to_inbox",
                            "snooze",
                            "trash",
                            "set_reply_reminder",
                            "clear_reply_reminder",
                            "set_split",
                        ],
                    },
                    "op_id": {"type": "string"},
                    "snooze_until": {"type": "string"},
                    "reply_reminder_at": {"type": "string"},
                    "split_category": {"type": "string", "enum": ["primary", "updates", "forums", "promotions"]},
                    "expected_thread_rev": {"type": "integer"},
                    "rationale": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "undo_triage",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Undo a triage action only if no newer inbound mail or team mutation superseded it.",
            "input_schema": {
                "type": "object",
                "required": ["thread_id", "target_op_id"],
                "properties": {
                    "thread_id": {"type": "string"},
                    "target_op_id": {"type": "string"},
                    "op_id": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "toggle_flag",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Update per-user read, star, or pin flag without affecting other teammates.",
            "input_schema": {
                "type": "object",
                "required": ["thread_id", "action"],
                "properties": {
                    "thread_id": {"type": "string"},
                    "action": {
                        "type": "string",
                        "enum": ["mark_read", "mark_unread", "star", "unstar", "pin", "unpin"],
                    },
                    "op_id": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "acquire_claim",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Acquire a fenced viewing or drafting presence lease on a conversation.",
            "input_schema": {
                "type": "object",
                "required": ["thread_id", "kind"],
                "properties": {
                    "thread_id": {"type": "string"},
                    "kind": {"type": "string", "enum": ["viewing", "drafting"]},
                    "ttl_seconds": {"type": "integer", "minimum": 10, "maximum": 600},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "release_claim",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Release the caller's active presence lease on a conversation.",
            "input_schema": {
                "type": "object",
                "required": ["thread_id"],
                "properties": {
                    "thread_id": {"type": "string"},
                    "claim_epoch": {"type": "integer"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "upsert_draft",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Create or update a collaborative draft. Agent callers always create unsealed proposed drafts.",
            "input_schema": {
                "type": "object",
                "required": ["email_account", "recipients", "subject", "body_html"],
                "properties": {
                    "email_account": {"type": "string"},
                    "thread_id": {"type": "string"},
                    "draft_id": {"type": "string"},
                    "client_draft_id": {"type": "string", "description": "Human composer UUID for retryable creation."},
                    "client_draft_revision": {"type": "integer", "minimum": 1, "description": "Increasing save number before the server draft ID is known."},
                    "recipients": {"type": "array", "items": {"type": "string"}},
                    "cc": {"type": "array", "items": {"type": "string"}},
                    "bcc": {"type": "array", "items": {"type": "string"}},
                    "subject": {"type": "string"},
                    "body_html": {"type": "string"},
                    "rationale": {"type": "string"},
                    "attachment_files": {"type": "array", "items": {"type": "string"}},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "patch_draft_block",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Apply a conflict-checked block patch to an existing collaborative draft.",
            "input_schema": {
                "type": "object",
                "required": ["draft_id", "target_block_id", "new_html"],
                "properties": {
                    "draft_id": {"type": "string"},
                    "target_block_id": {"type": "string"},
                    "expected_block_sha256": {"type": "string"},
                    "new_html": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "seal_and_send",
            "method": "POST",
            "tier": "external_irreversible",
            "description": "Human-only cryptographic Send Seal queueing outbound delivery with an Undo Send window.",
            "input_schema": {
                "type": "object",
                "required": ["draft_id"],
                "properties": {
                    "draft_id": {"type": "string"},
                    "undo_window_seconds": {"type": "integer", "minimum": 0, "maximum": 60},
                    "expected_payload_sha256": {"type": "string"},
                    "expected_draft_revision": {"type": "integer", "minimum": 1},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "cancel_send",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Cancel a sealed draft during its Undo Send window before outbound delivery.",
            "input_schema": {
                "type": "object",
                "required": ["draft_id"],
                "properties": {
                    "draft_id": {"type": "string"},
                    "expected_draft_revision": {"type": "integer", "minimum": 1},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "release_send",
            "method": "POST",
            "tier": "external_irreversible",
            "description": "Release a sealed draft into Frappe Communication after verifying seal integrity and revisions.",
            "input_schema": {
                "type": "object",
                "required": ["draft_id"],
                "properties": {
                    "draft_id": {"type": "string"},
                    "force_immediate": {"type": "boolean"},
                    "expected_draft_revision": {"type": "integer", "minimum": 1},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "list_proposals",
            "method": "GET",
            "tier": "read_only",
            "description": "List Agent Proposal Lane items across allowed Email Accounts.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["proposed", "applied", "rejected", "superseded", "all"]},
                    "thread_id": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "create_proposal",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Submit a reviewable proposal (triage, link_doctype, assign_todo, draft_patch, draft_reply, workflow_action) to the human Proposal Lane.",
            "input_schema": {
                "type": "object",
                "required": ["thread_id", "op_kind", "args"],
                "properties": {
                    "thread_id": {"type": "string"},
                    "op_kind": {
                        "type": "string",
                        "enum": [
                            "archive",
                            "snooze",
                            "trash",
                            "link_doctype",
                            "assign_todo",
                            "comment",
                            "draft_patch",
                            "draft_reply",
                            "workflow_action",
                        ],
                    },
                    "args": {"type": "object"},
                    "rationale": {"type": "string"},
                    "target_draft": {"type": "string"},
                    "target_block_id": {"type": "string"},
                    "target_block_sha256": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "decide_proposal",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Human-only accept or reject decision on a Proposal Lane item.",
            "input_schema": {
                "type": "object",
                "required": ["proposal_id", "decision"],
                "properties": {
                    "proposal_id": {"type": "string"},
                    "decision": {"type": "string", "enum": ["accept", "reject"]},
                    "note": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "link_doctype",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Link a conversation to a Frappe DocType via native Communication Link so it appears in the DocType Activity Log.",
            "input_schema": {
                "type": "object",
                "required": ["thread_id", "link_doctype", "link_name"],
                "properties": {
                    "thread_id": {"type": "string"},
                    "link_doctype": {"type": "string"},
                    "link_name": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "unlink_doctype",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Remove a native Communication Link from a conversation.",
            "input_schema": {
                "type": "object",
                "required": ["thread_id", "link_doctype", "link_name"],
                "properties": {
                    "thread_id": {"type": "string"},
                    "link_doctype": {"type": "string"},
                    "link_name": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "search_doctypes",
            "method": "GET",
            "tier": "read_only",
            "description": "Search Frappe DocTypes permitted for the caller to link to an email thread.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "doctype": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "list_doctype_verbs",
            "method": "GET",
            "tier": "read_only",
            "description": "List keyboard-executable Frappe verbs and Workflow actions permitted on a linked DocType.",
            "input_schema": {
                "type": "object",
                "required": ["doctype", "docname"],
                "properties": {
                    "doctype": {"type": "string"},
                    "docname": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "execute_doctype_verb",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Execute a permitted Frappe DocType verb with optimistic modified-timestamp check and backlink.",
            "input_schema": {
                "type": "object",
                "required": ["thread_id", "doctype", "docname", "verb"],
                "properties": {
                    "thread_id": {"type": "string"},
                    "doctype": {"type": "string"},
                    "docname": {"type": "string"},
                    "verb": {"type": "string"},
                    "expected_modified": {"type": "string"},
                    "params": {"type": "object"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "create_todo",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Create and assign a native Frappe ToDo and Mail Handoff linked to a conversation.",
            "input_schema": {
                "type": "object",
                "required": ["thread_id", "allocated_to", "description"],
                "properties": {
                    "thread_id": {"type": "string"},
                    "allocated_to": {"type": "string"},
                    "description": {"type": "string"},
                    "priority": {"type": "string", "enum": ["High", "Medium", "Low"]},
                    "due_date": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "list_todos",
            "method": "GET",
            "tier": "read_only",
            "description": "List collaborative native Frappe ToDos across allowed Email Accounts.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["assigned_to_me", "team", "thread"]},
                    "thread_id": {"type": "string"},
                    "include_closed": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "update_todo",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Update status, priority, or assignee of a collaborative Mail ToDo.",
            "input_schema": {
                "type": "object",
                "required": ["todo_name"],
                "properties": {
                    "todo_name": {"type": "string"},
                    "status": {"type": "string", "enum": ["Open", "Closed", "Cancelled"]},
                    "allocated_to": {"type": "string"},
                    "priority": {"type": "string", "enum": ["High", "Medium", "Low"]},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "claim_handoff",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Claim an assigned Mail Handoff ToDo with a fenced lease generation.",
            "input_schema": {
                "type": "object",
                "required": ["todo_name"],
                "properties": {
                    "todo_name": {"type": "string"},
                    "ttl_seconds": {"type": "integer", "minimum": 30, "maximum": 1800},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "hand_back_handoff",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Hand a claimed Mail Handoff ToDo back to a human teammate with summary notes.",
            "input_schema": {
                "type": "object",
                "required": ["todo_name", "lease_generation"],
                "properties": {
                    "todo_name": {"type": "string"},
                    "lease_generation": {"type": "integer"},
                    "hand_back_to": {"type": "string"},
                    "summary_note": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "add_comment",
            "method": "POST",
            "tier": "reversible_local",
            "description": "Post an internal team comment on a conversation. Never leaks to outbound email.",
            "input_schema": {
                "type": "object",
                "required": ["thread_id", "content"],
                "properties": {
                    "thread_id": {"type": "string"},
                    "content": {"type": "string"},
                    "mentions": {"type": "array", "items": {"type": "string"}},
                },
                "additionalProperties": False,
            },
        },
    ],
}


def write_contract_artifacts(root: Path) -> None:
    contract_path = root / "frontend/src/client/contract.json"
    contract_path.parent.mkdir(parents=True, exist_ok=True)
    contract_path.write_text(json.dumps(CONTRACT_SCHEMA, indent=2) + "\n", encoding="utf-8")

    op_names = " | ".join(f'"{op["name"]}"' for op in CONTRACT_SCHEMA["operations"])
    ts_lines = [
        "/* Auto-generated from mailclient/mail/http/shapes.py. Do not edit manually. */",
        "",
        f"export type MailOperationName = {op_names};",
        "",
        f'export const MAIL_API_BASE = "{CONTRACT_SCHEMA["base_path"]}" as const;',
        f'export const MAIL_MCP_PATH = "{CONTRACT_SCHEMA["mcp_path"]}" as const;',
        "",
        "export interface ContractOperationSpec {",
        "  readonly name: MailOperationName;",
        '  readonly method: "GET" | "POST";',
        '  readonly tier: "read_only" | "reversible_local" | "external_irreversible";',
        "  readonly description: string;",
        "}",
        "",
        "export const MAIL_OPERATIONS: readonly ContractOperationSpec[] = [",
    ]
    for op in CONTRACT_SCHEMA["operations"]:
        ts_lines.append(
            f'  {{ name: "{op["name"]}", method: "{op["method"]}", tier: "{op["tier"]}", description: {json.dumps(op["description"])} }},'
        )
    ts_lines.append("] as const;")
    ts_lines.append("")

    generated_path = root / "frontend/src/client/generated.ts"
    generated_path.write_text("\n".join(ts_lines), encoding="utf-8")
