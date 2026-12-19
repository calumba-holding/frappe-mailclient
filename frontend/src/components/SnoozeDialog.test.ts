import { createPinia } from "pinia";
import { createApp, nextTick } from "vue";
import { afterEach, expect, it, vi } from "vitest";
import { useMailStore } from "@/stores/mail";
import SnoozeDialog from "./SnoozeDialog.vue";

afterEach(() => vi.useRealTimers());

it.each(["snooze", "reply_reminder"] as const)("resolves %s on each opening and rejects expired times", async (mode) => {
  vi.useFakeTimers({ now: new Date(2026, 11, 31, 22) });
  const root = document.createElement("div");
  const pinia = createPinia();
  const app = createApp(SnoozeDialog).use(pinia);
  const store = useMailStore(pinia);
  store.selectedThreadId = "work";
  store.snoozeMode = mode;
  store.showSnoozeDialog = true;
  app.mount(root);
  try {
    expect(root.textContent).toContain(new Date(2027, 0, 1, 9).toLocaleString());
    store.showSnoozeDialog = false;
    await nextTick();
    vi.setSystemTime(new Date(2027, 0, 1, 22));
    store.showSnoozeDialog = true;
    await nextTick();
    expect(root.textContent).toContain(new Date(2027, 0, 2, 9).toLocaleString());

    const form = root.querySelector("form");
    const field = root.querySelector("input");
    const confirm = root.querySelector<HTMLButtonElement>('[type="submit"]');
    if (!field || !form || !confirm) throw new Error("Missing snooze form");
    field.value = "yesterday";
    field.dispatchEvent(new Event("input"));
    await nextTick();
    expect(confirm.disabled).toBe(true);
    field.value = "in 1 hour";
    field.dispatchEvent(new Event("input"));
    await nextTick();
    expect(confirm.disabled).toBe(false);

    vi.setSystemTime(new Date(2027, 0, 2, 1));
    form.dispatchEvent(new Event("submit", { cancelable: true }));
    await nextTick();
    expect(store.showSnoozeDialog).toBe(true);
    expect(confirm.disabled).toBe(true);
    expect(root.textContent).toContain("in the future");
  } finally {
    app.unmount();
    store.$dispose();
  }
});
