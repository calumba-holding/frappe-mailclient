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
    class="flex h-full flex-col bg-mc-canvas"
    :class="isWideLayout ? 'w-full min-h-0 flex-1' : 'w-[360px] shrink-0 border-r border-mc-hairline'"
    data-testid="conversation-list"
  >
    <div
      v-if="selectedCount > 0"
      class="flex flex-wrap items-center justify-between gap-2 border-b border-mc-hairline-dark bg-mc-primary px-3.5 py-2 text-[12.5px] text-white"
      data-testid="bulk-action-bar"
    >
      <div class="flex items-center gap-2.5">
        <span class="mc-w-display text-mc-violet-soft" data-testid="bulk-selected-count">
          {{ selectedCount }} selected
        </span>
        <span
          v-if="store.settings.showKeyboardHints && !store.isMobileViewport"
          class="text-[11px] text-white/65"
        >
          <kbd class="mc-key-dark">⇧↑</kbd><kbd class="mc-key-dark ml-0.5">⇧↓</kbd> extend ·
          <kbd class="mc-key-dark">e</kbd> archive
        </span>
      </div>

      <div class="flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded-[8px] bg-mc-violet-soft px-2.5 py-1 text-[12px] mc-w-cap text-mc-primary hover:bg-[#d8c8fc]"
          title="Archive selected (e)"
          data-testid="bulk-archive-button"
          @click="store.runBulkTriage('archive')"
        >
          <Archive class="h-3.5 w-3.5" />
          <span>Archive</span>
          <kbd v-if="store.settings.showKeyboardHints" class="ml-0.5 rounded-[4px] bg-mc-primary/15 px-1 text-[10px]">e</kbd>
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded-[8px] border border-mc-hairline-dark bg-white/10 px-2.5 py-1 text-[12px] text-white hover:bg-white/15"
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
          class="inline-flex items-center gap-1 rounded-[8px] border border-mc-hairline-dark bg-white/10 px-2.5 py-1 text-[12px] text-white hover:bg-white/15"
          title="Star selected (s)"
          data-testid="bulk-star-button"
          @click="store.runBulkFlag('star')"
        >
          <Star class="h-3.5 w-3.5" />
          <span>Star</span>
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded-[8px] border border-mc-hairline-dark bg-white/10 px-2.5 py-1 text-[12px] text-white hover:bg-white/15"
          title="Mark selected unread (u)"
          data-testid="bulk-unread-button"
          @click="store.runBulkFlag('mark_unread')"
        >
          <MailOpen class="h-3.5 w-3.5" />
          <span>Unread</span>
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded-[8px] border border-mc-danger-border/40 bg-mc-danger/25 px-2.5 py-1 text-[12px] text-[#fecaca] hover:bg-mc-danger/40"
          title="Move selected to Trash (#)"
          data-testid="bulk-trash-button"
          @click="store.runBulkTriage('trash')"
        >
          <Trash2 class="h-3.5 w-3.5" />
          <span>Trash</span>
        </button>
        <button
          type="button"
          class="ml-0.5 rounded-[8px] p-1 text-white/70 hover:bg-white/15 hover:text-white"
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
      class="border-b border-mc-hairline px-3 py-2"
      :class="
        store.isMobileViewport
          ? 'flex flex-col gap-2'
          : isWideLayout
            ? 'flex flex-wrap items-center justify-between gap-2'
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
          class="shrink-0 rounded-full px-2.5 py-1 text-[11.5px] mc-w-cap leading-none transition-colors"
          :class="
            store.activeSplit === split.id
              ? 'bg-mc-primary text-white'
              : 'border border-mc-hairline bg-mc-canvas text-mc-ink-mute hover:border-mc-hairline-dark/40 hover:bg-mc-canvas-soft hover:text-mc-ink'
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
          class="inline-flex shrink-0 items-center gap-1 rounded-full px-2.5 py-1 text-[11.5px] mc-w-cap leading-none transition-colors"
          :class="
            store.activeSplit === `custom:${customSplit.id}`
              ? 'bg-mc-teal-deep text-white'
              : 'border border-mc-hairline bg-mc-canvas-soft text-mc-ink hover:border-mc-hairline-dark/40'
          "
          :data-testid="`split-custom-${customSplit.id}`"
          @click="store.activeSplit = `custom:${customSplit.id}`"
        >
          <span>{{ customSplit.name }}</span>
          <span
            v-if="store.countForCustomSplit(customSplit) > 0"
            class="text-[11px] tabular-nums opacity-80"
          >
            {{ store.countForCustomSplit(customSplit) }}
          </span>
        </button>

        <button
          type="button"
          class="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-mc-hairline bg-mc-canvas text-mc-ink-mute transition-colors hover:border-mc-hairline-dark hover:text-mc-ink"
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
          <Search class="pointer-events-none absolute left-3 h-3.5 w-3.5 text-mc-ink-faint" />
          <input
            ref="searchInputRef"
            v-model="store.searchQuery"
            type="search"
            :placeholder="store.isMobileViewport ? 'Search mail...' : 'Search mail (/)'"
            class="w-full rounded-[6px] border border-mc-hairline bg-mc-canvas-soft py-1 pl-8 pr-3 text-[12.5px] text-mc-ink placeholder:text-mc-ink-faint transition-colors focus:border-mc-primary focus:bg-mc-canvas focus:outline-none"
            data-testid="search-input"
          />
        </div>
      </div>
    </div>

    <div
      v-if="rows.length === 0"
      class="flex flex-1 flex-col items-center justify-center px-6 text-center text-mc-ink-mute"
      data-testid="empty-list"
    >
      <template v-if="store.accounts.length > 0 && store.enabledAccounts.length === 0">
        <p class="text-[15px] mc-w-display tracking-[-0.015em] text-mc-ink">
          All email accounts are disabled for Frappe Mail
        </p>
        <p class="mt-1 text-[13px] text-mc-ink-mute">Re-enable an account in App Settings to view its messages.</p>
        <button
          type="button"
          class="mt-4 rounded-[8px] bg-mc-primary px-4 py-2 text-[13px] mc-w-cap text-white hover:bg-mc-primary-deep"
          data-testid="empty-open-settings"
          @click="store.openSettings('accounts')"
        >
          Open Settings
        </button>
      </template>
      <p v-else-if="store.loadingOlder" class="text-[13px] text-mc-ink-mute">Loading older mail…</p>
      <template v-else-if="store.olderLoadFailed">
        <p class="text-[13px] font-medium text-mc-ink">Couldn't load older mail</p>
        <button
          type="button"
          class="mt-3 rounded-md bg-mc-primary px-3 py-1.5 text-[12px] font-medium text-white hover:bg-mc-primary-deep"
          data-testid="older-retry"
          @click="store.retryOlderConversations()"
        >
          Try again
        </button>
      </template>
      <template v-else>
        <p class="text-[15px] mc-w-display tracking-[-0.015em] text-mc-ink">No mail in this view</p>
        <p class="mt-1 text-[13px] text-mc-ink-mute">Press <kbd class="mc-key">c</kbd> to compose or switch folders.</p>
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
            class="group flex h-[44px] w-full cursor-pointer items-center gap-3 border-b border-mc-hairline-subtle px-3.5 text-left transition-colors focus:outline-none"
            :class="
              store.isThreadMultiSelected(rows[vRow.index]!.thread_id)
                ? 'border-l-2 border-l-mc-primary bg-mc-primary-soft'
                : !store.isMobileViewport && store.selectedThreadId === rows[vRow.index]?.thread_id
                  ? 'border-l-2 border-l-mc-primary bg-mc-primary-soft/80'
                  : 'hover:bg-mc-canvas-soft'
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
              class="flex h-4 w-4 shrink-0 items-center justify-center rounded-[4px] border transition-colors focus:outline-none"
              :class="
                store.isThreadMultiSelected(rows[vRow.index]!.thread_id)
                  ? 'border-mc-primary bg-mc-primary text-white'
                  : 'border-mc-hairline bg-mc-canvas text-transparent hover:border-mc-primary'
              "
              :aria-label="`Select ${rows[vRow.index]?.subject}`"
              :data-testid="`thread-checkbox-${rows[vRow.index]?.thread_id}`"
              @click.stop="store.toggleThreadMultiSelect(rows[vRow.index]!.thread_id)"
            >
              <Check class="h-3 w-3" />
            </button>

            <div class="flex w-[200px] shrink-0 items-center gap-2">
              <span
                class="h-2 w-2 shrink-0 rounded-full"
                :class="rows[vRow.index]?.seen ? 'bg-transparent' : 'bg-mc-primary'"
                :aria-label="rows[vRow.index]?.seen ? undefined : 'Unread'"
              />
              <span
                class="truncate text-[13px]"
                :class="rows[vRow.index]?.seen ? 'mc-w-body text-mc-ink-mute' : 'mc-w-display text-mc-ink'"
              >
                {{ rows[vRow.index]?.participants[0] || rows[vRow.index]?.email_account }}
              </span>
              <span
                v-if="(rows[vRow.index]?.message_count ?? 1) > 1"
                class="shrink-0 text-[11px] tabular-nums text-mc-ink-faint"
              >
                ({{ rows[vRow.index]?.message_count }})
              </span>
            </div>

            <div class="flex min-w-0 flex-1 items-baseline gap-2 truncate text-[13px]">
              <span
                class="shrink-0 max-w-[46%] truncate"
                :class="rows[vRow.index]?.seen ? 'mc-w-body text-mc-ink' : 'mc-w-display text-mc-ink'"
              >
                {{ rows[vRow.index]?.subject }}
              </span>
              <span class="truncate text-[12.5px] text-mc-ink-mute">
                {{ rows[vRow.index]?.snippet }}
              </span>
            </div>

            <div class="flex shrink-0 items-center gap-1.5">
              <span
                v-if="(rows[vRow.index]?.pending_proposals ?? 0) > 0"
                class="rounded-[4px] border border-mc-violet-soft/60 bg-mc-violet-tint px-1.5 py-0.5 text-[11px] mc-w-display text-mc-primary"
              >
                {{ rows[vRow.index]?.pending_proposals }} proposal
              </span>
              <span
                v-if="(rows[vRow.index]?.open_todos ?? 0) > 0"
                class="rounded-[4px] bg-mc-teal-soft px-1.5 py-0.5 text-[11px] mc-w-display text-mc-teal-deep"
              >
                {{ rows[vRow.index]?.open_todos }} ToDo
              </span>
              <span
                v-if="rows[vRow.index]?.reply_reminder_active"
                class="rounded-[4px] bg-mc-primary-soft px-1.5 py-0.5 text-[11px] mc-w-display text-mc-primary"
              >
                No reply yet
              </span>
              <span
                v-if="rows[vRow.index]?.folder_state === 'snoozed'"
                class="inline-flex items-center gap-0.5 rounded-[4px] border border-mc-hairline bg-mc-canvas-soft px-1.5 py-0.5 text-[11px] text-mc-ink-mute"
              >
                <Clock class="h-2.5 w-2.5" />
                Snoozed
              </span>
              <span
                v-if="rows[vRow.index]?.claim_holder"
                class="rounded-[4px] bg-mc-teal-soft px-1.5 py-0.5 text-[11px] mc-w-display text-mc-teal-mid"
              >
                {{ rows[vRow.index]?.claim_holder }} {{ rows[vRow.index]?.claim_kind }}
              </span>
            </div>

            <div class="flex w-[108px] shrink-0 items-center justify-end">
              <div class="flex items-center gap-1.5 text-[11.5px] tabular-nums text-mc-ink-faint group-hover:hidden">
                <Pin v-if="rows[vRow.index]?.pinned" class="h-3 w-3 text-mc-primary" />
                <Star v-if="rows[vRow.index]?.starred" class="h-3 w-3 fill-mc-violet-soft text-mc-primary" />
                <span>{{ formatShortDate(rows[vRow.index]?.last_message_at || "") }}</span>
              </div>
              <div class="hidden items-center gap-0.5 group-hover:flex">
                <button
                  type="button"
                  class="rounded-[6px] p-1 text-mc-ink-mute hover:bg-mc-hairline/60 hover:text-mc-ink"
                  title="Archive (e)"
                  :data-testid="`row-archive-${rows[vRow.index]?.thread_id}`"
                  @click.stop="store.runTriage(rows[vRow.index]!.thread_id, 'archive')"
                >
                  <Archive class="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  class="rounded-[6px] p-1 text-mc-ink-mute hover:bg-mc-hairline/60 hover:text-mc-ink"
                  title="Snooze (h)"
                  @click.stop="openSnoozeForRow(rows[vRow.index]!.thread_id)"
                >
                  <Clock class="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  class="rounded-[6px] p-1 text-mc-ink-mute hover:bg-mc-hairline/60 hover:text-mc-ink"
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
                    :class="rows[vRow.index]?.starred ? 'fill-mc-violet-soft text-mc-primary' : ''"
                  />
                </button>
                <button
                  type="button"
                  class="rounded-[6px] p-1 text-mc-ink-mute hover:bg-mc-danger-soft hover:text-mc-danger"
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
            class="group flex w-full cursor-pointer items-start gap-2.5 border-b border-mc-hairline-subtle px-3.5 py-3 text-left transition-colors focus:outline-none"
            :class="
              store.isThreadMultiSelected(rows[vRow.index]!.thread_id)
                ? 'border-l-2 border-l-mc-primary bg-mc-primary-soft'
                : !store.isMobileViewport && store.selectedThreadId === rows[vRow.index]?.thread_id
                  ? 'border-l-2 border-l-mc-primary bg-mc-primary-soft/80'
                  : 'hover:bg-mc-canvas-soft'
            "
            :data-testid="`thread-row-${rows[vRow.index]?.thread_id}`"
            @click="handleRowClick($event, rows[vRow.index]!.thread_id)"
            @keydown.enter.prevent="store.openThread(rows[vRow.index]!.thread_id)"
          >
            <button
              type="button"
              class="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-[4px] border transition-colors focus:outline-none"
              :class="
                store.isThreadMultiSelected(rows[vRow.index]!.thread_id)
                  ? 'border-mc-primary bg-mc-primary text-white'
                  : 'border-mc-hairline bg-mc-canvas text-transparent hover:border-mc-primary'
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
                    class="h-2 w-2 shrink-0 rounded-full bg-mc-primary"
                    aria-label="Unread"
                  />
                  <span
                    class="truncate text-[13px]"
                    :class="rows[vRow.index]?.seen ? 'mc-w-body text-mc-ink-mute' : 'mc-w-display text-mc-ink'"
                  >
                    {{ rows[vRow.index]?.participants[0] || rows[vRow.index]?.email_account }}
                  </span>
                  <span
                    v-if="(rows[vRow.index]?.message_count ?? 1) > 1"
                    class="text-[11px] tabular-nums text-mc-ink-faint"
                  >
                    ({{ rows[vRow.index]?.message_count }})
                  </span>
                </div>
                <div class="flex shrink-0 items-center gap-1.5 text-[11.5px] tabular-nums text-mc-ink-faint">
                  <button
                    v-if="!store.isMobileViewport"
                    type="button"
                    class="hidden rounded-[6px] p-0.5 text-mc-ink-mute hover:bg-mc-hairline/60 hover:text-mc-ink group-hover:inline-flex"
                    title="Archive (e)"
                    :data-testid="`row-archive-${rows[vRow.index]?.thread_id}`"
                    @click.stop="store.runTriage(rows[vRow.index]!.thread_id, 'archive')"
                  >
                    <Archive class="h-3 w-3" />
                  </button>
                  <Pin v-if="rows[vRow.index]?.pinned" class="h-3 w-3 text-mc-primary" />
                  <Star v-if="rows[vRow.index]?.starred" class="h-3 w-3 fill-mc-violet-soft text-mc-primary" />
                  <span>{{ formatShortDate(rows[vRow.index]?.last_message_at || "") }}</span>
                </div>
              </div>

              <div
                class="mt-0.5 truncate text-[13px]"
                :class="rows[vRow.index]?.seen ? 'mc-w-body text-mc-ink' : 'mc-w-display text-mc-ink'"
              >
                {{ rows[vRow.index]?.subject }}
              </div>

              <div class="mt-0.5 truncate text-[12.5px] text-mc-ink-mute">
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
                class="mt-2 flex flex-wrap items-center gap-1.5"
              >
                <span
                  v-if="(rows[vRow.index]?.pending_proposals ?? 0) > 0"
                  class="rounded-[4px] border border-mc-violet-soft/60 bg-mc-violet-tint px-1.5 py-0.5 text-[11px] mc-w-display text-mc-primary"
                >
                  {{ rows[vRow.index]?.pending_proposals }} proposal
                </span>
                <span
                  v-if="(rows[vRow.index]?.open_todos ?? 0) > 0"
                  class="rounded-[4px] bg-mc-teal-soft px-1.5 py-0.5 text-[11px] mc-w-display text-mc-teal-deep"
                >
                  {{ rows[vRow.index]?.open_todos }} ToDo
                </span>
                <span
                  v-if="rows[vRow.index]?.reply_reminder_active"
                  class="rounded-[4px] bg-mc-primary-soft px-1.5 py-0.5 text-[11px] mc-w-display text-mc-primary"
                >
                  No reply yet
                </span>
                <span
                  v-if="rows[vRow.index]?.folder_state === 'snoozed'"
                  class="inline-flex items-center gap-0.5 rounded-[4px] border border-mc-hairline bg-mc-canvas-soft px-1.5 py-0.5 text-[11px] text-mc-ink-mute"
                >
                  <Clock class="h-2.5 w-2.5" />
                  Snoozed
                </span>
                <span
                  v-if="rows[vRow.index]?.claim_holder"
                  class="rounded-[4px] bg-mc-teal-soft px-1.5 py-0.5 text-[11px] mc-w-display text-mc-teal-mid"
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
        class="flex items-center justify-center gap-2 border-t border-mc-hairline py-3 text-[12px] text-mc-ink-mute"
      >
        Couldn't load older mail.
        <button
          type="button"
          class="font-medium text-mc-primary hover:underline"
          data-testid="older-retry"
          @click="store.retryOlderConversations()"
        >
          Try again
        </button>
      </div>
    </div>
  </section>
</template>
