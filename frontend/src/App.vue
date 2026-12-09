<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from "vue";
import NavRail from "@/components/NavRail.vue";
import ConversationList from "@/components/ConversationList.vue";
import ProposalLane from "@/components/ProposalLane.vue";
import TodoWorkbench from "@/components/TodoWorkbench.vue";
import ConversationReader from "@/components/ConversationReader.vue";
import ContextLensRail from "@/components/ContextLensRail.vue";
import ComposerSheet from "@/components/ComposerSheet.vue";
import CommandPalette from "@/components/CommandPalette.vue";
import SnoozeDialog from "@/components/SnoozeDialog.vue";
import DocTypeLinkDialog from "@/components/DocTypeLinkDialog.vue";
import TodoAssignDialog from "@/components/TodoAssignDialog.vue";
import SettingsDialog from "@/components/SettingsDialog.vue";
import { MailRealtimeClient } from "@/client/realtime";
import { useMailStore } from "@/stores/mail";
import { registerWebMcpTools } from "@/webmcp/bridge";

const store = useMailStore();
const realtime = new MailRealtimeClient(store);
const listRef = ref<InstanceType<typeof ConversationList> | null>(null);
const readerRef = ref<InstanceType<typeof ConversationReader> | null>(null);
const splitContainerRef = ref<HTMLElement | null>(null);
const isResizingSplit = ref<boolean>(false);
let pendingGoChord = false;
let chordTimeout: ReturnType<typeof setTimeout> | null = null;

function handleSplitMove(moveEvent: MouseEvent): void {
  const container = splitContainerRef.value;
  if (!container) return;
  const rect = container.getBoundingClientRect();
  if (rect.height <= 0) return;
  const pct = ((moveEvent.clientY - rect.top) / rect.height) * 100;
  store.updateSettings({ splitListPercent: pct });
}

function startSplitResize(event: MouseEvent): void {
  event.preventDefault();
  isResizingSplit.value = true;
  const onUp = (): void => {
    isResizingSplit.value = false;
    window.removeEventListener("mousemove", handleSplitMove);
    window.removeEventListener("mouseup", onUp);
  };
  window.addEventListener("mousemove", handleSplitMove);
  window.addEventListener("mouseup", onUp);
}

function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName.toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select" || target.isContentEditable;
}

