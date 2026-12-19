import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "assign" | "close";

const inbox = host({
  open() {
    const platform = getPlatform();
    const previous = { ...platform };
    const queued: string[] = [];
    Object.assign(platform, {
      kind: "desktop",
      offlineStore: {
        enqueueOp: async (_server: string, _user: string, op: { op_name: string }) => queued.push(op.op_name),
        saveSnapshot: async () => {},
      },
    });
    const store = openInbox(["work"]);
    store.serverUrl = "https://mail.example.org";
    store.currentUser = "alice@example.org";
    platform.httpFetch = async (request) => {
      // The write succeeded, then the connection dropped while reloading the list.
      if (request.method === "GET") throw new Error("Offline");
      const data = request.url.endsWith(".create_todo")
        ? { name: "new", thread_id: "work", status: "Open" }
        : { name: "existing", thread_id: "work", status: "Closed" };
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
    };
    return { store, previous, queued };
  },
  async act({ store }, action: Action) {
    if (action === "close") await store.updateTodoStatus("existing", "Closed");
    else await store.createTodo({
      thread_id: "work", allocated_to: "bob@example.org", description: "Follow up", priority: "Medium",
    });
  },
  observe: ({ queued }) => [...queued],
  close({ store, previous }) {
    Object.assign(getPlatform(), previous);
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "confirmed-todos",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("assign"), choice("close")],
  act: (w, action) => { w.hosts.inbox.send(action); },
  check({ snapshots }) {
    expect(snapshots.inbox.includes("create_todo"), "no-repeat-assignment").toEqual(false);
    expect(snapshots.inbox.includes("update_todo"), "no-repeat-status").toEqual(false);
  },
});
