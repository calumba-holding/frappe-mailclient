<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from "vue";
import { Lock, Maximize2, Minimize2, Paperclip, Send, Undo2, X } from "lucide-vue-next";
import { buildReplyBody, composerTitle, htmlToText, splitRecipients, textToHtml } from "@/client/compose";
import type { AttachmentRef } from "@/client/types";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();

const account = ref<string>("");
const toField = ref<string>("");
const subjectField = ref<string>("");
const bodyField = ref<string>("");
const attachments = ref<AttachmentRef[]>([]);
// Thread-listed drafts omit attachments; only send the list when we actually loaded it.
const attachmentsKnown = ref<boolean>(false);
const countdown = ref<number>(0);
const bodyRef = ref<HTMLTextAreaElement | null>(null);
const docked = computed(() => !store.isMobileViewport && store.composerMinimized);
let timerHandle: ReturnType<typeof setInterval> | null = null;

function clearTimer(): void {
  if (timerHandle !== null) {
    clearInterval(timerHandle);
    timerHandle = null;
  }
}

watch(
  () => store.showComposer,
  (open) => {
    if (!open) clearTimer();
  },
);

watch(
  () => store.composeSession,
  (session) => {
    if (!session) return;
    const draft = store.activeDraft;
    const prefill = session.prefill;
    const conv = session.threadId ? store.detailCache[session.threadId] : undefined;
    attachments.value = [...(draft?.attachments ?? prefill?.attachments ?? [])];
    attachmentsKnown.value = Boolean(prefill) || draft?.attachments !== undefined;
    if (prefill) {
      account.value =
        prefill.account || store.selectedAccount || store.enabledAccounts[0]?.name || "";
      toField.value = prefill.to;
      subjectField.value = prefill.subject;
      bodyField.value = prefill.body;
    } else if (draft && draft.draft_state !== "sent" && draft.draft_state !== "discarded") {
      account.value =
        draft.email_account ||
        conv?.thread.email_account ||
        store.enabledAccounts[0]?.name ||
        "";
      toField.value = draft.recipients.join(", ");
      subjectField.value = draft.subject;
      bodyField.value = htmlToText(draft.body_html);
    } else if (conv) {
      account.value = conv.thread.email_account;
      const lastInbound = conv.messages
        .toReversed()
        .find((m) => m.sent_or_received === "Received");
      const fallbackSender = conv.messages[0]?.sender || "";
      toField.value = lastInbound?.sender || fallbackSender;
      subjectField.value = conv.thread.subject.startsWith("Re:")
        ? conv.thread.subject
        : `Re: ${conv.thread.subject}`;
      const quoted = lastInbound ?? conv.messages.at(-1);
      bodyField.value = quoted ? buildReplyBody(quoted) : "";
      // New text goes above the quote.
      void nextTick(() => {
        bodyRef.value?.focus();
        bodyRef.value?.setSelectionRange(0, 0);
        if (bodyRef.value) bodyRef.value.scrollTop = 0;
      });
    } else {
      account.value = store.selectedAccount || store.enabledAccounts[0]?.name || "";
      toField.value = "";
      subjectField.value = "";
      bodyField.value = "";
    }
  },
  { immediate: true },
);

const title = computed(() =>
  composerTitle(store.composeSession?.prefill ?? null, store.activeDraft?.actor_kind === "mcp_agent"),
);

const isQueued = computed(() => store.activeDraft?.draft_state === "queued_undo");

async function handleSaveDraft(): Promise<{ name: string; payload_sha256: string } | null> {
  const session = store.composeSession;
  if (!session) return null;
  const recipients = splitRecipients(toField.value);
  const paragraphs = textToHtml(bodyField.value);
  const saved = await store.saveDraft({
    email_account: account.value,
    thread_id: session.threadId,
    draft_id: store.activeDraft?.name ?? null,
    recipients,
    subject: subjectField.value,
    body_html: paragraphs || "<p></p>",
    attachment_files: attachmentsKnown.value ? attachments.value.map((a) => a.name) : undefined,
  });
  return saved ? { name: saved.name, payload_sha256: saved.payload_sha256 } : null;
}

async function handleSealAndSend(): Promise<void> {
  const session = store.composeSession;
  const saved = await handleSaveDraft();
  if (!saved || store.composeSession !== session) return;
  const sealed = await store.sealAndQueueDraft(saved.name, 5, saved.payload_sha256);
  if (!sealed || store.composeSession !== session) return;
  countdown.value = 5;
  clearTimer();
  timerHandle = setInterval(() => {
    countdown.value -= 1;
    if (countdown.value <= 0) {
      clearTimer();
      void store.releaseSealedDraftNow(saved.name);
    }
  }, 1000);
}