function handleKeydown(event: KeyboardEvent): void {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    store.showCommandPalette = !store.showCommandPalette;
    return;
  }

  if (event.key === "Escape") {
    store.showCommandPalette = false;
    store.showSettingsDialog = false;
    store.showSnoozeDialog = false;
    store.showLinkDialog = false;
    store.showTodoDialog = false;
    store.modalReaderOpen = false;
    return;
  }

  if (isTypingTarget(event.target)) return;

  if (pendingGoChord) {
    pendingGoChord = false;
    if (chordTimeout) clearTimeout(chordTimeout);
    const key = event.key.toLowerCase();
    if (key === "i") store.activeFolder = "inbox";
    else if (key === "p") store.activeFolder = "proposals";
    else if (key === "t") store.activeFolder = "todos";
    else if (key === "z") store.activeFolder = "snoozed";
    else if (key === "a") {
      store.selectedAccount = null;
      store.activeFolder = "inbox";
    }
    return;
  }

  if (event.key === "g") {
    pendingGoChord = true;
    chordTimeout = setTimeout(() => {
      pendingGoChord = false;
    }, 800);
    return;
  }

  const tid = store.selectedThreadId;

  if (event.key === ",") {
    event.preventDefault();
    store.showSettingsDialog = !store.showSettingsDialog;
  } else if (event.key === "v") {
    event.preventDefault();
    const order = ["bottom", "modal", "right"] as const;
    const nextIdx = (order.indexOf(store.settings.readerLayout) + 1) % order.length;
    const nextMode = order[nextIdx] ?? "bottom";
    store.updateSettings({ readerLayout: nextMode });
    store.showToast({ message: `Reading pane layout: ${nextMode}`, tone: "neutral" });
  } else if ((event.key === "Enter" || event.key === "o") && tid && store.settings.readerLayout === "modal") {
    event.preventDefault();
    store.modalReaderOpen = true;
  } else if (event.key === "j") {
    event.preventDefault();
    store.moveSelection(1);
  } else if (event.key === "k") {
    event.preventDefault();
    store.moveSelection(-1);
  } else if (event.key === "/") {
    event.preventDefault();
    listRef.value?.focusSearch();
  } else if (event.key === "c") {
    event.preventDefault();
    void store.openReplyComposer();
  } else if (event.key === "r" && tid) {
    event.preventDefault();
    void store.openReplyComposer(tid);
  } else if (event.key === "e" && tid) {
    event.preventDefault();
    void store.runTriage(tid, "archive");
  } else if (event.key === "h" && !event.shiftKey && tid) {
    event.preventDefault();
    store.snoozeMode = "snooze";
    store.showSnoozeDialog = true;
  } else if (event.key === "H" && event.shiftKey && tid) {
    event.preventDefault();
    store.snoozeMode = "reply_reminder";
    store.showSnoozeDialog = true;
  } else if (event.key === "#" && tid) {
    event.preventDefault();
    void store.runTriage(tid, "trash");
  } else if (event.key === "s" && tid) {
    event.preventDefault();
    const row = store.conversations.find((c) => c.thread_id === tid);
    if (row) void store.toggleFlag(tid, row.starred ? "unstar" : "star");
  } else if (event.key === "p" && tid) {
    event.preventDefault();
    const row = store.conversations.find((c) => c.thread_id === tid);
    if (row) void store.toggleFlag(tid, row.pinned ? "unpin" : "pin");
  } else if (event.key === "l" && tid) {
    event.preventDefault();
    store.showLinkDialog = true;
  } else if (event.key === "t" && tid) {
    event.preventDefault();
    store.showTodoDialog = true;
  } else if (event.key === "m" && tid) {
    event.preventDefault();
    readerRef.value?.focusComment();
  } else if (event.key === "z") {
    event.preventDefault();
    void store.undoLastTriage();
  } else if (event.key === "y" && store.proposals.length > 0 && store.proposals[0]) {
    event.preventDefault();
    void store.decideProposal(store.proposals[0].name, "accept");
  } else if (event.key === "n" && store.proposals.length > 0 && store.proposals[0]) {
    event.preventDefault();
    void store.decideProposal(store.proposals[0].name, "reject");
  }
}

watch(
  () => store.activeFolder,
  (folder) => {
    if (folder === "proposals" && store.proposals[0]) {
      void store.selectThread(store.proposals[0].thread_id);
    } else if (folder === "todos" && store.todos[0]?.thread_id) {
      void store.selectThread(store.todos[0].thread_id);
    } else if (store.visibleConversations[0]) {
      const currentVisible = store.visibleConversations.some(
        (c) => c.thread_id === store.selectedThreadId,
      );
      if (!currentVisible) {
        void store.selectThread(store.visibleConversations[0].thread_id);
      }
    }
  },
);

watch(
  () => store.accounts,
  (list) => {
    for (const acct of list) {
      realtime.joinAccount(acct.name);
    }
  },
);

watch(
  () => store.selectedThreadId,
  (tid) => {
    if (tid) {
      realtime.joinThread(tid);
    }
  },
);

onMounted(() => {
  registerWebMcpTools(store);
  realtime.connect();
  window.addEventListener("keydown", handleKeydown);
  void store.bootstrap();
});

onUnmounted(() => {
  realtime.disconnect();
  window.removeEventListener("keydown", handleKeydown);
  if (chordTimeout) clearTimeout(chordTimeout);
});
</script>

