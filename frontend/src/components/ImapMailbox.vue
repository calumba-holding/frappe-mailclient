<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { RefreshCw } from "lucide-vue-next";
import { callMailApi, MailApiError } from "@/client/api";
import type { EmailAccountSummary, ImapFolderName } from "@/client/types";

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

const props = defineProps<{ account: EmailAccountSummary; folder: ImapFolderName }>();
const params = { email_account: props.account.name, folder: props.folder };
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
      email_account: props.account.name, action, ...(action === "restore" ? { digest } : {}),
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
  openUid.value = null;
  loading.value = true;
  error.value = "";
  try {
    const next = await callMailApi<MailboxPage>("read_imap_folder", {
      ...params, ...(before ? { ...identity(), before } : {}),
    });
    if (request !== current) return;
    if (before && page.value) next.messages = [...page.value.messages, ...next.messages];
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

function displayDate(raw: string): string {
  const date = new Date(raw);
  return Number.isNaN(date.valueOf()) ? "" : date.toLocaleString();
}

onMounted(() => load());
</script>

<template>
  <section class="text-sm">
    <header class="flex items-center justify-between gap-3 border-b border-mc-hairline bg-mc-canvas-soft px-4 py-2 md:px-6">
      <h2 class="min-w-0 truncate mc-w-display">
        {{ account.label || account.name }}
        <span v-if="page" class="ml-2 text-xs text-mc-ink-mute">{{ page.mailbox }}</span>
      </h2>
      <button
        v-if="folder === 'sent' && account.enable_outgoing && !pending"
        type="button" :disabled="loading || !!checking"
        class="ml-auto min-h-11 shrink-0 rounded-lg border border-mc-hairline bg-mc-canvas px-3 text-xs mc-w-cap hover:bg-mc-canvas-soft disabled:opacity-60 md:min-h-8"
        @click="checkSent('preview')"
      >{{ checking === "restore" ? "Restoring…" : checking ? "Checking…" : "Check for missing mail" }}</button>
      <button
        type="button" class="grid h-11 w-11 shrink-0 place-items-center rounded-lg hover:bg-mc-hairline md:h-8 md:w-8"
        :aria-label="`Refresh ${account.name}`" :disabled="loading || !!checking" @click="load()"
      >
        <RefreshCw class="h-4 w-4" :class="{ 'animate-spin': loading }" />
      </button>
    </header>
    <p v-if="restoreError" role="alert" class="px-6 py-4 text-mc-danger">{{ restoreError }}</p>
    <div v-if="report" class="flex flex-wrap items-center gap-3 border-b border-mc-hairline px-4 py-3 md:px-6">
      <div role="status" class="mr-auto">
        <p v-if="pending">Found {{ report.missing }} missing {{ report.missing === 1 ? "copy" : "copies" }} of mail you sent. Restoring won't resend any messages.</p>
        <p v-else-if="report.verified">Restored {{ report.verified }} to Sent.</p>
        <p v-else>No missing copies to restore.</p>
        <p class="mt-1 text-xs text-mc-ink-mute">
          {{ report.present }} already in Sent.
          <span v-if="skipped">{{ skipped }} skipped because the original or its delivery could not be verified.</span>
        </p>
      </div>
      <button
        type="button" class="min-h-11 rounded-lg px-3 text-mc-ink-mute hover:bg-mc-canvas-soft md:min-h-9"
        @click="report = null"
      >{{ pending ? "Cancel" : "Dismiss" }}</button>
      <button
        v-if="pending" type="button" :disabled="loading || !!checking"
        class="min-h-11 rounded-lg bg-mc-primary px-4 mc-w-cap text-white hover:bg-mc-primary-deep md:min-h-9"
        @click="checkSent('restore')"
      >Restore to Sent</button>
    </div>
    <p v-if="error" role="alert" class="px-6 py-4 text-mc-danger">{{ error }}</p>
    <p v-else-if="!page || !page.messages.length" role="status" class="px-6 py-4 text-mc-ink-mute">
      {{ loading ? "Loading messages…" : "No messages in this folder." }}
    </p>
    <article v-for="msg in page?.messages" :key="msg.uid" class="border-b border-mc-hairline">
      <button
        type="button" :aria-expanded="openUid === msg.uid" :disabled="loading"
        class="grid w-full grid-cols-[1fr_auto] items-center gap-x-4 gap-y-1 px-4 py-3 text-left hover:bg-mc-canvas-soft md:grid-cols-[minmax(0,30%)_1fr_auto] md:px-6"
        :class="{ 'bg-mc-canvas-soft': openUid === msg.uid }"
        @click="toggle(msg.uid)"
      >
        <span class="truncate mc-w-display">{{ (folder === "sent" ? msg.to : msg.from) || "—" }}</span>
        <span class="col-span-2 truncate md:col-span-1">{{ msg.subject || "(No subject)" }}</span>
        <span class="col-start-2 row-start-1 text-xs text-mc-ink-mute md:col-start-3">{{ displayDate(msg.date) }}</span>
      </button>
      <div v-if="openUid === msg.uid" class="mx-auto max-w-3xl px-4 py-6 md:px-6">
        <h3 class="mb-2 break-words text-lg mc-w-display">{{ msg.subject || "(No subject)" }}</h3>
        <p class="break-words text-xs text-mc-ink-mute">From {{ msg.from }} · To {{ msg.to }}</p>
        <p class="mt-5 whitespace-pre-wrap break-words leading-relaxed">{{ detail ? detail.body || "No text preview available." : "Loading message…" }}</p>
        <p v-if="detail?.truncated" class="mt-4 text-xs text-mc-ink-mute">Preview limited to the first 1 MB.</p>
      </div>
    </article>
    <button
      v-if="page?.before" type="button" :disabled="loading"
      class="m-4 min-h-11 rounded-lg border border-mc-hairline px-4 hover:bg-mc-canvas-soft"
      @click="load(page.before)"
    >Load older messages</button>
  </section>
</template>
