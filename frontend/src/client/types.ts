import type { FolderState, SplitCategory } from "@/policy/triage";

export type ImapFolderName = "sent" | "junk";
export type ViewFolder = ImapFolderName | FolderState | "all" | "starred" | "pinned" | "proposals" | "todos";
export type ActorVia = "human_ui" | "webmcp" | "mcp";

export interface EmailAccountSummary {
  readonly name: string;
  readonly label: string;
  readonly email_id: string;
  readonly enable_incoming: boolean;
  readonly enable_outgoing: boolean;
  readonly default_incoming: boolean;
  readonly default_outgoing: boolean;
  readonly signature: string;
  readonly enabled_in_mailclient: boolean;
}

export interface ConversationRow {
  readonly thread_id: string;
  readonly email_account: string;
  readonly root_communication: string;
  readonly imap_folder?: string;
  readonly subject: string;
  readonly snippet: string;
  readonly participants: readonly string[];
  readonly last_message_at: string;
  readonly message_count: number;
  readonly folder_state: FolderState;
  readonly split_category: SplitCategory;
  readonly snooze_until: string | null;
  readonly reply_reminder_at: string | null;
  readonly reply_reminder_active: boolean;
  readonly thread_rev: number;
  readonly inbound_rev: number;
  readonly last_triage_op_id: string | null;
  readonly seen: boolean;
  readonly starred: boolean;
  readonly pinned: boolean;
  readonly claim_holder: string | null;
  readonly claim_kind: "viewing" | "drafting" | null;
  readonly claim_epoch: number;
  readonly pending_proposals: number;
  readonly open_todos: number;
}

export interface MessageItem {
  readonly name: string;
  readonly subject: string;
  readonly sender: string;
  readonly sender_full_name: string;
  readonly recipients: string;
  readonly cc: string;
  readonly sent_or_received: "Sent" | "Received";
  readonly communication_date: string;
  readonly message_id: string;
  readonly body_html: string;
  readonly has_attachment: boolean;
  readonly attachments?: readonly AttachmentRef[];
}

export interface AttachmentRef {
  readonly name: string;
  readonly file_name: string;
  readonly file_size?: number;
}

export interface DraftBlockItem {
  readonly block_id: string;
  readonly html: string;
  readonly sha256: string;
}

export interface DraftItem {
  readonly name: string;
  readonly thread_id?: string | null;
  readonly email_account?: string;
  readonly owner_user: string;
  readonly actor_kind: "human" | "mcp_agent" | "webmcp_agent";
  readonly draft_state: "editing" | "proposed" | "queued_undo" | "sending" | "sent" | "stale" | "discarded";
  readonly base_thread_rev: number;
  readonly base_inbound_rev: number;
  readonly draft_revision: number;
  readonly recipients: readonly string[];
  readonly cc: readonly string[];
  readonly bcc: readonly string[];
  readonly subject: string;
  readonly blocks: readonly DraftBlockItem[];
  readonly body_html: string;
  readonly attachments?: readonly AttachmentRef[];
  readonly rationale: string;
  readonly payload_sha256: string;
  readonly sealed_by: string | null;
  readonly sealed_sha256: string | null;
  readonly send_after: string | null;
  // Set by servers that fence Undo send and Send now on draft_revision; older servers omit it.
  readonly supports_send_revision?: boolean;
}

export interface ProposalItem {
  readonly name: string;
  readonly thread_id: string;
  readonly email_account?: string;
  readonly proposer_user: string;
  readonly via: string;
  readonly op_kind: string;
  readonly status: "proposed" | "applied" | "rejected" | "superseded";
  readonly base_thread_rev: number;
  readonly target_draft: string | null;
  readonly target_block_id: string | null;
  readonly target_block_sha256: string | null;
  readonly args: Record<string, unknown>;
  readonly rationale: string;
  readonly creation: string;
}

