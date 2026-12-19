import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { openLive } from "./liveSocket";

type Action = "gap" | "clear" | "preview";

const inbox = host({
  open: () => openLive(),
  async act({ store, wire, server, resume }, action: Action) {
    if (action === "gap") {
      wire.disconnect();
      server.version++;
      resume();
    } else if (action === "preview") await store.selectThread("work", undefined, false);
    else store.selectedThreadId = null;
    await new Promise<void>((resolve) => setImmediate(resolve));
  },
  observe: ({ store, server }) => ({
    row: store.conversations[0]?.thread_rev,
    selected: store.selectedThreadId,
    detail: store.activeConversation?.thread.thread_rev,
    ...server,
  }),
  close: (app) => app.close(),
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "live-gap",
  hosts: { inbox },
  concurrency: 2,
  maxSteps: 10,
  choices: () => [choice("gap"), choice("clear"), choice("preview")],
  act(w, action) { w.hosts.inbox.send(action); },
  check({ snapshots }) {
    const { row, detail, selected, version, writes } = snapshots.inbox;
    expect(writes, "gap-is-read-only").toEqual(0);
    expect(row, "missed-updates-loaded").toEqual(version);
    if (selected) expect(detail, "reader-catches-up").toEqual(version);
  },
});
