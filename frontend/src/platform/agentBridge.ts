import type { ReaderLayoutMode, ViewFolder } from "@/client/types";
import { getPlatform } from "@/platform";
import type { AgentRpcRequest } from "@/platform/types";
import type { useMailStore } from "@/stores/mail";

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

function asString(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}

/**
 * UI-plane desktop agent bridge.
 *
 * Data-plane reads, FTS5 search, sync, and all webmcp/mcp mutations execute directly in Rust
 * (`agent_server.rs`) so they work headlessly even when the macOS window is hidden or App Napped.
 * Only pure UI-state tools run here in the webview, and none of them issue `human_ui` server writes.
 */
export function registerDesktopAgentBridge(store: ReturnType<typeof useMailStore>): () => void {
  const platform = getPlatform();
  if (platform.kind !== "desktop") {
    return () => undefined;
  }

  async function executeUiTool(name: string, args: Record<string, unknown>): Promise<unknown> {
    if (name === "mail.ui.get_active_context") {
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
    }

    if (name === "mail.ui.select_conversation") {
      const threadId = asString(args.thread_id).trim();
      if (!threadId) {
        return { ok: false, error: "thread_id is required." };
      }
      // Pure UI selection: never writes server read state from WebView (use Rust mail.ui.toggle_flag instead).
      await store.selectThread(threadId, undefined, false, "webmcp");
      return {
        ok: true,
        selectedThreadId: store.selectedThreadId,
        subject: store.activeConversation?.thread.subject ?? null,
      };
    }

    if (name === "mail.ui.navigate") {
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
      // Pure local UI layout update — skip server save_user_settings so no human_ui write leaks.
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
        store.updateSettings(settingsPatch, false);
      }
      return {
        ok: true,
        activeFolder: store.activeFolder,
        selectedAccount: store.selectedAccount,
        searchQuery: store.searchQuery,
        readerLayout: store.settings.readerLayout,
        sidebarCollapsed: store.settings.sidebarCollapsed,
      };
    }

    if (name === "mail.ui.open_dialog") {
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
    }

    if (name === "mail.ui.open_composer") {
      const threadId = asString(args.thread_id).trim();
      const opened = threadId
        ? await store.openReplyComposer(threadId, "webmcp")
        : store.openNewComposer({
            to: asString(args.to),
            subject: asString(args.subject),
            body: asString(args.body),
          });
      if (!opened) {
        throw new Error(
          threadId ? "Could not open a reply to this conversation." : "The composer is busy with another message.",
        );
      }
      return threadId ? { ok: true, mode: "reply", threadId } : { ok: true, mode: "new" };
    }

    throw new Error(`Unsupported UI-plane tool '${name}'.`);
  }

  async function handleRpc(req: AgentRpcRequest): Promise<void> {
    try {
      if (req.method !== "tools/call") {
        await platform.replyAgentRpc({
          id: req.id,
          ok: false,
          error: `Unsupported UI RPC method '${req.method}'.`,
        });
        return;
      }
      const toolName = asString(req.params.name);
      const rawArgs = req.params.arguments;
      const toolArgs =
        rawArgs && typeof rawArgs === "object" && !Array.isArray(rawArgs)
          ? (rawArgs as Record<string, unknown>)
          : {};
      const result = await executeUiTool(toolName, toolArgs);
      await platform.replyAgentRpc({ id: req.id, ok: true, result });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Desktop UI tool execution failed.";
      await platform.replyAgentRpc({ id: req.id, ok: false, error: msg });
    }
  }

  const unlisten = platform.onAgentRpc((req) => {
    void handleRpc(req);
  });
  void platform.setWebviewReady(true);

  return () => {
    void platform.setWebviewReady(false);
    unlisten();
  };
}
