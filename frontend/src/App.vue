<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from "vue";
import { Loader2, X } from "lucide-vue-next";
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
import ServerLoginView from "@/components/ServerLoginView.vue";
import { MailRealtimeClient } from "@/client/realtime";
import { getPlatform, type DesktopMenuAction } from "@/platform";
import type { ComposePrefill } from "@/client/types";
import { registerDesktopAgentBridge } from "@/platform/agentBridge";
import { useMailStore } from "@/stores/mail";
import { registerWebMcpTools } from "@/webmcp/bridge";

const store = useMailStore();
const platform = getPlatform();
const realtime = new MailRealtimeClient(store);
const listRef = ref<InstanceType<typeof ConversationList> | null>(null);
const readerRef = ref<InstanceType<typeof ConversationReader> | null>(null);
const splitContainerRef = ref<HTMLElement | null>(null);
const isResizingSplit = ref<boolean>(false);
const pendingMailto = ref<ComposePrefill | null>(null);
let pendingGoChord = false;
let chordTimeout: ReturnType<typeof setTimeout> | null = null;
const cleanupPlatformListeners: (() => void)[] = [];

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

function handleDesktopMenuAction(action: DesktopMenuAction): void {
  if (!store.isAuthenticated && action !== "switch_server") return;
  if (action === "compose") {
    store.openNewComposer();
  } else if (action === "settings") {
    store.openSettings("general");
  } else if (action === "command_palette") {
    store.showCommandPalette = !store.showCommandPalette;
  } else if (action === "toggle_sidebar") {
    store.updateSettings({ sidebarCollapsed: !store.settings.sidebarCollapsed });
  } else if (action === "refresh") {
    void store.bootstrap();
  } else if (action === "go_inbox") {
    store.activeFolder = "inbox";
  } else if (action === "go_proposals") {
    store.activeFolder = "proposals";
  } else if (action === "go_todos") {
    store.activeFolder = "todos";
  } else if (action === "go_snoozed") {
    store.activeFolder = "snoozed";
  } else if (action === "go_archived") {
    store.activeFolder = "archived";
  } else if (action === "go_trashed") {
    store.activeFolder = "trashed";
  } else if (action === "switch_server") {
    store.switchServer();
  } else if (action === "logout") {
    void store.logout();
  }
}

function handleKeydown(event: KeyboardEvent): void {
  if (!store.isAuthenticated) return;

  if ((event.metaKey || event.ctrlKey) && event.key === ",") {
    event.preventDefault();
    store.showSettingsDialog = !store.showSettingsDialog;
    return;
  }

  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "n" && store.isDesktop) {
    event.preventDefault();
    store.openNewComposer();
    return;
  }

  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    store.showCommandPalette = !store.showCommandPalette;
    return;
  }

  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "b") {
    event.preventDefault();
    store.updateSettings({ sidebarCollapsed: !store.settings.sidebarCollapsed });
    return;
  }

  if (event.key === "Escape") {
    const hadOverlay =
      store.showCommandPalette ||
      store.showSettingsDialog ||
      store.showSnoozeDialog ||
      store.showLinkDialog ||
      store.showTodoDialog ||
      store.modalReaderOpen;
    store.showCommandPalette = false;
    store.showSettingsDialog = false;
    store.showSnoozeDialog = false;
    store.showLinkDialog = false;
    store.showTodoDialog = false;
    store.modalReaderOpen = false;
    if (!hadOverlay && store.selectedThreadIds.length > 0) {
      store.clearMultiSelection();
    } else if (!hadOverlay && store.toast) {
      store.dismissToast();
    }
    return;
  }

  if (isTypingTarget(event.target)) return;

  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "a") {
    event.preventDefault();
    store.selectAllVisible();
    return;
  }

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
  const hasTarget = Boolean(tid) || store.selectedThreadIds.length > 0;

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
  } else if (event.shiftKey && (event.key === "ArrowDown" || event.key === "J")) {
    event.preventDefault();
    store.extendSelectionBy(1);
  } else if (event.shiftKey && (event.key === "ArrowUp" || event.key === "K")) {
    event.preventDefault();
    store.extendSelectionBy(-1);
  } else if (event.key === "j" || event.key === "ArrowDown") {
    event.preventDefault();
    store.moveSelection(1);
  } else if (event.key === "k" || event.key === "ArrowUp") {
    event.preventDefault();
    store.moveSelection(-1);
  } else if (event.key === "x" && tid) {
    event.preventDefault();
    store.toggleThreadMultiSelect(tid);
  } else if (event.key === "/") {
    event.preventDefault();
    listRef.value?.focusSearch();
  } else if (event.key === "c") {
    event.preventDefault();
    void store.openReplyComposer();
  } else if (event.key === "r" && tid) {
    event.preventDefault();
    void store.openReplyComposer(tid);
  } else if (event.key === "e" && hasTarget) {
    event.preventDefault();
    void store.runBulkTriage("archive");
  } else if (event.key === "h" && !event.shiftKey && hasTarget) {
    event.preventDefault();
    store.snoozeMode = "snooze";
    store.showSnoozeDialog = true;
  } else if (event.key === "H" && event.shiftKey && hasTarget) {
    event.preventDefault();
    store.snoozeMode = "reply_reminder";
    store.showSnoozeDialog = true;
  } else if (event.key === "#" && hasTarget) {
    event.preventDefault();
    void store.runBulkTriage("trash");
  } else if (event.key === "u" && hasTarget) {
    event.preventDefault();
    void store.runBulkFlag("mark_unread");
  } else if (event.key === "s" && hasTarget) {
    event.preventDefault();
    const row = store.conversations.find((c) => c.thread_id === (store.selectedThreadIds[0] ?? tid));
    void store.runBulkFlag(row?.starred ? "unstar" : "star");
  } else if (event.key === "p" && hasTarget) {
    event.preventDefault();
    const row = store.conversations.find((c) => c.thread_id === (store.selectedThreadIds[0] ?? tid));
    void store.runBulkFlag(row?.pinned ? "unpin" : "pin");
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
  } else if (event.key === "y" && store.visibleProposals.length > 0 && store.visibleProposals[0]) {
    event.preventDefault();
    void store.decideProposal(store.visibleProposals[0].name, "accept");
  } else if (event.key === "n" && store.visibleProposals.length > 0 && store.visibleProposals[0]) {
    event.preventDefault();
    void store.decideProposal(store.visibleProposals[0].name, "reject");
  }
}

