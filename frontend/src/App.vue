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
import { MailRealtimeClient } from "@/client/realtime";
import { useMailStore } from "@/stores/mail";
import { registerWebMcpTools } from "@/webmcp/bridge";

const store = useMailStore();
const realtime = new MailRealtimeClient(store);
const listRef = ref<InstanceType<typeof ConversationList> | null>(null);
const readerRef = ref<InstanceType<typeof ConversationReader> | null>(null);
let pendingGoChord = false;
let chordTimeout: ReturnType<typeof setTimeout> | null = null;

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
    store.showSnoozeDialog = false;
    store.showLinkDialog = false;
    store.showTodoDialog = false;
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

  if (event.key === "j") {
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
  <div class="flex h-screen w-screen overflow-hidden bg-white text-[#141413]">
    <NavRail />

    <ProposalLane v-if="store.activeFolder === 'proposals'" />
    <TodoWorkbench v-else-if="store.activeFolder === 'todos'" />
    <ConversationList v-else ref="listRef" />

    <ConversationReader ref="readerRef" />
    <ContextLensRail />

    <ComposerSheet />
    <CommandPalette />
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