export interface InternalCommentItem {
  readonly name: string;
  readonly author: string;
  readonly author_name: string;
  readonly content: string;
  readonly creation: string;
}

export interface TodoItem {
  readonly name: string;
  readonly thread_id?: string;
  readonly email_account?: string;
  readonly status: "Open" | "Closed" | "Cancelled";
  readonly priority: "High" | "Medium" | "Low";
  readonly date: string | null;
  readonly description: string;
  readonly allocated_to: string;
  readonly assigned_by: string;
  readonly handoff_status: string;
  readonly lease_generation: number;
  readonly lease_holder: string | null;
  readonly desk_route?: string;
}

export interface ContextEntity {
  readonly doctype: string;
  readonly name: string;
  readonly title: string;
  readonly status?: string;
  readonly modified: string;
  readonly source?: string;
  readonly desk_route: string;
}

export interface DocTypeVerb {
  readonly verb: string;
  readonly label: string;
  readonly doctype: string;
  readonly docname: string;
  readonly expected_modified: string;
}

export interface ConversationDetail {
  readonly thread: ConversationRow;
  readonly messages: readonly MessageItem[];
  readonly drafts: readonly DraftItem[];
  readonly proposals: readonly ProposalItem[];
  readonly comments: readonly InternalCommentItem[];
  readonly todos: readonly TodoItem[];
  readonly context_lens: {
    readonly thread_id: string;
    readonly linked_entities: readonly ContextEntity[];
    readonly suggested_entities: readonly ContextEntity[];
  };
}

export type ReaderLayoutMode = "bottom" | "modal" | "right";
export type SettingsTab = "general" | "accounts" | "splits";

export type ImapSyncMode = "flags_and_triage" | "full_with_splits";

export interface ImapSyncConfig {
  readonly mode: ImapSyncMode;
  readonly inbox_folder: string;
  readonly archive_folder: string;
  readonly trash_folder: string;
  readonly snoozed_folder: string;
  readonly split_folders: {
    readonly updates: string;
    readonly forums: string;
    readonly promotions: string;
  };
  readonly delimiter: string;
  readonly last_synced_folders: readonly string[];
}

export interface CustomSplitInbox {
  readonly id: string;
  readonly name: string;
  readonly enabled: boolean;
  readonly senders: readonly string[];
  readonly keywords: readonly string[];
  readonly accounts: readonly string[];
  readonly unreadOnly: boolean;
  readonly imapFolder: string;
}

export type ActiveSplitSelection = SplitCategory | "all" | `custom:${string}`;

export interface AppSettings {
  readonly readerLayout: ReaderLayoutMode;
  readonly compactListRows: boolean;
  readonly showContextLens: boolean;
  readonly showKeyboardHints: boolean;
  readonly splitListPercent: number;
  readonly sidebarCollapsed: boolean;
  readonly enableSplitInbox: boolean;
  readonly customSplits: readonly CustomSplitInbox[];
}

export interface FrappeAppEntry {
  readonly name: string;
  readonly title: string;
  readonly logo: string;
  readonly route: string;
}

export interface TeammateSummary {
  readonly name: string;
  readonly full_name: string;
  readonly user_image: string;
}

export interface ComposePrefill {
  readonly to: string;
  readonly subject: string;
  readonly body: string;
  readonly account?: string;
  readonly attachments?: readonly AttachmentRef[];
  readonly forward?: boolean;
}

export interface ComposeSession {
  readonly threadId: string | null;
  readonly prefill: ComposePrefill | null;
  readonly clientDraftId: string;
  clientDraftRevision: number;
}

export interface BootPayload {
  readonly user: string;
  readonly user_full_name: string;
  readonly user_image: string;
  readonly brand_name: string;
  readonly brand_logo: string;
  readonly apps: readonly FrappeAppEntry[];
  readonly teammates: readonly TeammateSummary[];
  readonly user_settings: Record<string, unknown>;
  readonly csrf_token: string;
  readonly sitename: string;
  readonly socketio_url?: string;
}
