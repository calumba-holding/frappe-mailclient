<script setup lang="ts">
import {
  Archive,
  CheckSquare,
  Clock,
  Inbox,
  Mail,
  PenSquare,
  Pin,
  Settings,
  Sparkles,
  Star,
  Trash2,
} from "lucide-vue-next";
import { useMailStore } from "@/stores/mail";
import type { ViewFolder } from "@/client/types";

const store = useMailStore();

interface NavEntry {
  readonly id: ViewFolder;
  readonly label: string;
  readonly shortcut: string;
}

const navItems: readonly NavEntry[] = [
  { id: "inbox", label: "Inbox", shortcut: "g i" },
  { id: "proposals", label: "Proposals", shortcut: "g p" },
  { id: "todos", label: "Assigned ToDos", shortcut: "g t" },
  { id: "snoozed", label: "Snoozed", shortcut: "g z" },
  { id: "pinned", label: "Pinned", shortcut: "p" },
  { id: "starred", label: "Starred", shortcut: "s" },
  { id: "archived", label: "Archive", shortcut: "e" },
  { id: "trashed", label: "Trash", shortcut: "#" },
];

function selectFolder(folder: ViewFolder): void {
  store.activeFolder = folder;
}

function unreadCountForAccount(accountName: string | null): number {
  return store.conversations.filter(
    (c) =>
      c.folder_state === "inbox" &&
      !c.seen &&
      store.isAccountEnabled(c.email_account) &&
      (accountName === null || c.email_account === accountName),
  ).length;
}
</script>

