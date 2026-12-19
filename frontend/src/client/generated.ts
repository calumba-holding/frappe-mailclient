/* Auto-generated from mailclient/mail/http/shapes.py. Do not edit manually. */

export type MailOperationName = "get_boot_context" | "list_accounts" | "set_account_enabled" | "save_user_settings" | "list_imap_sync_configs" | "save_imap_sync_config" | "discover_imap_folders" | "restore_sent" | "read_imap_folder" | "list_conversations" | "get_conversation" | "get_deltas" | "list_sync_threads" | "get_conversations_batch" | "triage" | "undo_triage" | "toggle_flag" | "acquire_claim" | "release_claim" | "upsert_draft" | "patch_draft_block" | "seal_and_send" | "cancel_send" | "release_send" | "list_proposals" | "create_proposal" | "decide_proposal" | "link_doctype" | "unlink_doctype" | "search_doctypes" | "list_doctype_verbs" | "execute_doctype_verb" | "create_todo" | "list_todos" | "update_todo" | "claim_handoff" | "hand_back_handoff" | "add_comment";

export const MAIL_API_BASE = "/api/method/mailclient.mail.http.routes" as const;
export const MAIL_MCP_PATH = "/api/method/mailclient.mail.mcp.server.handle_rpc" as const;

export interface ContractOperationSpec {
  readonly name: MailOperationName;
  readonly method: "GET" | "POST";
  readonly tier: "read_only" | "reversible_local" | "external_irreversible";
  readonly description: string;
}

