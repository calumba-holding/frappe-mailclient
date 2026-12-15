<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useVirtualizer } from "@tanstack/vue-virtual";
import {
  Archive,
  Check,
  Clock,
  MailOpen,
  Pin,
  Plus,
  Search,
  Star,
  Trash2,
  X,
} from "lucide-vue-next";
import { useMailStore } from "@/stores/mail";
import type { SplitCategory } from "@/policy/triage";

const store = useMailStore();
const listContainerRef = ref<HTMLElement | null>(null);
const searchInputRef = ref<HTMLInputElement | null>(null);

const splits: readonly { readonly id: SplitCategory | "all"; readonly label: string }[] = [
  { id: "all", label: "All" },
  { id: "primary", label: "Primary" },
  { id: "updates", label: "Updates" },
  { id: "forums", label: "Forums" },
  { id: "promotions", label: "Promotions" },
];

const rows = computed(() => store.visibleConversations);
const enabledCustomSplits = computed(() =>
  store.settings.customSplits.filter((split) => split.enabled),
);
const isWideLayout = computed(
  () => store.isMobileViewport || store.settings.readerLayout !== "right",
);
const isCompactRow = computed(
  () => !store.isMobileViewport && isWideLayout.value && store.settings.compactListRows,
);
const selectedCount = computed(() => store.selectedThreadIds.length);

const virtualizer = useVirtualizer(
  computed(() => ({
    count: rows.value.length,
    getScrollElement: () => listContainerRef.value,
    estimateSize: () => (isCompactRow.value ? 44 : 96),
    overscan: 8,
  })),
);

const lastRenderedIndex = computed(() => virtualizer.value.getVirtualItems().at(-1)?.index ?? -1);

watch(
  () => [rows.value.length, lastRenderedIndex.value, store.canLoadOlder, store.loadingOlder] as const,
  ([count, lastIndex, canLoad, loading]) => {
    if (canLoad && !loading && lastIndex >= count - 10) void store.loadOlderConversations();
  },
  { immediate: true },
);

watch(
  () => store.selectedThreadId,
  (tid) => {
    if (!tid) return;
    const idx = rows.value.findIndex((c) => c.thread_id === tid);
    if (idx >= 0) {
      virtualizer.value.scrollToIndex(idx, { align: "auto" });
    }
  },
);

function measureRow(el: unknown): void {
  if (el instanceof Element) {
    virtualizer.value.measureElement(el);
  }
}

function handleRowClick(event: MouseEvent, threadId: string): void {
  if (event.shiftKey) {
    event.preventDefault();
    store.selectRangeTo(threadId);
    return;
  }
  if (event.metaKey || event.ctrlKey) {
    event.preventDefault();
    store.toggleThreadMultiSelect(threadId);
    return;
  }
  store.clearMultiSelection();
  void store.openThread(threadId);
}

function openSnoozeForRow(threadId: string): void {
  store.clearMultiSelection();
  store.selectedThreadId = threadId;
  store.snoozeMode = "snooze";
  store.showSnoozeDialog = true;
}

