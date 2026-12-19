import { emit } from "@tauri-apps/api/event";
import { clearMocks, mockIPC } from "@tauri-apps/api/mocks";
import { createPinia } from "pinia";
import { createApp, nextTick } from "vue";
import { expect, it, vi } from "vitest";
import App from "@/App.vue";
import { useMailStore } from "@/stores/mail";

const menu = (action: string) => emit("mailclient://menu-action", action);
const settle = () => new Promise<void>((resolve) => setImmediate(resolve));

it("opens and refreshes the selected account's Sent and Spam folders from the desktop menu", async () => {
  vi.stubGlobal("isTauri", true);
  const reads: unknown[] = [];
  mockIPC((command, args) => {
    if (command === "get_server_config") return { server_url: "", recent_urls: [] };
    if (command !== "frappe_http_request") return null;
    const { request } = args as { request: { url: string; body: string } };
    reads.push(request.url.endsWith(".read_imap_folder") ? JSON.parse(request.body) : request.url);
    const data = { mailbox: "Inbox", uidvalidity: "1", messages: [], before: 0 };
    return { status: 200, ok: true, body_text: JSON.stringify({ message: { ok: true, data } }) };
  }, { shouldMockEvents: true });

  const pinia = createPinia();
  const app = createApp(App).use(pinia);
  const store = useMailStore(pinia);
  const root = document.createElement("div");
  app.mount(root);
  try {
    await settle();
    await menu("go_sent");
    expect(store.activeFolder).toBe("inbox");
    store.accounts = ["Sales", "Work"].map((name) => ({
      name, label: name, email_id: name + "@example.org", signature: "",
      enable_incoming: true, enable_outgoing: true, enabled_in_mailclient: true,
      default_incoming: false, default_outgoing: false,
    }));
    store.authState = "authenticated";
    store.selectedAccount = "Work";
    await nextTick();
    for (const folder of ["sent", "junk"]) {
      const expected = [{ email_account: "Work", folder }];
      await menu("go_" + folder);
      await settle();
      expect(root.querySelector(`[data-testid="imap-${folder}"]`)).toBeTruthy();
      expect(reads.splice(0)).toEqual(expected);
      await menu("refresh");
      await settle();
      expect(reads.splice(0)).toEqual(expected);
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "r", metaKey: true }));
      await settle();
      expect(reads.splice(0)).toEqual(expected);
    }
  } finally {
    app.unmount();
    store.$dispose();
    clearMocks();
    vi.unstubAllGlobals();
  }
});