watch(
  () => store.activeFolder,
  (folder) => {
    store.clearMultiSelection();
    if (folder === "proposals" && store.visibleProposals[0]) {
      void store.selectThread(store.visibleProposals[0].thread_id, undefined, false);
    } else if (folder === "todos" && store.visibleTodos[0]?.thread_id) {
      void store.selectThread(store.visibleTodos[0].thread_id, undefined, false);
    } else if (store.visibleConversations[0]) {
      const currentVisible = store.visibleConversations.some(
        (c) => c.thread_id === store.selectedThreadId,
      );
      if (!currentVisible) {
        void store.selectThread(store.visibleConversations[0].thread_id, undefined, false);
      }
    }
  },
);

watch(
  () => store.isAuthenticated,
  (authed) => {
    if (authed && pendingMailto.value) {
      const next = pendingMailto.value;
      pendingMailto.value = null;
      store.openNewComposer(next);
    }
  },
);

watch(
  () => store.enabledAccounts,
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

watch(
  () => store.totalInboxUnread,
  (count) => {
    if (!store.isAuthenticated) return;
    void platform.setUnreadBadge(count);
  },
);

onMounted(() => {
  if (!store.isDesktop) {
    registerWebMcpTools(store);
  }
  realtime.connect();
  window.addEventListener("keydown", handleKeydown);
  cleanupPlatformListeners.push(
    registerDesktopAgentBridge(store),
    platform.onMenuAction(handleDesktopMenuAction),
    platform.onMailto((payload) => {
      if (store.isAuthenticated) {
        store.openNewComposer(payload);
      } else {
        pendingMailto.value = payload;
      }
    }),
    platform.onNotificationClick((threadId) => {
      if (store.isAuthenticated && threadId) {
        void store.openThread(threadId);
      }
    }),
    platform.onSyncStatus((evt) => {
      store.applySyncStatus(evt);
    }),
    platform.onMailboxUpdated(() => {
      if (store.isAuthenticated) {
        void store.reloadFromSqlite();
      }
    }),
    platform.onSessionExpired(() => {
      store.handleSessionExpired();
    }),
  );
  if (store.isDesktop) {
    void store.initializeDesktopSession();
  } else {
    void store.bootstrap();
  }
});

onUnmounted(() => {
  realtime.disconnect();
  window.removeEventListener("keydown", handleKeydown);
  for (const unlisten of cleanupPlatformListeners.splice(0, cleanupPlatformListeners.length)) {
    unlisten();
  }
  if (chordTimeout) clearTimeout(chordTimeout);
});
</script>

<template>
  <div
    v-if="store.isDesktop && store.authState === 'checking'"
    class="flex h-screen w-screen flex-col items-center justify-center bg-[#f6f6f3] text-[#5c5c57]"
    data-testid="desktop-auth-checking"
  >
    <div
      v-if="store.isNativeMac"
      class="fixed inset-x-0 top-0 h-[38px]"
      data-tauri-drag-region
    />
    <Loader2 class="h-5 w-5 animate-spin text-[#1d4ed8]" />
  </div>

  <ServerLoginView v-else-if="store.isDesktop && store.authState === 'login_required'" />

  <div
    v-else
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
      class="fixed bottom-4 left-1/2 z-50 flex -translate-x-1/2 items-center gap-2.5 rounded-md px-3.5 py-2 text-[12.5px] shadow-lg"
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
      @mouseenter="store.pauseToastTimer()"
      @mouseleave="store.resumeToastTimer()"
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
      <button
        type="button"
        class="ml-0.5 rounded p-0.5 text-white/70 hover:bg-white/15 hover:text-white"
        aria-label="Dismiss notification"
        data-testid="toast-close-button"
        @click="store.dismissToast()"
      >
        <X class="h-3.5 w-3.5" />
      </button>
    </div>
  </div>
</template>
