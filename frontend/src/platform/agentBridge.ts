import { callMailApi } from "@/client/api";
import type { ContextEntity, ReaderLayoutMode, ViewFolder } from "@/client/types";
import { getPlatform } from "@/platform";
import type { AgentRpcRequest } from "@/platform/types";
import type { FlagActionKind, SplitCategory, TriageActionKind } from "@/policy/triage";
import type { useMailStore } from "@/stores/mail";

interface DesktopAgentTool {
  readonly name: string;
  readonly description: string;
  readonly tier: "read_only" | "reversible_local";
  readonly inputSchema: Record<string, unknown>;
  readonly execute: (args: Record<string, unknown>) => Promise<unknown>;
}

const VALID_FOLDERS: ReadonlySet<string> = new Set<ViewFolder>([
  "inbox",
  "archived",
  "snoozed",
  "trashed",
  "all",
  "starred",
  "pinned",
  "proposals",
  "todos",
]);

const VALID_TRIAGE_ACTIONS: ReadonlySet<string> = new Set<TriageActionKind>([
  "archive",
  "move_to_inbox",
  "snooze",
  "trash",
  "set_reply_reminder",
  "clear_reply_reminder",
  "set_split",
]);

const VALID_FLAG_ACTIONS: ReadonlySet<string> = new Set<FlagActionKind>([
  "mark_read",
  "mark_unread",
  "star",
  "unstar",
  "pin",
  "unpin",
]);

const VALID_SPLITS: ReadonlySet<string> = new Set<SplitCategory>([
  "primary",
  "updates",
  "forums",
  "promotions",
]);

function stripHtmlTags(html: string): string {
  let out = "";
  let inTag = false;
  for (const ch of html) {
    if (ch === "<") {
      inTag = true;
      out += " ";
    } else if (ch === ">") {
      inTag = false;
    } else if (!inTag) {
      out += ch;
    }
  }
  return out.split(/\s+/).join(" ").trim();
}

function asString(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}

function asStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.map((item) => String(item).trim()).filter(Boolean);
}

