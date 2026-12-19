import { computed, ref } from "vue";
import { callMailApi, MailApiError } from "@/client/api";
import type { ImapFolderName } from "@/client/types";

interface MessageHeader {
  uid: number;
  subject: string;
  from: string;
  to: string;
  date: string;
}

interface MailboxPage {
  mailbox: string;
  uidvalidity: string;
  messages: MessageHeader[];
  before: number;
}

interface SentReport {
  digest: string;
  missing: number;
  verified: number;
  present: number;
  unconfirmed: number;
  unavailable: number;
  ambiguous: number;
}

export function useImapMailbox(emailAccount: string, folder: ImapFolderName) {
  const params = { email_account: emailAccount, folder };
  const page = ref<MailboxPage | null>(null);
  const loading = ref(false);
  const error = ref("");
  const openUid = ref<number | null>(null);
  const detail = ref<{ body: string; truncated: boolean } | null>(null);
  let request = 0;

  const checking = ref<"preview" | "restore" | null>(null);
  const report = ref<SentReport | null>(null);
  const restoreError = ref("");
  const pending = computed(() => report.value && report.value.missing > 0 && !report.value.verified);
  const skipped = computed(() => {
    const result = report.value;
    return result ? result.unconfirmed + result.unavailable + result.ambiguous : 0;
  });

  async function checkSent(action: "preview" | "restore"): Promise<void> {
    const digest = report.value?.digest;
    if (checking.value || (action === "restore" && !digest)) return;
    checking.value = action;
    report.value = null;
    restoreError.value = "";
    try {
      report.value = await callMailApi<SentReport>("restore_sent", {
        email_account: emailAccount, action, ...(action === "restore" ? { digest } : {}),
      });
    } catch {
      restoreError.value = action === "restore"
        ? "Could not confirm all copies. Check for missing messages again."
        : "Could not check the Sent folder. Try again later.";
    } finally {
      if (action === "restore") await load();
      checking.value = null;
    }
  }

  function identity() {
    return { uidvalidity: page.value?.uidvalidity, mailbox: page.value?.mailbox };
  }

  async function load(before = 0): Promise<void> {
    const current = ++request;
    // A manual refresh invalidates the previously checked Sent snapshot.
    if (!before && checking.value !== "restore") {
      report.value = null;
      restoreError.value = "";
    }
    openUid.value = null;
    detail.value = null;
    loading.value = true;
    error.value = "";
    try {
      const next = await callMailApi<MailboxPage>("read_imap_folder", {
        ...params, ...(before ? { ...identity(), before } : {}),
      });
      if (request !== current) return;
      if (before && page.value) {
        // EXPUNGE can shift sequence numbers between pages. UIDs stay stable.
        const existing = new Set(page.value.messages.map((message) => message.uid));
        next.messages = [...page.value.messages, ...next.messages.filter((message) => !existing.has(message.uid))];
      }
      page.value = next;
    } catch (err) {
      if (request !== current) return;
      if (!before) page.value = null;
      error.value = err instanceof MailApiError ? err.message : "Could not load folder.";
    } finally {
      if (request === current) loading.value = false;
    }
  }

  async function toggle(uid: number): Promise<void> {
    const current = ++request;
    error.value = "";
    openUid.value = openUid.value === uid ? null : uid;
    detail.value = null;
    if (!openUid.value) return;
    try {
      const result = await callMailApi<{ body: string; truncated: boolean }>(
        "read_imap_folder", { ...params, ...identity(), uid },
      );
      if (request === current) detail.value = result;
    } catch (err) {
      if (request !== current) return;
      openUid.value = null;
      error.value = err instanceof MailApiError ? err.message : "Could not open message.";
    }
  }

  return { page, loading, error, openUid, detail, checking, report, restoreError, pending, skipped, checkSent, load, toggle };
}