<template>
  <aside
    class="flex h-full w-[224px] shrink-0 flex-col border-r border-[#e5e5e0] bg-[#f6f6f3] select-none"
    data-testid="nav-rail"
  >
    <div class="flex items-center justify-between px-3.5 py-3">
      <div class="flex items-center gap-2">
        <Mail class="h-4 w-4 text-[#1d4ed8]" />
        <span class="text-[14px] font-semibold tracking-tight text-[#141413]">Mail</span>
      </div>
      <button
        type="button"
        class="inline-flex items-center gap-1.5 rounded-md bg-[#141413] px-2.5 py-1 text-[12px] font-medium text-white hover:bg-[#2a2a28]"
        data-testid="compose-button"
        @click="store.openReplyComposer()"
      >
        <PenSquare class="h-3.5 w-3.5" />
        <span>Compose</span>
      </button>
    </div>

    <div class="px-2 pb-2">
      <button
        type="button"
        class="flex w-full items-center justify-between rounded-md border border-[#e5e5e0] bg-white px-2.5 py-1.5 text-[12px] text-[#5c5c57] hover:border-[#cfcfc8]"
        data-testid="open-command-palette"
        @click="store.showCommandPalette = true"
      >
        <span>Command palette</span>
        <kbd class="mc-key">⌘K</kbd>
      </button>
    </div>

    <nav class="flex-1 overflow-y-auto px-2 py-1" aria-label="Mailbox folders">
      <div class="space-y-0.5">
        <button
          v-for="item in navItems"
          :key="item.id"
          type="button"
          class="flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-left text-[13px] transition-colors"
          :class="
            store.activeFolder === item.id
              ? 'bg-white font-medium text-[#141413] shadow-[0_1px_2px_rgba(0,0,0,0.04)]'
              : 'text-[#444440] hover:bg-[#ecece7]'
          "
          :data-testid="`nav-${item.id}`"
          @click="selectFolder(item.id)"
        >
          <span class="flex items-center gap-2">
            <Inbox v-if="item.id === 'inbox'" class="h-3.5 w-3.5 text-[#5c5c57]" />
            <Sparkles v-else-if="item.id === 'proposals'" class="h-3.5 w-3.5 text-[#b45309]" />
            <CheckSquare v-else-if="item.id === 'todos'" class="h-3.5 w-3.5 text-[#1d4ed8]" />
            <Clock v-else-if="item.id === 'snoozed'" class="h-3.5 w-3.5 text-[#5c5c57]" />
            <Pin v-else-if="item.id === 'pinned'" class="h-3.5 w-3.5 text-[#5c5c57]" />
            <Star v-else-if="item.id === 'starred'" class="h-3.5 w-3.5 text-[#5c5c57]" />
            <Archive v-else-if="item.id === 'archived'" class="h-3.5 w-3.5 text-[#5c5c57]" />
            <Trash2 v-else class="h-3.5 w-3.5 text-[#5c5c57]" />
            <span>{{ item.label }}</span>
          </span>
          <span class="flex items-center gap-1.5">
            <span
              v-if="item.id === 'inbox' && unreadCountForAccount(store.selectedAccount) > 0"
              class="rounded bg-[#1d4ed8] px-1.5 py-0.5 text-[11px] font-medium tabular-nums text-white"
            >
              {{ unreadCountForAccount(store.selectedAccount) }}
            </span>
            <span
              v-else-if="item.id === 'proposals' && store.pendingProposalCount > 0"
              class="rounded bg-[#b45309] px-1.5 py-0.5 text-[11px] font-medium tabular-nums text-white"
              data-testid="proposal-count-badge"
            >
              {{ store.pendingProposalCount }}
            </span>
            <span
              v-else-if="item.id === 'todos' && store.openTodoCount > 0"
              class="rounded bg-[#e5e5e0] px-1.5 py-0.5 text-[11px] font-medium tabular-nums text-[#141413]"
              data-testid="todo-count-badge"
            >
              {{ store.openTodoCount }}
            </span>
            <kbd v-else-if="store.settings.showKeyboardHints" class="mc-key">{{ item.shortcut }}</kbd>
          </span>
        </button>
      </div>

      <div class="mt-5 border-t border-[#e5e5e0] pt-3">
        <div class="flex items-center justify-between px-2.5 pb-1.5">
          <span class="text-[11px] font-medium text-[#5c5c57]">Accounts</span>
          <button
            v-if="store.disabledAccounts.length > 0"
            type="button"
            class="text-[11px] text-[#7a7a74] hover:text-[#141413] hover:underline"
            data-testid="nav-disabled-accounts-hint"
            @click="store.showSettingsDialog = true"
          >
            {{ store.disabledAccounts.length }} disabled
          </button>
        </div>
        <button
          type="button"
          class="flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-left text-[12.5px]"
          :class="
            store.selectedAccount === null
              ? 'bg-white font-medium text-[#141413]'
              : 'text-[#444440] hover:bg-[#ecece7]'
          "
          data-testid="account-all"
          @click="store.selectedAccount = null"
        >
          <span>All Inboxes</span>
          <span class="text-[11px] tabular-nums text-[#5c5c57]">
            {{ unreadCountForAccount(null) }}
          </span>
        </button>

        <button
          v-for="acct in store.enabledAccounts"
          :key="acct.name"
          type="button"
          class="mt-0.5 flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-left text-[12.5px]"
          :class="
            store.selectedAccount === acct.name
              ? 'bg-white font-medium text-[#141413]'
              : 'text-[#444440] hover:bg-[#ecece7]'
          "
          :data-testid="`account-${acct.name}`"
          @click="store.selectedAccount = acct.name"
        >
          <span class="truncate" :title="acct.email_id">{{ acct.label }}</span>
          <span class="text-[11px] tabular-nums text-[#5c5c57]">
            {{ unreadCountForAccount(acct.name) }}
          </span>
        </button>
      </div>
    </nav>

    <div class="border-t border-[#e5e5e0] px-3 py-2.5 text-[11.5px] text-[#5c5c57]">
      <div class="flex items-center justify-between gap-2">
        <div class="truncate font-medium text-[#141413]" data-testid="current-user">
          {{ store.currentUser }}
        </div>
        <button
          type="button"
          class="inline-flex shrink-0 items-center gap-1 rounded px-1.5 py-1 text-[11.5px] text-[#5c5c57] hover:bg-[#e8e8e2] hover:text-[#141413]"
          title="Settings & Feature Flags (,)"
          data-testid="open-settings-button"
          @click="store.showSettingsDialog = true"
        >
          <Settings class="h-3.5 w-3.5" />
          <span>Settings</span>
        </button>
      </div>
      <div
        v-if="store.settings.showKeyboardHints"
        class="mt-1.5 flex items-center justify-between whitespace-nowrap text-[11px] text-[#5c5c57]"
      >
        <span><kbd class="mc-key">j</kbd><kbd class="mc-key ml-0.5">k</kbd> move</span>
        <span><kbd class="mc-key">e</kbd> archive</span>
        <span><kbd class="mc-key">h</kbd> snooze</span>
      </div>
    </div>
  </aside>
</template>
