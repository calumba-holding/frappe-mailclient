import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { getPlatform } from "@/platform";
import { useMailStore } from "./mail";

function accounts(...disabled: string[]) {
  return ["a", "b"].map((name) => ({
    name, label: name, email_id: name + "@example.org", signature: "",
    enable_incoming: true, enable_outgoing: true, default_incoming: false, default_outgoing: false,
    enabled_in_mailclient: !disabled.includes(name),
  }));
}

function response(data: unknown) {
  return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
}

function inbox() {
  const store = useMailStore(createPinia());
  store.accounts = accounts();
  const http = vi.spyOn(getPlatform(), "httpFetch").mockImplementation(async (request) => {
    if (request.url.includes(".list_conversations")) return response({ conversations: [], latest_seq: 0 });
    return response([]);
  });
  return { store, http };
}

function deferred() {
  let resolve!: (result: ReturnType<typeof response>) => void;
  const promise = new Promise<ReturnType<typeof response>>((done) => { resolve = done; });
  return { resolve, promise };
}

afterEach(() => vi.restoreAllMocks());

it("shows both toggles immediately, serializes writes and rolls back only the refused account", async () => {
  const { store, http } = inbox();
  const first = deferred();
  http.mockImplementation(async (request) => {
    if (request.method === "POST") {
      if (request.body?.includes('"email_account":"a"')) return first.promise;
      throw new Error("Refused");
    }
    return response(request.url.includes(".list_conversations") ? { conversations: [], latest_seq: 0 } : []);
  });
  const a = store.toggleAccountEnabled("a");
  const b = store.toggleAccountEnabled("b");
  expect(store.accounts).toEqual(accounts("a", "b"));
  expect(http).toHaveBeenCalledTimes(1);
  first.resolve(response(accounts("a")));
  await Promise.all([a, b]);
  expect(http.mock.calls.filter(([req]) => req.method === "POST")).toHaveLength(2);
  expect(store.accounts).toEqual(accounts("a"));
  expect(store.toast?.tone).toBe("error");
  store.dismissToast();
});

it("keeps a confirmed preference when loading the mailbox fails", async () => {
  const { store, http } = inbox();
  http.mockResolvedValueOnce(response(accounts("a"))).mockRejectedValueOnce(new Error("Offline"));
  await store.toggleAccountEnabled("a");
  expect(store.accounts).toEqual(accounts("a"));
  expect(store.toast?.tone).toBe("amber");
  store.dismissToast();
});

it("ignores an older account list even if the new mailbox refresh fails", async () => {
  const { store, http } = inbox();
  const old = deferred();
  const started = deferred();
  let lists = 0;
  http.mockImplementation(async (request) => {
    if (request.url.includes(".list_accounts")) {
      started.resolve(response([]));
      return old.promise;
    }
    if (request.method === "POST") return response(accounts("a"));
    if (request.url.includes(".list_conversations")) {
      if (++lists > 1) throw new Error("Offline");
      return response({ conversations: [], latest_seq: 0 });
    }
    return response([]);
  });
  const refresh = store.bootstrap();
  await started.promise;
  await store.toggleAccountEnabled("a");
  old.resolve(response(accounts()));
  await refresh;
  expect(store.accounts).toEqual(accounts("a"));
  store.dismissToast();
});

it("drops a pending enable-all reply and its queued writes on profile change", async () => {
  const { store, http } = inbox();
  store.accounts = accounts("a", "b");
  const first = deferred();
  http.mockReturnValueOnce(first.promise);
  const all = store.enableAllAccounts();
  store.currentUser = "other@example.org";
  store.accounts = accounts("a");
  first.resolve(response(accounts("b")));
  await all;
  expect(http).toHaveBeenCalledTimes(1);
  expect(store.accounts).toEqual(accounts("a"));
  expect(store.toast).toBeNull();
});
