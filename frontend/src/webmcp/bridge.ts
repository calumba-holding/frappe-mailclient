import type { useMailStore } from "@/stores/mail";

interface WebMcpToolDefinition {
  readonly name: string;
  readonly description: string;
  readonly inputSchema: Record<string, unknown>;
  readonly execute: (args: Record<string, unknown>) => Promise<unknown>;
}

interface ModelContextLike {
  registerTool: (tool: WebMcpToolDefinition) => void;
  listTools?: () => WebMcpToolDefinition[];
  callTool?: (name: string, args: Record<string, unknown>) => Promise<unknown>;
  providerKind?: "native" | "polyfill";
}

interface PolyfillModelContext extends ModelContextLike {
  readonly tools: Map<string, WebMcpToolDefinition>;
}

function createPolyfillContext(): PolyfillModelContext {
  const tools = new Map<string, WebMcpToolDefinition>();
  return {
    tools,
    providerKind: "polyfill",
    registerTool(tool: WebMcpToolDefinition) {
      tools.set(tool.name, tool);
    },
    listTools() {
      return Array.from(tools.values());
    },
    async callTool(name: string, args: Record<string, unknown>) {
      const tool = tools.get(name);
      if (!tool) {
        throw new Error(`WebMCP tool '${name}' is not registered.`);
      }
      return tool.execute(args);
    },
  };
}

export function registerWebMcpTools(store: ReturnType<typeof useMailStore>): {
  providerKind: "native" | "polyfill";
  toolNames: string[];
} {
  const docTarget = document as unknown as { modelContext?: ModelContextLike };
  const navTarget = navigator as unknown as { modelContext?: ModelContextLike };

  let context: ModelContextLike;
  let providerKind: "native" | "polyfill" = "polyfill";

  if (docTarget.modelContext && typeof docTarget.modelContext.registerTool === "function") {
    context = docTarget.modelContext;
    providerKind = context.providerKind ?? "native";
  } else if (navTarget.modelContext && typeof navTarget.modelContext.registerTool === "function") {
    context = navTarget.modelContext;
    providerKind = context.providerKind ?? "native";
  } else {
    context = createPolyfillContext();
    docTarget.modelContext = context;
    navTarget.modelContext = context;
  }

  const definitions: WebMcpToolDefinition[] = [
    {
      name: "mail.ui.get_active_context",
      description:
        "Return the user's live mailclient UI context (active account, folder, selected conversation, revision, linked DocTypes, open ToDos, and latency telemetry).",
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
      execute: async () => {
        const active = store.activeConversation;
        return {
          providerKind,
          user: store.currentUser,
          activeAccount: store.selectedAccount,
          activeFolder: store.activeFolder,
          selectedThreadId: store.selectedThreadId,
          threadRev: active?.thread.thread_rev ?? null,
          linkedEntities: active?.context_lens.linked_entities ?? [],
          openTodos: active?.todos ?? [],
          pendingProposals: store.pendingProposalCount,
        };
      },
    },
    {
      name: "mail.ui.select_conversation",
      description: "Open a conversation in the live UI by thread_id.",
      inputSchema: {
        type: "object",
        required: ["thread_id"],
        properties: { thread_id: { type: "string" } },
      },
      execute: async (args) => {
        const threadId = String(args.thread_id ?? "");
        await store.selectThread(threadId);
        return { selectedThreadId: store.selectedThreadId };
      },
    },
    {
      name: "mail.ui.triage",
      description:
        "Apply a triage action (archive, move_to_inbox, snooze, trash) through the live UI store with WebMCP policy enforcement.",
      inputSchema: {
        type: "object",
        required: ["thread_id", "action"],
        properties: {
          thread_id: { type: "string" },
          action: { type: "string" },
          snooze_until: { type: "string" },
        },
      },
      execute: async (args) => {
        const threadId = String(args.thread_id ?? store.selectedThreadId ?? "");
        const action = String(args.action ?? "");
        if (
          action !== "archive" &&
          action !== "snooze" &&
          action !== "trash" &&
          action !== "move_to_inbox"
        ) {
          return {
            ok: false,
            error: `Unsupported triage action '${action}'. Allowed: archive, move_to_inbox, snooze, trash.`,
          };
        }
        await store.runTriage(threadId, action, {
          ...(typeof args.snooze_until === "string" ? { snooze_until: args.snooze_until } : {}),
          via: "webmcp",
        });
        const failed = store.toast?.tone === "error";
        return { ok: !failed, threadId, action, notice: store.toast?.message ?? null };
      },
    },
    {
      name: "mail.ui.link_doctype",
      description: "Link the active or named conversation to a Frappe DocType Activity Log.",
      inputSchema: {
        type: "object",
        required: ["link_doctype", "link_name"],
        properties: {
          thread_id: { type: "string" },
          link_doctype: { type: "string" },
          link_name: { type: "string" },
        },
      },
      execute: async (args) => {
        const threadId = String(args.thread_id ?? store.selectedThreadId ?? "");
        await store.linkDocType(
          threadId,
          String(args.link_doctype ?? ""),
          String(args.link_name ?? ""),
          "webmcp",
        );
        const failed = store.toast?.tone === "error";
        return { ok: !failed, threadId, notice: store.toast?.message ?? null };
      },
    },
    {
      name: "mail.ui.assign_todo",
      description:
        "Create a scoped native Frappe ToDo and Mail Handoff for a teammate or server MCP Agent User.",
      inputSchema: {
        type: "object",
        required: ["allocated_to", "description"],
        properties: {
          thread_id: { type: "string" },
          allocated_to: { type: "string" },
          description: { type: "string" },
          priority: { type: "string", enum: ["High", "Medium", "Low"] },
        },
      },
      execute: async (args) => {
        const threadId = String(args.thread_id ?? store.selectedThreadId ?? "");
        const prioRaw = String(args.priority ?? "Medium");
        const priority = prioRaw === "High" || prioRaw === "Low" ? prioRaw : "Medium";
        await store.createTodo(
          {
            thread_id: threadId,
            allocated_to: String(args.allocated_to ?? ""),
            description: String(args.description ?? ""),
            priority,
          },
          "webmcp",
        );
        const failed = store.toast?.tone === "error";
        return { ok: !failed, threadId, notice: store.toast?.message ?? null };
      },
    },
    {
      name: "mail.ui.propose_draft",
      description:
        "Write an unsealed collaborative reply draft visible live in the user's composer. Never sends without a human Send Seal.",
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
      },
      execute: async (args) => {
        const recipients = Array.isArray(args.recipients)
          ? args.recipients.map((v) => String(v))
          : [];
        const draft = await store.saveDraft(
          {
            email_account: String(args.email_account ?? ""),
            thread_id: args.thread_id ? String(args.thread_id) : store.selectedThreadId,
            recipients,
            subject: String(args.subject ?? ""),
            body_html: String(args.body_html ?? ""),
            rationale: String(args.rationale ?? "Proposed by browser WebMCP agent"),
          },
          "webmcp",
        );
        return { ok: Boolean(draft), draft };
      },
    },
  ];

  for (const def of definitions) {
    context.registerTool(def);
  }

  return {
    providerKind,
    toolNames: definitions.map((d) => d.name),
  };
}