async function handleUndoSend(): Promise<void> {
  clearTimer();
  countdown.value = 0;
  if (store.activeDraft) {
    await store.cancelSealedSend(store.activeDraft.name);
  }
}

async function handleSendNow(): Promise<void> {
  clearTimer();
  countdown.value = 0;
  if (store.activeDraft) {
    await store.releaseSealedDraftNow(store.activeDraft.name);
  }
}

onUnmounted(clearTimer);
</script>

<template>
  <div
    v-if="store.showComposer && !store.isMobileViewport && !store.composerMinimized"
    class="fixed inset-0 z-40 bg-black/25"
    data-testid="composer-backdrop"
  />
  <div
    v-if="store.showComposer"
    class="fixed flex flex-col bg-white"
    :class="
      store.isMobileViewport
        ? 'inset-0 z-50 h-dvh w-full rounded-none'
        : store.composerMinimized
          ? 'bottom-4 right-4 z-40 w-[560px] rounded-lg border border-[#d6d6d0] shadow-xl'
          : 'left-1/2 top-1/2 z-50 h-[88vh] w-[68vw] min-w-[640px] max-w-[1200px] -translate-x-1/2 -translate-y-1/2 rounded-lg border border-[#d6d6d0] shadow-2xl'
    "
    role="dialog"
    :aria-label="title"
    data-testid="composer-sheet"
  >
    <div class="flex items-center justify-between border-b border-[#e5e5e0] bg-[#f6f6f3] px-4 py-2.5">
      <div class="flex items-center gap-2">
        <span class="text-[13px] font-semibold text-[#141413]" data-testid="composer-title">
          {{ title }}
        </span>
        <span
          v-if="store.activeDraft?.payload_sha256"
          class="font-mono text-[10.5px] text-[#5c5c57]"
          data-testid="draft-sha"
        >
          {{ store.activeDraft.payload_sha256.slice(0, 12) }}
        </span>
      </div>
      <div class="flex items-center gap-1">
        <button
          v-if="!store.isMobileViewport"
          type="button"
          class="rounded p-1 text-[#5c5c57] hover:bg-[#e5e5e0]"
          :aria-label="store.composerMinimized ? 'Expand composer' : 'Minimize composer'"
          :title="store.composerMinimized ? 'Expand' : 'Minimize'"
          data-testid="composer-size-toggle"
          @click="store.composerMinimized = !store.composerMinimized"
        >
          <Maximize2 v-if="store.composerMinimized" class="h-4 w-4" />
          <Minimize2 v-else class="h-4 w-4" />
        </button>
        <button
          type="button"
          class="rounded p-1 text-[#5c5c57] hover:bg-[#e5e5e0] disabled:opacity-40"
          aria-label="Close composer"
          :disabled="store.composerSaving"
          @click="store.closeComposer()"
        >
          <X class="h-4 w-4" />
        </button>
      </div>
    </div>

    <div class="space-y-2 border-b border-[#efefe9] px-4 py-2.5 text-[12.5px]">
      <div class="flex items-center gap-2">
        <label class="w-14 shrink-0 text-[#7a7a74]" for="mc-from">From</label>
        <select
          id="mc-from"
          v-model="account"
          :disabled="store.enabledAccounts.length === 0"
          class="min-w-0 flex-1 rounded border border-[#e5e5e0] bg-white px-2 py-1 text-[#141413] disabled:bg-[#f6f6f3] disabled:text-[#7a7a74]"
          data-testid="composer-account"
        >
          <option v-if="store.enabledAccounts.length === 0" value="">
            No active accounts (enable one in Settings)
          </option>
          <option v-for="acct in store.enabledAccounts" :key="acct.name" :value="acct.name">
            {{ acct.label }} ({{ acct.email_id }})
          </option>
        </select>
      </div>
      <div class="flex items-center gap-2">
        <label class="w-14 shrink-0 text-[#7a7a74]" for="mc-to">To</label>
        <input
          id="mc-to"
          v-model="toField"
          type="text"
          placeholder="recipient@company.com"
          class="min-w-0 flex-1 rounded border border-[#e5e5e0] px-2 py-1 text-[#141413] focus:border-[#1d4ed8] focus:outline-none"
          data-testid="composer-to"
        />
      </div>
      <div class="flex items-center gap-2">
        <label class="w-14 shrink-0 text-[#7a7a74]" for="mc-subject">Subject</label>
        <input
          id="mc-subject"
          v-model="subjectField"
          type="text"
          class="min-w-0 flex-1 rounded border border-[#e5e5e0] px-2 py-1 text-[#141413] focus:border-[#1d4ed8] focus:outline-none"
          data-testid="composer-subject"
        />
      </div>
    </div>

    <textarea
      ref="bodyRef"
      v-model="bodyField"
      rows="7"
      :placeholder="
        store.isMobileViewport
          ? 'Write your message...'
          : 'Write your message. Press ⌘Enter to create a human Send Seal...'
      "
      class="w-full resize-none px-4 py-3 text-[13.5px] leading-relaxed text-[#141413] focus:outline-none"
      :class="docked ? '' : 'min-h-0 flex-1'"
      data-testid="composer-body"
      @keydown.meta.enter.prevent="handleSealAndSend"
      @keydown.ctrl.enter.prevent="handleSealAndSend"
    />

    <ul
      v-if="attachments.length > 0"
      class="flex flex-wrap gap-1.5 border-t border-[#efefe9] px-4 py-2"
      data-testid="composer-attachments"
    >
      <li
        v-for="att in attachments"
        :key="att.name"
        class="inline-flex max-w-full items-center gap-1 rounded border border-[#e5e5e0] bg-[#fafaf8] py-0.5 pl-2 pr-0.5 text-[12px] text-[#141413]"
        data-testid="composer-attachment"
      >
        <Paperclip class="h-3 w-3 shrink-0 text-[#7a7a74]" />
        <span class="truncate">{{ att.file_name }}</span>
        <button
          type="button"
          class="rounded p-0.5 text-[#5c5c57] hover:bg-[#e5e5e0]"
          :aria-label="`Remove attachment ${att.file_name}`"
          :disabled="isQueued"
          data-testid="composer-attachment-remove"
          @click="attachments = attachments.filter((a) => a.name !== att.name)"
        >
          <X class="h-3 w-3" />
        </button>
      </li>
    </ul>

    <div
      class="flex flex-wrap items-center gap-2 border-t border-[#e5e5e0] bg-[#fafaf8] px-4 py-2.5"
      :class="[
        isQueued || !store.isMobileViewport ? 'justify-between' : 'justify-end',
        store.isMobileViewport ? 'pb-[max(0.75rem,env(safe-area-inset-bottom))]' : '',
      ]"
    >
      <div v-if="isQueued" class="flex items-center gap-2 text-[12px] text-[#15803d]" data-testid="undo-send-bar">
        <Lock class="h-3.5 w-3.5 shrink-0" />
        <span>Sealed by {{ store.activeDraft?.sealed_by }} · Sending in {{ countdown }}s</span>
      </div>
      <div v-else-if="!store.isMobileViewport" class="text-[11.5px] text-[#7a7a74]">
        Human Send Seal required before outbound delivery
      </div>

      <div class="flex items-center gap-2">
        <template v-if="isQueued">
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded border border-[#d6d6d0] bg-white px-2.5 py-1.5 text-[12px] font-medium text-[#141413]"
            data-testid="undo-send-button"
            @click="handleUndoSend"
          >
            <Undo2 class="h-3.5 w-3.5" /> Undo send
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded bg-[#15803d] px-3 py-1.5 text-[12px] font-medium text-white"
            data-testid="send-now-button"
            @click="handleSendNow"
          >
            Send now
          </button>
        </template>
        <template v-else>
          <button
            type="button"
            class="rounded border border-[#d6d6d0] bg-white px-2.5 py-1.5 text-[12px] text-[#444440] disabled:opacity-50"
            data-testid="save-draft-button"
            :disabled="store.composerSaving"
            @click="handleSaveDraft"
          >
            Save draft
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-1.5 rounded bg-[#1d4ed8] px-3 py-1.5 text-[12px] font-medium text-white hover:bg-[#1e40af] disabled:opacity-50"
            data-testid="seal-send-button"
            :disabled="store.composerSaving"
            @click="handleSealAndSend"
          >
            <Send class="h-3.5 w-3.5" /> Seal &amp; Send
          </button>
        </template>
      </div>
    </div>
  </div>
</template>