function formatShortDate(raw: string): string {
  if (!raw) return "";
  const parsed = new Date(raw.replace(" ", "T"));
  if (Number.isNaN(parsed.getTime())) return raw.slice(0, 10);
  return parsed.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function focusSearch(): void {
  searchInputRef.value?.focus();
}

defineExpose({ focusSearch });
</script>

<template>
  <section
    class="flex h-full flex-col bg-white"
    :class="isWideLayout ? 'w-full min-h-0 flex-1' : 'w-[360px] shrink-0 border-r border-[#e5e5e0]'"
    data-testid="conversation-list"
  >
    <div
      v-if="selectedCount > 0"
      class="flex flex-wrap items-center justify-between gap-2 border-b border-[#bfdbfe] bg-[#eff6ff] px-3 py-1.5 text-[12px]"
      data-testid="bulk-action-bar"
    >
      <div class="flex items-center gap-2">
        <span class="font-semibold text-[#1e3a8a]" data-testid="bulk-selected-count">
          {{ selectedCount }} selected
        </span>
        <span
          v-if="store.settings.showKeyboardHints && !store.isMobileViewport"
          class="text-[11px] text-[#3b82f6]"
        >
          <kbd class="mc-key">⇧↑</kbd><kbd class="mc-key ml-0.5">⇧↓</kbd> extend ·
          <kbd class="mc-key">e</kbd> archive
        </span>
      </div>

      <div class="flex flex-wrap items-center gap-1">
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded bg-[#141413] px-2.5 py-1 text-[11.5px] font-medium text-white hover:bg-[#2a2a28]"
          title="Archive selected (e)"
          data-testid="bulk-archive-button"
          @click="store.runBulkTriage('archive')"
        >
          <Archive class="h-3.5 w-3.5" />
          <span>Archive</span>
          <kbd v-if="store.settings.showKeyboardHints" class="ml-0.5 rounded bg-white/15 px-1 text-[10px]">e</kbd>
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded border border-[#bfdbfe] bg-white px-2 py-1 text-[11.5px] text-[#1e3a8a] hover:bg-[#dbeafe]"
          title="Snooze selected (h)"
          data-testid="bulk-snooze-button"
          @click="
            store.snoozeMode = 'snooze';
            store.showSnoozeDialog = true;
          "
        >
          <Clock class="h-3.5 w-3.5" />
          <span>Snooze</span>
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded border border-[#bfdbfe] bg-white px-2 py-1 text-[11.5px] text-[#1e3a8a] hover:bg-[#dbeafe]"
          title="Star selected (s)"
          data-testid="bulk-star-button"
          @click="store.runBulkFlag('star')"
        >
          <Star class="h-3.5 w-3.5" />
          <span>Star</span>
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded border border-[#bfdbfe] bg-white px-2 py-1 text-[11.5px] text-[#1e3a8a] hover:bg-[#dbeafe]"
          title="Mark selected unread (u)"
          data-testid="bulk-unread-button"
          @click="store.runBulkFlag('mark_unread')"
        >
          <MailOpen class="h-3.5 w-3.5" />
          <span>Unread</span>
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded border border-[#fecaca] bg-white px-2 py-1 text-[11.5px] text-[#b91c1c] hover:bg-[#fef2f2]"
          title="Move selected to Trash (#)"
          data-testid="bulk-trash-button"
          @click="store.runBulkTriage('trash')"
        >
          <Trash2 class="h-3.5 w-3.5" />
          <span>Trash</span>
        </button>
        <button
          type="button"
          class="ml-1 rounded p-1 text-[#1e3a8a] hover:bg-[#dbeafe]"
          title="Clear selection (Esc)"
          aria-label="Clear selection"
          data-testid="bulk-clear-button"
          @click="store.clearMultiSelection()"
        >
          <X class="h-3.5 w-3.5" />
        </button>
      </div>
    </div>

    <div
      v-else
      class="border-b border-[#e5e5e0] px-3 py-2"
      :class="
        store.isMobileViewport
          ? 'flex flex-col gap-2'
          : isWideLayout
            ? 'flex flex-wrap items-center justify-between gap-2.5'
            : ''
      "
      :data-tauri-drag-region="store.isNativeMac ? '' : undefined"
    >
      <div
        v-if="store.activeFolder === 'inbox' && store.settings.enableSplitInbox"
        class="flex items-center gap-1"
        :class="
          store.isMobileViewport
            ? 'flex-nowrap overflow-x-auto no-scrollbar pb-0.5'
            : isWideLayout
              ? 'flex-wrap'
              : 'order-2 mt-2 flex-wrap'
        "
        role="tablist"
        aria-label="Split inbox categories"
        data-testid="split-inbox-bar"
      >
        <button
          v-for="split in splits"
          :key="split.id"
          type="button"
          role="tab"
          :aria-selected="store.activeSplit === split.id"
          class="shrink-0 rounded px-2.5 py-1 text-[11.5px] md:px-2 md:py-0.5"
          :class="
            store.activeSplit === split.id
              ? 'bg-[#141413] font-medium text-white'
              : 'text-[#5c5c57] hover:bg-[#f0f0ec]'
          "
          :data-testid="`split-${split.id}`"
          @click="store.activeSplit = split.id"
        >
          {{ split.label }}
        </button>

        <button
          v-for="customSplit in enabledCustomSplits"
          :key="customSplit.id"
          type="button"
          role="tab"
          :aria-selected="store.activeSplit === `custom:${customSplit.id}`"
          class="inline-flex shrink-0 items-center gap-1 rounded px-2.5 py-1 text-[11.5px] md:px-2 md:py-0.5"
          :class="
            store.activeSplit === `custom:${customSplit.id}`
              ? 'bg-[#1d4ed8] font-medium text-white'
              : 'bg-[#f4f4f0] text-[#2e2e2b] hover:bg-[#e8e8e2]'
          "
          :data-testid="`split-custom-${customSplit.id}`"
          @click="store.activeSplit = `custom:${customSplit.id}`"
        >
          <span>{{ customSplit.name }}</span>
          <span
            v-if="store.countForCustomSplit(customSplit) > 0"
            class="text-[10.5px] tabular-nums opacity-80"
          >
            {{ store.countForCustomSplit(customSplit) }}
          </span>
        </button>

        <button
          type="button"
          class="shrink-0 rounded p-1 text-[#7a7a74] hover:bg-[#f0f0ec] hover:text-[#141413]"
          title="Manage custom split inboxes"
          aria-label="Manage custom split inboxes"
          data-testid="manage-splits-button"
          @click="store.openSettings('splits')"
        >
          <Plus class="h-3.5 w-3.5" />
        </button>
      </div>

      <div
        class="flex items-center gap-2"
        :class="
          store.isMobileViewport
            ? 'w-full'
            : isWideLayout
              ? 'min-w-[260px] flex-1 max-w-md justify-end'
              : 'w-full'
        "
      >
        <div class="relative flex flex-1 items-center">
          <Search class="pointer-events-none absolute left-2.5 h-3.5 w-3.5 text-[#7a7a74]" />
          <input
            ref="searchInputRef"
            v-model="store.searchQuery"
            type="search"
            :placeholder="store.isMobileViewport ? 'Search mail...' : 'Search mail (/)'"
            class="w-full rounded-md border border-[#e5e5e0] bg-[#f8f8f6] py-1 pl-8 pr-2.5 text-[12.5px] text-[#141413] placeholder:text-[#7a7a74] focus:border-[#1d4ed8] focus:bg-white focus:outline-none"
            data-testid="search-input"
          />
        </div>
      </div>
    </div>

    <div
      v-if="rows.length === 0"
      class="flex flex-1 flex-col items-center justify-center px-6 text-center text-[#5c5c57]"
      data-testid="empty-list"
    >
      <template v-if="store.accounts.length > 0 && store.enabledAccounts.length === 0">
        <p class="text-[13px] font-medium text-[#141413]">
          All email accounts are disabled for Frappe Mail
        </p>
        <p class="mt-1 text-[12px]">Re-enable an account in App Settings to view its messages.</p>
        <button
          type="button"
          class="mt-3 rounded-md bg-[#141413] px-3 py-1.5 text-[12px] font-medium text-white hover:bg-[#2a2a28]"
          data-testid="empty-open-settings"
          @click="store.openSettings('accounts')"
        >
          Open Settings
        </button>
      </template>
      <p v-else-if="store.loadingOlder" class="text-[13px] text-[#5c5c57]">Loading older mail…</p>
      <template v-else-if="store.olderLoadFailed">
        <p class="text-[13px] font-medium text-[#141413]">Couldn't load older mail</p>
        <button
          type="button"
          class="mt-3 rounded-md bg-[#141413] px-3 py-1.5 text-[12px] font-medium text-white hover:bg-[#2a2a28]"
          data-testid="older-retry"
          @click="store.retryOlderConversations()"
        >
          Try again
        </button>
      </template>
      <template v-else>
        <p class="text-[13px] font-medium text-[#141413]">No mail in this view</p>
        <p class="mt-1 text-[12px]">Press <kbd class="mc-key">c</kbd> to compose or switch folders.</p>
      </template>
    </div>

    <div v-else ref="listContainerRef" class="flex-1 overflow-y-auto select-none">
      <div
        class="relative w-full"
        :style="{ height: `${virtualizer.getTotalSize()}px` }"
      >
        <div
          v-for="vRow in virtualizer.getVirtualItems()"
          :key="`${isCompactRow ? 'c' : 's'}:${rows[vRow.index]?.thread_id ?? vRow.index}`"
          :ref="measureRow"
          :data-index="vRow.index"
          class="absolute left-0 top-0 w-full"
          :style="{ transform: `translateY(${vRow.start}px)` }"
        >
          <div
            v-if="rows[vRow.index] && isCompactRow"
            role="button"
            tabindex="0"
            class="group flex h-[44px] w-full cursor-pointer items-center gap-3 border-b border-[#efefe9] px-3 text-left focus:outline-none"
            :class="
              store.isThreadMultiSelected(rows[vRow.index]!.thread_id)
                ? 'bg-[#dbeafe]/75 border-l-2 border-l-[#1d4ed8]'
                : !store.isMobileViewport && store.selectedThreadId === rows[vRow.index]?.thread_id
                  ? 'bg-[#eff6ff] border-l-2 border-l-[#1d4ed8]'
                  : 'hover:bg-[#f9f9f7]'
            "
            :aria-selected="
              store.isThreadMultiSelected(rows[vRow.index]!.thread_id) ||
              store.selectedThreadId === rows[vRow.index]?.thread_id
            "
            :data-testid="`thread-row-${rows[vRow.index]?.thread_id}`"
            @click="handleRowClick($event, rows[vRow.index]!.thread_id)"
            @keydown.enter.prevent="store.openThread(rows[vRow.index]!.thread_id)"
          >
            <button
              type="button"
              class="flex h-4 w-4 shrink-0 items-center justify-center rounded border focus:outline-none"
              :class="
                store.isThreadMultiSelected(rows[vRow.index]!.thread_id)
                  ? 'border-[#1d4ed8] bg-[#1d4ed8] text-white'
                  : 'border-[#d6d6d0] bg-white text-transparent hover:border-[#1d4ed8]'
              "
              :aria-label="`Select ${rows[vRow.index]?.subject}`"
              :data-testid="`thread-checkbox-${rows[vRow.index]?.thread_id}`"
              @click.stop="store.toggleThreadMultiSelect(rows[vRow.index]!.thread_id)"
            >
              <Check class="h-3 w-3" />
            </button>

            <div class="flex w-[200px] shrink-0 items-center gap-1.5">
              <span
                class="h-2 w-2 shrink-0 rounded-full"
                :class="rows[vRow.index]?.seen ? 'bg-transparent' : 'bg-[#1d4ed8]'"
                :aria-label="rows[vRow.index]?.seen ? undefined : 'Unread'"
              />
              <span
                class="truncate text-[12.5px]"
                :class="rows[vRow.index]?.seen ? 'text-[#444440]' : 'font-semibold text-[#141413]'"
              >
                {{ rows[vRow.index]?.participants[0] || rows[vRow.index]?.email_account }}
              </span>
              <span
                v-if="(rows[vRow.index]?.message_count ?? 1) > 1"
                class="shrink-0 text-[11px] tabular-nums text-[#7a7a74]"
              >
                ({{ rows[vRow.index]?.message_count }})
              </span>
            </div>

            <div class="flex min-w-0 flex-1 items-baseline gap-2 truncate text-[12.5px]">
              <span
                class="shrink-0 max-w-[46%] truncate"
                :class="rows[vRow.index]?.seen ? 'text-[#2e2e2b]' : 'font-semibold text-[#141413]'"
              >
                {{ rows[vRow.index]?.subject }}
              </span>
              <span class="truncate text-[12px] text-[#6b6b66]">
                {{ rows[vRow.index]?.snippet }}
              </span>
            </div>

            <div class="flex shrink-0 items-center gap-1.5">
              <span
                v-if="(rows[vRow.index]?.pending_proposals ?? 0) > 0"
                class="rounded bg-[#fffbeb] px-1.5 py-0.5 text-[10.5px] font-medium text-[#b45309]"
              >
                {{ rows[vRow.index]?.pending_proposals }} proposal
              </span>
              <span
                v-if="(rows[vRow.index]?.open_todos ?? 0) > 0"
                class="rounded bg-[#eff6ff] px-1.5 py-0.5 text-[10.5px] font-medium text-[#1d4ed8]"
              >
                {{ rows[vRow.index]?.open_todos }} ToDo
              </span>
              <span
                v-if="rows[vRow.index]?.reply_reminder_active"
                class="rounded bg-[#fef3c7] px-1.5 py-0.5 text-[10.5px] font-medium text-[#92400e]"
              >
                No reply yet
              </span>
              <span
                v-if="rows[vRow.index]?.folder_state === 'snoozed'"
                class="inline-flex items-center gap-0.5 rounded bg-[#f0f0ec] px-1.5 py-0.5 text-[10.5px] text-[#5c5c57]"
              >
                <Clock class="h-2.5 w-2.5" />
                Snoozed
              </span>
              <span
                v-if="rows[vRow.index]?.claim_holder"
                class="rounded bg-[#f0fdf4] px-1.5 py-0.5 text-[10.5px] font-medium text-[#15803d]"
              >
                {{ rows[vRow.index]?.claim_holder }} {{ rows[vRow.index]?.claim_kind }}
              </span>
            </div>

            <div class="flex w-[108px] shrink-0 items-center justify-end">
              <div class="flex items-center gap-1 text-[11px] tabular-nums text-[#7a7a74] group-hover:hidden">
                <Pin v-if="rows[vRow.index]?.pinned" class="h-3 w-3 text-[#1d4ed8]" />
                <Star v-if="rows[vRow.index]?.starred" class="h-3 w-3 fill-[#b45309] text-[#b45309]" />
                <span>{{ formatShortDate(rows[vRow.index]?.last_message_at || "") }}</span>
              </div>
              <div class="hidden items-center gap-0.5 group-hover:flex">
                <button
                  type="button"
                  class="rounded p-1 text-[#444440] hover:bg-[#e5e5e0] hover:text-[#141413]"
                  title="Archive (e)"
                  :data-testid="`row-archive-${rows[vRow.index]?.thread_id}`"
                  @click.stop="store.runTriage(rows[vRow.index]!.thread_id, 'archive')"
                >
                  <Archive class="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  class="rounded p-1 text-[#444440] hover:bg-[#e5e5e0] hover:text-[#141413]"
                  title="Snooze (h)"
                  @click.stop="openSnoozeForRow(rows[vRow.index]!.thread_id)"
                >
                  <Clock class="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  class="rounded p-1 text-[#444440] hover:bg-[#e5e5e0]"
                  title="Star (s)"
                  @click.stop="
                    store.toggleFlag(
                      rows[vRow.index]!.thread_id,
                      rows[vRow.index]?.starred ? 'unstar' : 'star',
                    )
                  "
                >
                  <Star
                    class="h-3.5 w-3.5"
                    :class="rows[vRow.index]?.starred ? 'fill-[#b45309] text-[#b45309]' : ''"
                  />
                </button>
                <button
                  type="button"
                  class="rounded p-1 text-[#444440] hover:bg-[#fee2e2] hover:text-[#b91c1c]"
                  title="Trash (#)"
                  @click.stop="store.runTriage(rows[vRow.index]!.thread_id, 'trash')"
                >
                  <Trash2 class="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          </div>

          <div
            v-else-if="rows[vRow.index]"
            role="button"
            tabindex="0"
            class="group flex w-full cursor-pointer items-start gap-2.5 border-b border-[#efefe9] px-3 py-2.5 text-left focus:outline-none"
            :class="
              store.isThreadMultiSelected(rows[vRow.index]!.thread_id)
                ? 'bg-[#dbeafe]/75 border-l-2 border-l-[#1d4ed8]'
                : !store.isMobileViewport && store.selectedThreadId === rows[vRow.index]?.thread_id
                  ? 'bg-[#eff6ff] border-l-2 border-l-[#1d4ed8]'
                  : 'hover:bg-[#f9f9f7]'
            "
            :data-testid="`thread-row-${rows[vRow.index]?.thread_id}`"
            @click="handleRowClick($event, rows[vRow.index]!.thread_id)"
            @keydown.enter.prevent="store.openThread(rows[vRow.index]!.thread_id)"
          >
            <button
              type="button"
              class="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border focus:outline-none"
              :class="
                store.isThreadMultiSelected(rows[vRow.index]!.thread_id)
                  ? 'border-[#1d4ed8] bg-[#1d4ed8] text-white'
                  : 'border-[#d6d6d0] bg-white text-transparent hover:border-[#1d4ed8]'
              "
              :aria-label="`Select ${rows[vRow.index]?.subject}`"
              :data-testid="`thread-checkbox-${rows[vRow.index]?.thread_id}`"
              @click.stop="store.toggleThreadMultiSelect(rows[vRow.index]!.thread_id)"
            >
              <Check class="h-3 w-3" />
            </button>

            <div class="min-w-0 flex-1">
              <div class="flex items-center justify-between gap-2">
                <div class="flex min-w-0 items-center gap-1.5">
                  <span
                    v-if="!rows[vRow.index]?.seen"
                    class="h-2 w-2 shrink-0 rounded-full bg-[#1d4ed8]"
                    aria-label="Unread"
                  />
                  <span
                    class="truncate text-[12.5px]"
                    :class="rows[vRow.index]?.seen ? 'text-[#444440]' : 'font-semibold text-[#141413]'"
                  >
                    {{ rows[vRow.index]?.participants[0] || rows[vRow.index]?.email_account }}
                  </span>
                  <span
                    v-if="(rows[vRow.index]?.message_count ?? 1) > 1"
                    class="text-[11px] tabular-nums text-[#7a7a74]"
                  >
                    ({{ rows[vRow.index]?.message_count }})
                  </span>
                </div>
                <div class="flex shrink-0 items-center gap-1 text-[11px] tabular-nums text-[#7a7a74]">
                  <button
                    v-if="!store.isMobileViewport"
                    type="button"
                    class="hidden rounded p-0.5 text-[#444440] hover:bg-[#e5e5e0] group-hover:inline-flex"
                    title="Archive (e)"
                    :data-testid="`row-archive-${rows[vRow.index]?.thread_id}`"
                    @click.stop="store.runTriage(rows[vRow.index]!.thread_id, 'archive')"
                  >
                    <Archive class="h-3 w-3" />
                  </button>
                  <Pin v-if="rows[vRow.index]?.pinned" class="h-3 w-3 text-[#1d4ed8]" />
                  <Star v-if="rows[vRow.index]?.starred" class="h-3 w-3 fill-[#b45309] text-[#b45309]" />
                  <span>{{ formatShortDate(rows[vRow.index]?.last_message_at || "") }}</span>
                </div>
              </div>

              <div
                class="mt-0.5 truncate text-[12.5px]"
                :class="rows[vRow.index]?.seen ? 'text-[#2e2e2b]' : 'font-medium text-[#141413]'"
              >
                {{ rows[vRow.index]?.subject }}
              </div>

              <div class="mt-0.5 truncate text-[12px] text-[#6b6b66]">
                {{ rows[vRow.index]?.snippet }}
              </div>

              <div
                v-if="
                  (rows[vRow.index]?.pending_proposals ?? 0) > 0 ||
                  (rows[vRow.index]?.open_todos ?? 0) > 0 ||
                  rows[vRow.index]?.reply_reminder_active ||
                  rows[vRow.index]?.claim_holder ||
                  rows[vRow.index]?.folder_state === 'snoozed'
                "
                class="mt-1.5 flex flex-wrap items-center gap-1.5"
              >
                <span
                  v-if="(rows[vRow.index]?.pending_proposals ?? 0) > 0"
                  class="rounded bg-[#fffbeb] px-1.5 py-0.5 text-[10.5px] font-medium text-[#b45309]"
                >
                  {{ rows[vRow.index]?.pending_proposals }} proposal
                </span>
                <span
                  v-if="(rows[vRow.index]?.open_todos ?? 0) > 0"
                  class="rounded bg-[#eff6ff] px-1.5 py-0.5 text-[10.5px] font-medium text-[#1d4ed8]"
                >
                  {{ rows[vRow.index]?.open_todos }} ToDo
                </span>
                <span
                  v-if="rows[vRow.index]?.reply_reminder_active"
                  class="rounded bg-[#fef3c7] px-1.5 py-0.5 text-[10.5px] font-medium text-[#92400e]"
                >
                  No reply yet
                </span>
                <span
                  v-if="rows[vRow.index]?.folder_state === 'snoozed'"
                  class="inline-flex items-center gap-0.5 rounded bg-[#f0f0ec] px-1.5 py-0.5 text-[10.5px] text-[#5c5c57]"
                >
                  <Clock class="h-2.5 w-2.5" />
                  Snoozed
                </span>
                <span
                  v-if="rows[vRow.index]?.claim_holder"
                  class="rounded bg-[#f0fdf4] px-1.5 py-0.5 text-[10.5px] font-medium text-[#15803d]"
                >
                  {{ rows[vRow.index]?.claim_holder }} {{ rows[vRow.index]?.claim_kind }}
                </span>
              </div>
            </div>
          </div>
        </div>
      </div>
      <div
        v-if="store.olderLoadFailed"
        class="flex items-center justify-center gap-2 border-t border-[#efefe9] py-3 text-[12px] text-[#5c5c57]"
      >
        Couldn't load older mail.
        <button
          type="button"
          class="font-medium text-[#1d4ed8] hover:underline"
          data-testid="older-retry"
          @click="store.retryOlderConversations()"
        >
          Try again
        </button>
      </div>
    </div>
  </section>
</template>
