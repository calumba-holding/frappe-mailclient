<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from "vue";
import { Lock, Maximize2, Minimize2, Paperclip, Send, Undo2, X } from "lucide-vue-next";
import { buildReplyBody, composerTitle, htmlToText, replyTarget, splitRecipients, textToHtml } from "@/client/compose";
import type { AttachmentRef } from "@/client/types";
import { useTyping } from "@/client/typing";
import ThreadActivity from "@/components/ThreadActivity.vue";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();
const typing = useTyping();

const account = ref<string>("");
const toField = ref<string>("");
const subjectField = ref<string>("");
const bodyField = ref<string>("");
const attachments = ref<AttachmentRef[]>([]);
// Thread-listed drafts omit attachments; only send the list when we actually loaded it.
const attachmentsKnown = ref<boolean>(false);
const bodyRef = ref<HTMLTextAreaElement | null>(null);
const docked = computed(() => !store.isMobileViewport && store.composerMinimized);
// Display-only clock for the countdown; the store owns the release timer.
const now = ref<number>(Date.now());
let clockHandle: ReturnType<typeof setInterval> | null = null;

function stopClock(): void {
  if (clockHandle !== null) clearInterval(clockHandle);
  clockHandle = null;
}

watch(
  () => store.composerSend.phase === "queued",
  (queued) => {
    stopClock();
    now.value = Date.now();
    if (queued) clockHandle = setInterval(() => (now.value = Date.now()), 250);
  },
  { immediate: true },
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
      const { to, quoted } = replyTarget(conv.messages);
      toField.value = to;
      subjectField.value = conv.thread.subject.startsWith("Re:")
        ? conv.thread.subject
        : `Re: ${conv.thread.subject}`;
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

const send = computed(() => store.composerSend);
// The form is the payload the user seals, so it stays frozen from Seal until the send ends.
const locked = computed(() => send.value.phase !== "editing");
const editable = computed(() => !locked.value && !store.composerSaving);
const replyThread = computed(() => store.showComposer && !locked.value ? store.composeSession?.threadId : null);
watch(replyThread, (_, previous) => {
  if (previous) typing(previous, false);
});

const sendStatus = computed(() => {
  const state = send.value;
  switch (state.phase) {
    case "queued":
      return `Sending in ${Math.max(0, Math.ceil((state.deadline - now.value) / 1000))}s`;
    case "releasing":
      return "Sending…";
    case "canceling":
      return "Undoing…";
    case "failed":
    case "stopped":
      return state.message;
    case "unconfirmed":
      return state.save.threadId
        ? "Couldn't confirm the seal. Check its status before sending again."
        : "Couldn't confirm the seal. If it went through, it sends in a few seconds. Check Sent before sending again.";
    case "checking":
      return "Checking the seal…";
    default:
      return "";
  }
});

const sendProblem = computed(() => ["failed", "unconfirmed", "stopped"].includes(send.value.phase));
const sealControls = computed(() => ["queued", "releasing", "canceling", "failed"].includes(send.value.phase));
const sealActionable = computed(() => send.value.phase === "queued" || send.value.phase === "failed");
const canCheckSeal = computed(() => {
  const state = send.value;
  return (state.phase === "unconfirmed" || state.phase === "checking") && state.save.threadId !== null;
});

function draftPayload() {
  return {
    email_account: account.value,
    thread_id: store.composeSession?.threadId ?? null,
    draft_id: store.activeDraft?.name ?? null,
    recipients: splitRecipients(toField.value),
    subject: subjectField.value,
    body_html: textToHtml(bodyField.value) || "<p></p>",
    attachment_files: attachmentsKnown.value ? attachments.value.map((a) => a.name) : undefined,
  };
}

function handleSaveDraft(): void {
  if (store.composeSession && editable.value) void store.saveDraft(draftPayload());
}

function handleSealAndSend(): void {
  if (store.composeSession && editable.value) void store.sealAndSend(draftPayload());
}

onUnmounted(stopClock);
</script>

<template>
  <div
    v-if="store.showComposer && !store.isMobileViewport && !store.composerMinimized"
    class="fixed inset-0 z-40 bg-mc-primary-deep/40"
    data-testid="composer-backdrop"
  />
  <div
    v-if="store.showComposer"
    class="fixed flex flex-col overflow-hidden bg-mc-canvas text-mc-ink"
    :class="
      store.isMobileViewport
        ? 'inset-0 z-50 h-dvh w-full rounded-none'
        : store.composerMinimized
          ? 'bottom-4 right-4 z-40 w-[560px] rounded-[12px] border border-mc-hairline shadow-mc-2'
          : 'left-1/2 top-1/2 z-50 h-[88vh] w-[68vw] min-w-[640px] max-w-[1200px] -translate-x-1/2 -translate-y-1/2 rounded-[16px] border border-mc-hairline shadow-mc-2'
    "
    role="dialog"
    :aria-label="title"
    data-testid="composer-sheet"
  >
    <div class="flex items-center justify-between border-b border-mc-hairline-dark bg-mc-primary px-5 py-3 text-white">
      <div class="flex min-w-0 items-center gap-2.5">
        <span class="text-[14px] mc-w-display tracking-[-0.015em] text-white" data-testid="composer-title">
          {{ title }}
        </span>
        <span
          v-if="store.activeDraft?.payload_sha256"
          class="font-mono text-[11px] text-mc-violet-soft/85"
          data-testid="draft-sha"
        >
          {{ store.activeDraft.payload_sha256.slice(0, 12) }}
        </span>
        <ThreadActivity
          v-if="store.composeSession?.threadId"
          :thread-id="store.composeSession.threadId"
          class="text-mc-violet-soft"
        />
      </div>
      <div class="flex items-center gap-1">
        <button
          v-if="!store.isMobileViewport"
          type="button"
          class="rounded-[8px] p-1.5 text-white/75 transition-colors hover:bg-white/15 hover:text-white"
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
          class="rounded-[8px] p-1.5 text-white/75 transition-colors hover:bg-white/15 hover:text-white disabled:opacity-40"
          aria-label="Close composer"
          :disabled="!store.composerCanClose"
          @click="store.closeComposer()"
        >
          <X class="h-4 w-4" />
        </button>
      </div>
    </div>

    <div class="space-y-2.5 border-b border-mc-hairline-subtle px-5 py-3 text-[13px]">
      <div class="flex items-center gap-2.5">
        <label class="w-16 shrink-0 text-mc-ink-mute" for="mc-from">From</label>
        <select
          id="mc-from"
          v-model="account"
          :disabled="store.enabledAccounts.length === 0 || locked"
          class="min-w-0 flex-1 rounded-[6px] border border-mc-hairline bg-mc-canvas px-2.5 py-1.5 text-mc-ink focus:border-mc-primary focus:outline-none disabled:bg-mc-canvas-soft disabled:text-mc-ink-faint"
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
      <div class="flex items-center gap-2.5">
        <label class="w-16 shrink-0 text-mc-ink-mute" for="mc-to">To</label>
        <input
          id="mc-to"
          v-model="toField"
          type="text"
          :readonly="locked"
          placeholder="recipient@company.com"
          class="min-w-0 flex-1 rounded-[6px] border border-mc-hairline bg-mc-canvas px-2.5 py-1.5 text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none read-only:bg-mc-canvas-soft"
          data-testid="composer-to"
        />
      </div>
      <div class="flex items-center gap-2.5">
        <label class="w-16 shrink-0 text-mc-ink-mute" for="mc-subject">Subject</label>
        <input
          id="mc-subject"
          v-model="subjectField"
          type="text"
          :readonly="locked"
          class="min-w-0 flex-1 rounded-[6px] border border-mc-hairline bg-mc-canvas px-2.5 py-1.5 text-mc-ink focus:border-mc-primary focus:outline-none read-only:bg-mc-canvas-soft"
          data-testid="composer-subject"
          @input="replyThread && typing(replyThread, true)"
          @blur="replyThread && typing(replyThread, false)"
        />
      </div>
    </div>

    <textarea
      ref="bodyRef"
      v-model="bodyField"
      rows="7"
      :readonly="locked"
      :placeholder="
        store.isMobileViewport
          ? 'Write your message...'
          : 'Write your message. Press ⌘Enter to create a human Send Seal...'
      "
      class="w-full resize-none bg-mc-canvas px-5 py-4 text-[14px] leading-relaxed text-mc-ink placeholder:text-mc-ink-faint focus:outline-none read-only:bg-mc-canvas-soft"
      :class="docked ? '' : 'min-h-0 flex-1'"
      data-testid="composer-body"
      @input="replyThread && typing(replyThread, true)"
      @blur="replyThread && typing(replyThread, false)"
      @keydown.meta.enter.prevent="handleSealAndSend"
      @keydown.ctrl.enter.prevent="handleSealAndSend"
    />

    <ul
      v-if="attachments.length > 0"
      class="flex flex-wrap gap-1.5 border-t border-mc-hairline-subtle px-5 py-2.5"
      data-testid="composer-attachments"
    >
      <li
        v-for="att in attachments"
        :key="att.name"
        class="inline-flex max-w-full items-center gap-1.5 rounded-[4px] border border-mc-hairline bg-mc-canvas-soft py-0.5 pl-2.5 pr-1 text-[12px] text-mc-ink"
        data-testid="composer-attachment"
      >
        <Paperclip class="h-3 w-3 shrink-0 text-mc-ink-faint" />
        <span class="truncate">{{ att.file_name }}</span>
        <button
          type="button"
          class="rounded-[4px] p-0.5 text-mc-ink-mute hover:bg-mc-hairline/70 hover:text-mc-ink"
          :aria-label="`Remove attachment ${att.file_name}`"
          :disabled="locked"
          data-testid="composer-attachment-remove"
          @click="attachments = attachments.filter((a) => a.name !== att.name)"
        >
          <X class="h-3 w-3" />
        </button>
      </li>
    </ul>

    <div
      class="flex flex-wrap items-center gap-2.5 border-t px-5 py-3"
      :class="[
        sendStatus || !store.isMobileViewport ? 'justify-between' : 'justify-end',
        store.isMobileViewport ? 'pb-[max(0.75rem,env(safe-area-inset-bottom))]' : '',
        sealControls && !sendProblem
          ? 'border-mc-teal-mid bg-mc-teal-deep text-white'
          : sendProblem
            ? 'border-mc-danger-border bg-mc-danger-soft text-mc-danger'
            : 'border-mc-hairline bg-mc-canvas-soft text-mc-ink-mute',
      ]"
    >
      <div
        v-if="sendStatus"
        class="flex min-w-0 items-center gap-2 text-[12.5px] mc-w-display"
        :class="
          sendProblem
            ? 'text-mc-danger'
            : sealControls
              ? 'text-white'
              : 'text-mc-teal-deep'
        "
        :role="sendProblem ? 'alert' : 'status'"
        data-testid="undo-send-bar"
      >
        <Lock class="h-3.5 w-3.5 shrink-0" />
        <span>
          <template v-if="store.activeDraft?.sealed_by">Sealed by {{ store.activeDraft.sealed_by }} · </template>{{
            sendStatus
          }}
        </span>
      </div>
      <div v-else-if="!store.isMobileViewport" class="text-[12px] text-mc-ink-mute">
        Human Send Seal required before outbound delivery
      </div>

      <div class="flex items-center gap-2">
        <button
          v-if="canCheckSeal"
          type="button"
          class="rounded-[8px] border border-mc-hairline-dark bg-mc-canvas px-3 py-2 text-[12.5px] mc-w-cap leading-none text-mc-ink hover:bg-mc-canvas-soft disabled:opacity-50"
          :disabled="send.phase !== 'unconfirmed'"
          data-testid="check-seal-button"
          @click="store.checkSeal()"
        >
          Check status
        </button>
        <template v-if="sealControls">
          <button
            type="button"
            class="inline-flex items-center gap-1.5 rounded-[8px] border px-3 py-2 text-[12.5px] mc-w-cap leading-none transition-colors disabled:opacity-50"
            :class="
              sendProblem
                ? 'border-mc-hairline-dark bg-mc-canvas text-mc-ink hover:bg-mc-canvas-soft'
                : 'border-white/30 bg-white/10 text-white hover:bg-white/20'
            "
            :disabled="!sealActionable"
            data-testid="undo-send-button"
            @click="store.undoSend()"
          >
            <Undo2 class="h-3.5 w-3.5" /> Undo send
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-1.5 rounded-[8px] px-4 py-2 text-[12.5px] mc-w-strong leading-none transition-colors disabled:opacity-50"
            :class="
              sendProblem
                ? 'bg-mc-teal-deep text-white hover:bg-mc-teal-mid'
                : 'bg-mc-canvas text-mc-teal-deep hover:bg-mc-canvas-soft'
            "
            :disabled="!sealActionable"
            data-testid="send-now-button"
            @click="store.sendNow()"
          >
            Send now
          </button>
        </template>
        <template v-else-if="!sendStatus">
          <button
            type="button"
            class="rounded-[8px] border border-mc-hairline-dark bg-mc-canvas px-3.5 py-2 text-[12.5px] mc-w-cap leading-none text-mc-ink transition-colors hover:bg-mc-canvas-soft disabled:opacity-50"
            data-testid="save-draft-button"
            :disabled="!editable"
            @click="handleSaveDraft"
          >
            Save draft
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-1.5 rounded-[8px] bg-mc-primary px-4 py-2 text-[12.5px] mc-w-strong leading-none text-white transition-colors hover:bg-mc-primary-deep disabled:opacity-50"
            data-testid="seal-send-button"
            :disabled="!editable"
            @click="handleSealAndSend"
          >
            <Send class="h-3.5 w-3.5" /> Seal &amp; Send
          </button>
        </template>
      </div>
    </div>
  </div>
</template>
