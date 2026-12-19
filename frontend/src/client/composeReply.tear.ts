import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { replyTarget } from "./compose";
import type { MessageItem } from "./types";

type Action = "send" | "receive" | "send-group" | "follow-up";
const me = "me@example.org";
const client = "sam@example.org";
const team = "team@example.org";

const thread = host({
  open: () => [] as MessageItem[],
  act(messages, action: Action) {
    const incoming = action === "receive";
    const recipients = action === "send-group" ? client + ", " + team
      : action === "follow-up" ? team : client;
    messages.push({
      name: action, subject: "", sender: incoming ? client : me, sender_full_name: "",
      recipients: incoming ? me : recipients, cc: "", body_html: "",
      sent_or_received: incoming ? "Received" : "Sent",
      communication_date: "", message_id: "", has_attachment: false,
    });
  },
  observe(messages) {
    const { to, quoted } = replyTarget(messages);
    return { to, quoted: quoted?.name, incoming: messages.some((m) => m.sender === client) };
  },
});

export default test<Action, undefined, { thread: typeof thread }>({
  id: "composer-reply",
  maxSteps: 10,
  hosts: { thread },
  choices: () => [choice("send"), choice("receive"), choice("send-group"), choice("follow-up")],
  act(w, action) { w.hosts.thread.send(action); },
  reply(w, sent) {
    const { to, quoted, incoming } = w.snapshots.thread;
    expect(quoted, "reply-quotes-source").toEqual(incoming ? "receive" : sent.action);
    if (incoming) expect(to, "reply-to-inbound").toEqual(client);
    else if (sent.action === "send-group") expect(to, "choose-group-recipient").toEqual("");
    else expect(to, "sent-reply-target").toEqual(sent.action === "follow-up" ? team : client);
  },
});