function createDesktopAgentTools(store: ReturnType<typeof useMailStore>): readonly DesktopAgentTool[] {
  return [
    {
      name: "mail.ui.get_server_status",
      description:
        "Return the desktop app's authentication status, connected Frappe ERP server URL, current user, enabled accounts, and unread count.",
      tier: "read_only",
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
      execute: async () => ({
        authState: store.authState,
        isAuthenticated: store.isAuthenticated,
        serverUrl: store.serverUrl,
        currentUser: store.currentUser,
        currentUserFullName: store.currentUserFullName,
        enabledAccounts: store.enabledAccounts.map((a) => ({
          name: a.name,
          label: a.label,
          email_id: a.email_id,
        })),
        totalInboxUnread: store.totalInboxUnread,
        latestSeq: store.latestSeq,
        isOffline: store.isOffline,
        pendingSyncCount: store.pendingSyncCount,
        syncingOutbox: store.syncingOutbox,
      }),
    },
    {
      name: "mail.ui.search_offline_fts",
      description:
        "Run a fast local SQLite FTS5 full-text search across cached subjects, snippets, participants, and message bodies (works offline).",
      tier: "read_only",
      inputSchema: {
        type: "object",
        required: ["query"],
        properties: {
          query: { type: "string" },
          limit: { type: "integer", minimum: 1, maximum: 200 },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const query = asString(args.query).trim();
        const limit = typeof args.limit === "number" ? args.limit : 50;
        const threadIds = await store.searchOfflineFts(query, limit);
        const byId = new Map(store.conversations.map((c) => [c.thread_id, c]));
        const matches = threadIds
          .map((id) => byId.get(id))
          .filter((row): row is NonNullable<typeof row> => Boolean(row));
        return { query, total: matches.length, threadIds, conversations: matches };
      },
    },
    {
      name: "mail.ui.sync_outbox",
      description:
        "Flush queued offline SQLite mutations to the connected Frappe server and refresh the local cache.",
      tier: "reversible_local",
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
      execute: async () => {
        const result = await store.flushOutbox();
        return {
          ok: true,
          isOffline: store.isOffline,
          synced: result.synced,
          remaining: result.remaining,
        };
      },
    },
    {
      name: "mail.ui.get_active_context",
      description:
        "Return the user's live Frappe Mail desktop UI context (active account, folder, split, search query, selected conversation, linked ERP DocTypes, open ToDos, proposals, composer state).",
      tier: "read_only",
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
      execute: async () => {
        const active = store.activeConversation;
        return {
          authState: store.authState,
          serverUrl: store.serverUrl,
          user: store.currentUser,
          activeAccount: store.selectedAccount,
          activeFolder: store.activeFolder,
          activeSplit: store.activeSplit,
          searchQuery: store.searchQuery,
          readerLayout: store.settings.readerLayout,
          sidebarCollapsed: store.settings.sidebarCollapsed,
          selectedThreadId: store.selectedThreadId,
          selectedThreadIds: store.selectedThreadIds,
          threadRev: active?.thread.thread_rev ?? null,
          subject: active?.thread.subject ?? null,
          linkedEntities: active?.context_lens.linked_entities ?? [],
          openTodos: active?.todos ?? [],
          pendingProposals: store.pendingProposalCount,
          composerOpen: store.showComposer,
          activeDraftId: store.activeDraft?.name ?? null,
        };
      },
    },
    {
      name: "mail.ui.list_conversations",
      description:
        "List conversations from the live desktop mailbox with optional folder, account, query, unread_only, and limit filters.",
      tier: "read_only",
      inputSchema: {
        type: "object",
        properties: {
          folder: {
            type: "string",
            enum: ["inbox", "archived", "snoozed", "trashed", "all", "starred", "pinned"],
          },
          email_account: { type: "string" },
          query: { type: "string" },
          unread_only: { type: "boolean" },
          limit: { type: "integer", minimum: 1, maximum: 200 },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const folder = asString(args.folder, "inbox");
        const acct = asString(args.email_account);
        const query = asString(args.query).trim().toLowerCase();
        const unreadOnly = args.unread_only === true;
        const rawLimit = typeof args.limit === "number" ? args.limit : 50;
        const limit = Math.max(1, Math.min(200, Math.floor(rawLimit)));

        const filtered = store.conversations
          .filter((row) => {
            if (!store.isAccountEnabled(row.email_account)) return false;
            if (acct && row.email_account !== acct) return false;
            if (unreadOnly && row.seen) return false;
            if (folder === "starred" && !row.starred) return false;
            if (folder === "pinned" && !row.pinned) return false;
            if (
              (folder === "inbox" ||
                folder === "archived" ||
                folder === "snoozed" ||
                folder === "trashed") &&
              row.folder_state !== folder
            ) {
              return false;
            }
            if (query) {
              const hay = `${row.subject} ${row.snippet} ${row.participants.join(" ")}`.toLowerCase();
              if (!hay.includes(query)) return false;
            }
            return true;
          })
          .slice(0, limit);

        return {
          total: filtered.length,
          conversations: filtered,
        };
      },
    },
    {
      name: "mail.ui.get_conversation",
      description:
        "Read a conversation's messages, internal team notes, collaborative drafts, pending proposals, ToDos, linked ERP DocTypes, and available DocType verbs.",
      tier: "read_only",
      inputSchema: {
        type: "object",
        properties: {
          thread_id: { type: "string" },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const threadId = asString(args.thread_id) || store.selectedThreadId || "";
        if (!threadId) {
          return { ok: false, error: "No thread_id provided and no active conversation selected." };
        }
        if (!store.detailCache[threadId]) {
          await store.selectThread(threadId, undefined, false);
        }
        const detail = store.detailCache[threadId];
        if (!detail) {
          return { ok: false, error: `Conversation '${threadId}' could not be loaded.` };
        }
        return {
          ok: true,
          thread: detail.thread,
          messages: detail.messages.map((m) => ({
            name: m.name,
            subject: m.subject,
            sender: m.sender,
            sender_full_name: m.sender_full_name,
            recipients: m.recipients,
            cc: m.cc,
            sent_or_received: m.sent_or_received,
            communication_date: m.communication_date,
            body_text: stripHtmlTags(m.body_html),
            has_attachment: m.has_attachment,
          })),
          comments: detail.comments,
          drafts: detail.drafts,
          proposals: detail.proposals,
          todos: detail.todos,
          context_lens: detail.context_lens,
          active_verbs: store.selectedThreadId === threadId ? store.activeVerbs : [],
        };
      },
    },
    {
      name: "mail.ui.select_conversation",
      description: "Open a conversation in the live macOS Frappe Mail window by thread_id.",
      tier: "read_only",
      inputSchema: {
        type: "object",
        required: ["thread_id"],
        properties: {
          thread_id: { type: "string" },
          mark_read: { type: "boolean" },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const threadId = asString(args.thread_id);
        if (!threadId) {
          return { ok: false, error: "thread_id is required." };
        }
        const markRead = args.mark_read !== false;
        await store.selectThread(threadId, undefined, markRead);
        return {
          ok: true,
          selectedThreadId: store.selectedThreadId,
          subject: store.activeConversation?.thread.subject ?? null,
        };
      },
    },
    {
      name: "mail.ui.navigate",
      description:
        "Control the live desktop UI navigation: switch folder, filter by email account, set search query, switch reading pane layout, or collapse/expand the sidebar.",
      tier: "reversible_local",
      inputSchema: {
        type: "object",
        properties: {
          folder: {
            type: "string",
            enum: [
              "inbox",
              "proposals",
              "todos",
              "snoozed",
              "pinned",
              "starred",
              "archived",
              "trashed",
              "all",
            ],
          },
          email_account: { type: ["string", "null"] },
          search_query: { type: "string" },
          reader_layout: { type: "string", enum: ["bottom", "modal", "right"] },
          sidebar_collapsed: { type: "boolean" },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        if (typeof args.folder === "string" && VALID_FOLDERS.has(args.folder)) {
          store.activeFolder = args.folder as ViewFolder;
        }
        if (args.email_account === null) {
          store.selectedAccount = null;
        } else if (typeof args.email_account === "string") {
          store.selectedAccount = args.email_account || null;
        }
        if (typeof args.search_query === "string") {
          store.searchQuery = args.search_query;
        }
        const settingsPatch: {
          readerLayout?: ReaderLayoutMode;
          sidebarCollapsed?: boolean;
        } = {};
        if (
          args.reader_layout === "bottom" ||
          args.reader_layout === "modal" ||
          args.reader_layout === "right"
        ) {
          settingsPatch.readerLayout = args.reader_layout;
        }
        if (typeof args.sidebar_collapsed === "boolean") {
          settingsPatch.sidebarCollapsed = args.sidebar_collapsed;
        }
        if (Object.keys(settingsPatch).length > 0) {
          store.updateSettings(settingsPatch);
        }
        return {
          ok: true,
          activeFolder: store.activeFolder,
          selectedAccount: store.selectedAccount,
          searchQuery: store.searchQuery,
          readerLayout: store.settings.readerLayout,
          sidebarCollapsed: store.settings.sidebarCollapsed,
        };
      },
    },
    {
      name: "mail.ui.open_dialog",
      description:
        "Open or close a native desktop dialog overlay (settings, command_palette, snooze, link, todo, or close_all).",
      tier: "reversible_local",
      inputSchema: {
        type: "object",
        required: ["dialog"],
        properties: {
          dialog: {
            type: "string",
            enum: ["settings", "command_palette", "snooze", "link", "todo", "close_all"],
          },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const dialog = asString(args.dialog);
        store.showCommandPalette = false;
        store.showSettingsDialog = false;
        store.showSnoozeDialog = false;
        store.showLinkDialog = false;
        store.showTodoDialog = false;
        if (dialog === "settings") store.openSettings("general");
        else if (dialog === "command_palette") store.showCommandPalette = true;
        else if (dialog === "snooze") store.showSnoozeDialog = true;
        else if (dialog === "link") store.showLinkDialog = true;
        else if (dialog === "todo") store.showTodoDialog = true;
        return { ok: true, dialog };
      },
    },
    {
      name: "mail.ui.refresh",
      description: "Refresh accounts, conversations, proposals, and ToDos from the connected Frappe server.",
      tier: "read_only",
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
      execute: async () => {
        await store.bootstrap();
        return {
          ok: true,
          conversationCount: store.conversations.length,
          totalInboxUnread: store.totalInboxUnread,
          latestSeq: store.latestSeq,
        };
      },
    },
    {
      name: "mail.ui.triage",
      description:
        "Apply a triage action (archive, move_to_inbox, snooze, trash, set_reply_reminder, clear_reply_reminder, set_split) with WebMCP policy enforcement.",
      tier: "reversible_local",
      inputSchema: {
        type: "object",
        required: ["action"],
        properties: {
          thread_id: { type: "string" },
          action: {
            type: "string",
            enum: [
              "archive",
              "move_to_inbox",
              "snooze",
              "trash",
              "set_reply_reminder",
              "clear_reply_reminder",
              "set_split",
            ],
          },
          snooze_until: { type: "string" },
          reply_reminder_at: { type: "string" },
          split_category: { type: "string", enum: ["primary", "updates", "forums", "promotions"] },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const threadId = asString(args.thread_id) || store.selectedThreadId || "";
        const action = asString(args.action);
        if (!threadId) return { ok: false, error: "thread_id is required." };
        if (!VALID_TRIAGE_ACTIONS.has(action)) {
          return { ok: false, error: `Unsupported triage action '${action}'.` };
        }
        const splitRaw = asString(args.split_category);
        await store.runTriage(threadId, action as TriageActionKind, {
          ...(typeof args.snooze_until === "string" ? { snooze_until: args.snooze_until } : {}),
          ...(typeof args.reply_reminder_at === "string"
            ? { reply_reminder_at: args.reply_reminder_at }
            : {}),
          ...(VALID_SPLITS.has(splitRaw) ? { split_category: splitRaw as SplitCategory } : {}),
          via: "webmcp",
        });
        const failed = store.toast?.tone === "error";
        return { ok: !failed, threadId, action, notice: store.toast?.message ?? null };
      },
    },
    {
      name: "mail.ui.undo_triage",
      description: "Undo the most recent reversible triage action if not superseded by newer events.",
      tier: "reversible_local",
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
      execute: async () => {
        await store.undoLastTriage("webmcp");
        return { ok: store.toast?.tone !== "error", notice: store.toast?.message ?? null };
      },
    },
    {
      name: "mail.ui.toggle_flag",
      description: "Update a per-user read, star, or pin flag on a conversation.",
      tier: "reversible_local",
      inputSchema: {
        type: "object",
        required: ["action"],
        properties: {
          thread_id: { type: "string" },
          action: {
            type: "string",
            enum: ["mark_read", "mark_unread", "star", "unstar", "pin", "unpin"],
          },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const threadId = asString(args.thread_id) || store.selectedThreadId || "";
        const action = asString(args.action);
        if (!threadId) return { ok: false, error: "thread_id is required." };
        if (!VALID_FLAG_ACTIONS.has(action)) {
          return { ok: false, error: `Unsupported flag action '${action}'.` };
        }
        await store.toggleFlag(threadId, action as FlagActionKind, "webmcp");
        return { ok: store.toast?.tone !== "error", threadId, action };
      },
    },
    {
      name: "mail.ui.list_teammates",
      description: "List active Frappe System Users available for @mentions and ToDo assignment.",
      tier: "read_only",
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
      execute: async () => ({ teammates: store.teammates }),
    },
    {
      name: "mail.ui.add_comment",
      description:
        "Post an internal team comment (optionally with @mentions) on a conversation. Never sent to external email recipients.",
      tier: "reversible_local",
      inputSchema: {
        type: "object",
        required: ["content"],
        properties: {
          thread_id: { type: "string" },
          content: { type: "string" },
          mentions: { type: "array", items: { type: "string" } },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const threadId = asString(args.thread_id) || store.selectedThreadId || "";
        const content = asString(args.content).trim();
        if (!threadId || !content) {
          return { ok: false, error: "thread_id and non-empty content are required." };
        }
        const mentions = asStringArray(args.mentions);
        await store.addComment(threadId, content, mentions, "webmcp");
        return { ok: store.toast?.tone !== "error", threadId, notice: store.toast?.message ?? null };
      },
    },
    {
      name: "mail.ui.list_todos",
      description: "List collaborative native Frappe ToDos visible in the desktop app.",
      tier: "read_only",
      inputSchema: {
        type: "object",
        properties: {
          thread_id: { type: "string" },
          include_closed: { type: "boolean" },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const threadId = asString(args.thread_id);
        const includeClosed = args.include_closed === true;
        const items = store.visibleTodos.filter((t) => {
          if (threadId && t.thread_id !== threadId) return false;
          if (!includeClosed && t.status !== "Open") return false;
          return true;
        });
        return { total: items.length, todos: items };
      },
    },
    {
      name: "mail.ui.assign_todo",
      description:
        "Create a scoped native Frappe ToDo and Mail Handoff for a teammate or MCP Agent User.",
      tier: "reversible_local",
      inputSchema: {
        type: "object",
        required: ["allocated_to", "description"],
        properties: {
          thread_id: { type: "string" },
          allocated_to: { type: "string" },
          description: { type: "string" },
          priority: { type: "string", enum: ["High", "Medium", "Low"] },
          due_date: { type: "string" },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const threadId = asString(args.thread_id) || store.selectedThreadId || "";
        const allocatedTo = asString(args.allocated_to).trim();
        const description = asString(args.description).trim();
        if (!threadId || !allocatedTo || !description) {
          return { ok: false, error: "thread_id, allocated_to, and description are required." };
        }
        const prioRaw = asString(args.priority, "Medium");
        const priority = prioRaw === "High" || prioRaw === "Low" ? prioRaw : "Medium";
        const dueDate = asString(args.due_date).trim();
        await store.createTodo(
          {
            thread_id: threadId,
            allocated_to: allocatedTo,
            description,
            priority,
            ...(dueDate ? { due_date: dueDate } : {}),
          },
          "webmcp",
        );
        return { ok: store.toast?.tone !== "error", threadId, notice: store.toast?.message ?? null };
      },
    },
    {
      name: "mail.ui.update_todo",
      description: "Update the status (Open, Closed, Cancelled) of a collaborative Mail ToDo.",
      tier: "reversible_local",
      inputSchema: {
        type: "object",
        required: ["todo_name", "status"],
        properties: {
          todo_name: { type: "string" },
          status: { type: "string", enum: ["Open", "Closed", "Cancelled"] },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const todoName = asString(args.todo_name).trim();
        const status = asString(args.status);
        if (!todoName || (status !== "Open" && status !== "Closed" && status !== "Cancelled")) {
          return { ok: false, error: "Valid todo_name and status (Open|Closed|Cancelled) are required." };
        }
        await store.updateTodoStatus(todoName, status, "webmcp");
        return { ok: store.toast?.tone !== "error", todoName, status };
      },
    },
    {
      name: "mail.ui.search_doctypes",
      description: "Search Frappe ERP DocTypes permitted for linking to a conversation.",
      tier: "read_only",
      inputSchema: {
        type: "object",
        properties: {
          query: { type: "string" },
          doctype: { type: "string" },
          limit: { type: "integer", minimum: 1, maximum: 20 },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const results = await callMailApi<ContextEntity[]>(
          "search_doctypes",
          {
            query: asString(args.query),
            ...(typeof args.doctype === "string" && args.doctype ? { doctype: args.doctype } : {}),
            limit: typeof args.limit === "number" ? args.limit : 12,
          },
          "GET",
          "webmcp",
        );
        return { results };
      },
    },
    {
      name: "mail.ui.link_doctype",
      description: "Link the active or named conversation to a Frappe ERP DocType Activity Log.",
      tier: "reversible_local",
      inputSchema: {
        type: "object",
        required: ["link_doctype", "link_name"],
        properties: {
          thread_id: { type: "string" },
          link_doctype: { type: "string" },
          link_name: { type: "string" },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const threadId = asString(args.thread_id) || store.selectedThreadId || "";
        const linkDoctype = asString(args.link_doctype).trim();
        const linkName = asString(args.link_name).trim();
        if (!threadId || !linkDoctype || !linkName) {
          return { ok: false, error: "thread_id, link_doctype, and link_name are required." };
        }
        await store.linkDocType(threadId, linkDoctype, linkName, "webmcp");
        return { ok: store.toast?.tone !== "error", threadId, notice: store.toast?.message ?? null };
      },
    },
    {
      name: "mail.ui.execute_doctype_verb",
      description: "Execute a permitted ERP DocType verb or Frappe Workflow action on a linked record.",
      tier: "reversible_local",
      inputSchema: {
        type: "object",
        required: ["doctype", "docname", "verb"],
        properties: {
          thread_id: { type: "string" },
          doctype: { type: "string" },
          docname: { type: "string" },
          verb: { type: "string" },
          params: { type: "object" },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const threadId = asString(args.thread_id) || store.selectedThreadId || "";
        const doctype = asString(args.doctype).trim();
        const docname = asString(args.docname).trim();
        const verbName = asString(args.verb).trim();
        const matched = store.activeVerbs.find(
          (v) => v.doctype === doctype && v.docname === docname && v.verb === verbName,
        );
        if (!threadId || !matched) {
          return {
            ok: false,
            error: "Verb not found in active conversation's permitted DocType verbs. Select the thread first.",
          };
        }
        const params =
          args.params && typeof args.params === "object" && !Array.isArray(args.params)
            ? (args.params as Record<string, unknown>)
            : {};
        await store.executeVerb(threadId, matched, params, "webmcp");
        return { ok: store.toast?.tone !== "error", threadId, verb: verbName };
      },
    },
    {
      name: "mail.ui.list_proposals",
      description: "List pending Agent Proposal Lane items awaiting human review.",
      tier: "read_only",
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
      execute: async () => ({
        pendingCount: store.pendingProposalCount,
        proposals: store.visibleProposals,
      }),
    },
    {
      name: "mail.ui.open_composer",
      description:
        "Open the composer sheet in the live macOS window for a new message or thread reply. Never sends automatically.",
      tier: "reversible_local",
      inputSchema: {
        type: "object",
        properties: {
          thread_id: { type: "string" },
          to: { type: "string" },
          subject: { type: "string" },
          body: { type: "string" },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const threadId = asString(args.thread_id);
        if (threadId) {
          await store.selectThread(threadId, undefined, false);
          await store.openReplyComposer(threadId);
          return { ok: true, mode: "reply", threadId };
        }
        store.openNewComposer({
          to: asString(args.to),
          subject: asString(args.subject),
          body: asString(args.body),
        });
        return { ok: true, mode: "new" };
      },
    },
    {
      name: "mail.ui.propose_draft",
      description:
        "Create or update an unsealed collaborative draft visible live in the user's composer. Never sends without a human Send Seal (GP-03).",
      tier: "reversible_local",
      inputSchema: {
        type: "object",
        required: ["email_account", "recipients", "subject", "body_html"],
        properties: {
          thread_id: { type: "string" },
          email_account: { type: "string" },
          recipients: { type: "array", items: { type: "string" } },
          subject: { type: "string" },
          body_html: { type: "string" },
          rationale: { type: "string" },
        },
        additionalProperties: false,
      },
      execute: async (args) => {
        const recipients = asStringArray(args.recipients);
        const draft = await store.saveDraft(
          {
            email_account: asString(args.email_account),
            thread_id: args.thread_id ? asString(args.thread_id) : store.selectedThreadId,
            recipients,
            subject: asString(args.subject),
            body_html: asString(args.body_html),
            rationale: asString(args.rationale, "Proposed by local desktop agent"),
          },
          "webmcp",
        );
        if (draft) {
          store.showComposer = true;
        }
        return { ok: Boolean(draft), draft };
      },
    },
  ];
}

export function registerDesktopAgentBridge(store: ReturnType<typeof useMailStore>): () => void {
  const platform = getPlatform();
  if (platform.kind !== "desktop") {
    return () => undefined;
  }

  const tools = createDesktopAgentTools(store);
  const byName = new Map(tools.map((t) => [t.name, t]));

  async function handleRpc(req: AgentRpcRequest): Promise<void> {
    try {
      if (req.method === "tools/list") {
        const list = tools.map((t) => ({
          name: t.name,
          description: t.description,
          inputSchema: t.inputSchema,
          annotations: { tier: t.tier },
        }));
        await platform.replyAgentRpc({ id: req.id, ok: true, result: list });
        return;
      }

      if (req.method === "tools/call") {
        const toolName = asString(req.params.name);
        const rawArgs = req.params.arguments;
        const toolArgs =
          rawArgs && typeof rawArgs === "object" && !Array.isArray(rawArgs)
            ? (rawArgs as Record<string, unknown>)
            : {};
        const tool = byName.get(toolName);
        if (!tool) {
          await platform.replyAgentRpc({
            id: req.id,
            ok: false,
            error: `Unknown desktop agent tool '${toolName}'.`,
          });
          return;
        }
        if (
          !store.isAuthenticated &&
          toolName !== "mail.ui.get_server_status" &&
          toolName !== "mail.ui.get_active_context"
        ) {
          await platform.replyAgentRpc({
            id: req.id,
            ok: false,
            error: "Frappe Mail desktop is not signed in yet. Sign in to a Frappe server first.",
          });
          return;
        }
        const outcome = await tool.execute(toolArgs);
        await platform.replyAgentRpc({ id: req.id, ok: true, result: outcome });
        return;
      }

      if (req.method === "resources/list") {
        await platform.replyAgentRpc({
          id: req.id,
          ok: true,
          result: [
            {
              uri: "mailclient://ui/state",
              name: "Live Frappe Mail Desktop State",
              mimeType: "application/json",
            },
            {
              uri: "mailclient://ui/conversations",
              name: "Visible Desktop Conversations",
              mimeType: "application/json",
            },
            {
              uri: "mailclient://ui/active-conversation",
              name: "Active Selected Conversation",
              mimeType: "application/json",
            },
          ],
        });
        return;
      }

      if (req.method === "resources/read") {
        const uri = asString(req.params.uri);
        let payload: unknown;
        if (uri === "mailclient://ui/state") {
          payload = await byName.get("mail.ui.get_active_context")?.execute({});
        } else if (uri === "mailclient://ui/conversations") {
          payload = { conversations: store.visibleConversations };
        } else if (uri === "mailclient://ui/active-conversation") {
          payload = store.activeConversation;
        } else {
          await platform.replyAgentRpc({
            id: req.id,
            ok: false,
            error: `Unknown resource URI '${uri}'.`,
          });
          return;
        }
        await platform.replyAgentRpc({
          id: req.id,
          ok: true,
          result: {
            contents: [
              {
                uri,
                mimeType: "application/json",
                text: JSON.stringify(payload ?? null),
              },
            ],
          },
        });
        return;
      }

      await platform.replyAgentRpc({
        id: req.id,
        ok: false,
        error: `Unsupported agent RPC method '${req.method}'.`,
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Desktop agent tool execution failed.";
      await platform.replyAgentRpc({ id: req.id, ok: false, error: msg });
    }
  }

  return platform.onAgentRpc((req) => {
    void handleRpc(req);
  });
}
