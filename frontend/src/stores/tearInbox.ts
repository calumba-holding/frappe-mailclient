import { createPinia } from "pinia";
import { Window } from "happy-dom";
import { useMailStore } from "./mail";

export function openInbox(names: string[]) {
  const window = new Window();
  Object.assign(globalThis, { window, requestAnimationFrame: window.requestAnimationFrame.bind(window) });
  const store = useMailStore(createPinia());
  store.accounts = names.map((name, i) => ({
    name,
    label: name,
    email_id: name + "@example.org",
    enable_incoming: true,
    enable_outgoing: true,
    default_incoming: i === 0,
    default_outgoing: i === 0,
    signature: "",
    enabled_in_mailclient: true,
  }));
  store.conversations = names.map((name) => ({
    thread_id: name,
    email_account: name,
    root_communication: name,
    subject: name,
    snippet: "",
    participants: [],
    last_message_at: "2026-01-01T00:00:00Z",
    message_count: 1,
    folder_state: "inbox",
    split_category: "primary",
    snooze_until: null,
    reply_reminder_at: null,
    reply_reminder_active: false,
    thread_rev: 1,
    inbound_rev: 1,
    last_triage_op_id: null,
    seen: true,
    starred: false,
    pinned: false,
    claim_holder: null,
    claim_kind: null,
    claim_epoch: 0,
    pending_proposals: 0,
    open_todos: 0,
  }));
  return store;
}