export const MAIL_OPERATIONS: readonly ContractOperationSpec[] = [
  { name: "get_boot_context", method: "GET", tier: "read_only", description: "Return authenticated user profile, Frappe brand/apps, teammates, user settings, and session CSRF token." },
  { name: "list_accounts", method: "GET", tier: "read_only", description: "List Frappe Email Accounts enabled for the authenticated user." },
  { name: "set_account_enabled", method: "POST", tier: "reversible_local", description: "Enable or disable a permitted Email Account for Frappe Mail without modifying the global Frappe Email Account." },
  { name: "save_user_settings", method: "POST", tier: "reversible_local", description: "Persist per-user Frappe Mail UI settings, feature flags, and custom split inboxes." },
  { name: "list_imap_sync_configs", method: "GET", tier: "read_only", description: "Read per-Email-Account IMAP folder and flag writeback settings for the caller's permitted accounts." },
  { name: "save_imap_sync_config", method: "POST", tier: "reversible_local", description: "Save IMAP folder and flag writeback settings for a permitted Email Account." },
  { name: "discover_imap_folders", method: "POST", tier: "read_only", description: "Probe the Email Account's IMAP server via LIST and SPECIAL-USE to detect available folders and special folders." },
  { name: "restore_sent", method: "POST", tier: "external_irreversible", description: "Preview or restore missing IMAP copies of the user's own sent mail in a human UI session." },
  { name: "read_imap_folder", method: "POST", tier: "read_only", description: "Browse Sent or Spam on the IMAP server in a human UI session." },
  { name: "list_conversations", method: "GET", tier: "read_only", description: "List conversations across allowed Email Accounts with split and folder filtering." },
  { name: "get_conversation", method: "GET", tier: "read_only", description: "Fetch full conversation messages inside an untrusted_content envelope, drafts, proposals, comments, ToDos, and Context Lens entities." },
  { name: "get_deltas", method: "GET", tier: "read_only", description: "Fetch Mail Event Log deltas since a sequence ID for local-first sync. Each call re-reads the 64 sequence IDs below since_seq to catch late commits; an event that commits later than that is not replayed, so clients must also re-run the full list_sync_threads walk periodically." },
  { name: "list_sync_threads", method: "GET", tier: "read_only", description: "Page every conversation across all allowed Email Accounts by thread_id ascending for complete-history sync. Pass next_after back as after_thread_id until it is null, then replay get_deltas from the first page's as_of_seq; later pages report a newer as_of_seq that skips threads created mid-walk below the cursor. Resume an interrupted walk from the last next_after and keep the first page's as_of_seq. A completed walk returns every thread's current state, including writes that committed too late for get_deltas." },
  { name: "get_conversations_batch", method: "POST", tier: "read_only", description: "Fetch up to 20 full conversations in one call. Threads that do not exist or are not accessible are listed in missing." },
  { name: "triage", method: "POST", tier: "reversible_local", description: "Apply shared triage action (archive, move_to_inbox, snooze, trash, set_reply_reminder, clear_reply_reminder, set_split)." },
  { name: "undo_triage", method: "POST", tier: "reversible_local", description: "Undo a triage action only if no newer inbound mail or team mutation superseded it." },
  { name: "toggle_flag", method: "POST", tier: "reversible_local", description: "Update per-user read, star, or pin flag without affecting other teammates." },
  { name: "acquire_claim", method: "POST", tier: "reversible_local", description: "Acquire a fenced viewing or drafting presence lease on a conversation." },
  { name: "release_claim", method: "POST", tier: "reversible_local", description: "Release the caller's active presence lease on a conversation." },
  { name: "upsert_draft", method: "POST", tier: "reversible_local", description: "Create or update a collaborative draft. Agent callers always create unsealed proposed drafts." },
  { name: "patch_draft_block", method: "POST", tier: "reversible_local", description: "Apply a conflict-checked block patch to an existing collaborative draft." },
  { name: "seal_and_send", method: "POST", tier: "external_irreversible", description: "Human-only cryptographic Send Seal queueing outbound delivery with an Undo Send window." },
  { name: "cancel_send", method: "POST", tier: "reversible_local", description: "Cancel a sealed draft during its Undo Send window before outbound delivery." },
  { name: "release_send", method: "POST", tier: "external_irreversible", description: "Release a sealed draft into Frappe Communication after verifying seal integrity and revisions." },
  { name: "list_proposals", method: "GET", tier: "read_only", description: "List Agent Proposal Lane items across allowed Email Accounts." },
  { name: "create_proposal", method: "POST", tier: "reversible_local", description: "Submit a reviewable proposal (triage, link_doctype, assign_todo, draft_patch, draft_reply, workflow_action) to the human Proposal Lane." },
  { name: "decide_proposal", method: "POST", tier: "reversible_local", description: "Human-only accept or reject decision on a Proposal Lane item." },
  { name: "link_doctype", method: "POST", tier: "reversible_local", description: "Link a conversation to a Frappe DocType via native Communication Link so it appears in the DocType Activity Log." },
  { name: "unlink_doctype", method: "POST", tier: "reversible_local", description: "Remove a native Communication Link from a conversation." },
  { name: "search_doctypes", method: "GET", tier: "read_only", description: "Search Frappe DocTypes permitted for the caller to link to an email thread." },
  { name: "list_doctype_verbs", method: "GET", tier: "read_only", description: "List keyboard-executable Frappe verbs and Workflow actions permitted on a linked DocType." },
  { name: "execute_doctype_verb", method: "POST", tier: "reversible_local", description: "Execute a permitted Frappe DocType verb with optimistic modified-timestamp check and backlink." },
  { name: "create_todo", method: "POST", tier: "reversible_local", description: "Create and assign a native Frappe ToDo and Mail Handoff linked to a conversation." },
  { name: "list_todos", method: "GET", tier: "read_only", description: "List collaborative native Frappe ToDos across allowed Email Accounts." },
  { name: "update_todo", method: "POST", tier: "reversible_local", description: "Update status, priority, or assignee of a collaborative Mail ToDo." },
  { name: "claim_handoff", method: "POST", tier: "reversible_local", description: "Claim an assigned Mail Handoff ToDo with a fenced lease generation." },
  { name: "hand_back_handoff", method: "POST", tier: "reversible_local", description: "Hand a claimed Mail Handoff ToDo back to a human teammate with summary notes." },
  { name: "add_comment", method: "POST", tier: "reversible_local", description: "Post an internal team comment on a conversation. Never leaks to outbound email." },
] as const;