<template>
  <div
    class="flex h-screen w-screen overflow-hidden bg-white text-[#141413]"
    :class="isResizingSplit ? 'select-none cursor-row-resize' : ''"
  >
    <NavRail />

    <div
      v-if="store.settings.readerLayout === 'bottom'"
      ref="splitContainerRef"
      class="flex min-w-0 flex-1 flex-col overflow-hidden"
      data-testid="layout-bottom"
    >
      <div
        class="flex min-h-[160px] shrink-0 flex-col overflow-hidden"
        :style="{ height: `${store.settings.splitListPercent}%` }"
      >
        <ProposalLane v-if="store.activeFolder === 'proposals'" />
        <TodoWorkbench v-else-if="store.activeFolder === 'todos'" />
        <ConversationList v-else ref="listRef" />
      </div>

      <div
        role="separator"
        aria-orientation="horizontal"
        aria-label="Resize reading pane"
        class="group relative flex h-1.5 shrink-0 cursor-row-resize items-center justify-center bg-[#efefea] hover:bg-[#dbeafe] transition-colors"
        data-testid="split-resizer"
        @mousedown="startSplitResize"
      >
        <span class="h-0.5 w-10 rounded-full bg-[#cfcfc8] group-hover:bg-[#1d4ed8]" />
      </div>

      <div class="flex min-h-0 flex-1 overflow-hidden" data-testid="bottom-reader-pane">
        <ConversationReader ref="readerRef" />
        <ContextLensRail v-if="store.settings.showContextLens" />
      </div>
    </div>

    <div
      v-else-if="store.settings.readerLayout === 'modal'"
      class="flex min-w-0 flex-1 flex-col overflow-hidden"
      data-testid="layout-modal"
    >
      <ProposalLane v-if="store.activeFolder === 'proposals'" />
      <TodoWorkbench v-else-if="store.activeFolder === 'todos'" />
      <ConversationList v-else ref="listRef" />

      <div
        v-if="store.modalReaderOpen && store.activeConversation"
        class="fixed inset-0 z-40 flex items-center justify-center bg-black/35 p-5"
        data-testid="reader-modal"
        @click.self="store.modalReaderOpen = false"
      >
        <div
          class="flex h-[88vh] w-full max-w-[1240px] overflow-hidden rounded-xl border border-[#e5e5e0] bg-white shadow-2xl"
        >
          <ConversationReader ref="readerRef" />
          <ContextLensRail v-if="store.settings.showContextLens" />
        </div>
      </div>
    </div>

    <template v-else>
      <ProposalLane v-if="store.activeFolder === 'proposals'" />
      <TodoWorkbench v-else-if="store.activeFolder === 'todos'" />
      <ConversationList v-else ref="listRef" />

      <ConversationReader ref="readerRef" />
      <ContextLensRail v-if="store.settings.showContextLens" />
    </template>

    <ComposerSheet />
    <CommandPalette />
    <SettingsDialog />
    <SnoozeDialog />
    <DocTypeLinkDialog />
    <TodoAssignDialog />

    <div
      v-if="store.toast"
      class="fixed bottom-4 left-1/2 z-50 flex -translate-x-1/2 items-center gap-3 rounded-md px-4 py-2 text-[12.5px] shadow-lg"
      :class="
        store.toast.tone === 'error'
          ? 'bg-[#991b1b] text-white'
          : store.toast.tone === 'amber'
            ? 'bg-[#92400e] text-white'
            : store.toast.tone === 'success'
              ? 'bg-[#14532d] text-white'
              : 'bg-[#141413] text-white'
      "
      role="status"
      data-testid="toast-notice"
    >
      <span>{{ store.toast.message }}</span>
      <button
        v-if="store.toast.undoable"
        type="button"
        class="rounded bg-white/15 px-2 py-0.5 text-[11.5px] font-medium hover:bg-white/25"
        data-testid="toast-undo-button"
        @click="store.undoLastTriage()"
      >
        Undo (z)
      </button>
    </div>
  </div>
</template>
