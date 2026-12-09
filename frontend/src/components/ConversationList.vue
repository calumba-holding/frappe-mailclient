<script setup lang="ts">
import { computed, ref } from "vue";
import { useVirtualizer } from "@tanstack/vue-virtual";
import { Clock, PanelBottom, Pin, Search, SquareStack, Star } from "lucide-vue-next";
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
const isWideLayout = computed(() => store.settings.readerLayout !== "right");
const isCompactRow = computed(() => isWideLayout.value && store.settings.compactListRows);

const virtualizer = useVirtualizer(
  computed(() => ({
    count: rows.value.length,
    getScrollElement: () => listContainerRef.value,
    estimateSize: () => (isCompactRow.value ? 44 : 96),
    overscan: 8,
  })),
);

function measureRow(el: unknown): void {
  if (el instanceof Element) {
    virtualizer.value.measureElement(el);
  }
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
      class="border-b border-[#e5e5e0] px-3 py-2"
      :class="isWideLayout ? 'flex flex-wrap items-center justify-between gap-2.5' : ''"
    >
      <div
        v-if="store.activeFolder === 'inbox'"
        class="flex items-center gap-1"
        :class="isWideLayout ? '' : 'order-2 mt-2'"
        role="tablist"
        aria-label="Split inbox categories"
      >
        <button
          v-for="split in splits"
          :key="split.id"
          type="button"
          role="tab"
          :aria-selected="store.activeSplit === split.id"
          class="rounded px-2 py-0.5 text-[11.5px] transition-colors"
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
      </div>

      <div class="flex items-center gap-2" :class="isWideLayout ? 'min-w-[260px] flex-1 max-w-md justify-end' : 'w-full'">
        <div class="relative flex flex-1 items-center">
          <Search class="pointer-events-none absolute left-2.5 h-3.5 w-3.5 text-[#7a7a74]" />
          <input
            ref="searchInputRef"
            v-model="store.searchQuery"
            type="search"
            placeholder="Search mail (/)"
            class="w-full rounded-md border border-[#e5e5e0] bg-[#f8f8f6] py-1 pl-8 pr-2.5 text-[12.5px] text-[#141413] placeholder:text-[#7a7a74] focus:border-[#1d4ed8] focus:bg-white focus:outline-none"
            data-testid="search-input"
          />
        </div>

        <div
          v-if="isWideLayout"
          class="inline-flex shrink-0 items-center rounded-md border border-[#e5e5e0] bg-[#f8f8f6] p-0.5"
          aria-label="Quick reading pane toggle"
        >
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] transition-colors"
            :class="
              store.settings.readerLayout === 'bottom'
                ? 'bg-white font-medium text-[#141413] shadow-[0_1px_1px_rgba(0,0,0,0.06)]'
                : 'text-[#5c5c57] hover:text-[#141413]'
            "
            title="Reading pane at bottom (v)"
            data-testid="quick-layout-bottom"
            @click="store.updateSettings({ readerLayout: 'bottom' })"
          >
            <PanelBottom class="h-3 w-3" />
            <span>Bottom</span>
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] transition-colors"
            :class="
              store.settings.readerLayout === 'modal'
                ? 'bg-white font-medium text-[#141413] shadow-[0_1px_1px_rgba(0,0,0,0.06)]'
                : 'text-[#5c5c57] hover:text-[#141413]'
            "
            title="Open conversations as modal (v)"
            data-testid="quick-layout-modal"
            @click="store.updateSettings({ readerLayout: 'modal' })"
          >
            <SquareStack class="h-3 w-3" />
            <span>Modal</span>
          </button>
        </div>
      </div>
    </div>

    <div
      v-if="rows.length === 0"
      class="flex flex-1 flex-col items-center justify-center px-6 text-center text-[#5c5c57]"
      data-testid="empty-list"
    >
      <p class="text-[13px] font-medium text-[#141413]">No mail in this view</p>
      <p class="mt-1 text-[12px]">Press <kbd class="mc-key">c</kbd> to compose or switch folders.</p>
    </div>

    <div v-else ref="listContainerRef" class="flex-1 overflow-y-auto">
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
          <button
            v-if="rows[vRow.index] && isCompactRow"
            type="button"
            class="flex h-[44px] w-full items-center gap-3 border-b border-[#efefe9] px-3.5 text-left transition-colors"
            :class="
              store.selectedThreadId === rows[vRow.index]?.thread_id
                ? 'bg-[#eff6ff] border-l-2 border-l-[#1d4ed8]'
                : 'hover:bg-[#f9f9f7]'
            "
            :data-testid="`thread-row-${rows[vRow.index]?.thread_id}`"
            @click="store.openThread(rows[vRow.index]!.thread_id)"
          >
            <div class="flex w-[210px] shrink-0 items-center gap-1.5">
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

            <div class="flex w-[86px] shrink-0 items-center justify-end gap-1 text-[11px] tabular-nums text-[#7a7a74]">
              <Pin v-if="rows[vRow.index]?.pinned" class="h-3 w-3 text-[#1d4ed8]" />
              <Star v-if="rows[vRow.index]?.starred" class="h-3 w-3 fill-[#b45309] text-[#b45309]" />
              <span>{{ formatShortDate(rows[vRow.index]?.last_message_at || "") }}</span>
            </div>
          </button>

          <button
            v-else-if="rows[vRow.index]"
            type="button"
            class="flex w-full flex-col border-b border-[#efefe9] px-3.5 py-2.5 text-left transition-colors"
            :class="
              store.selectedThreadId === rows[vRow.index]?.thread_id
                ? 'bg-[#eff6ff] border-l-2 border-l-[#1d4ed8]'
                : 'hover:bg-[#f9f9f7]'
            "
            :data-testid="`thread-row-${rows[vRow.index]?.thread_id}`"
            @click="store.openThread(rows[vRow.index]!.thread_id)"
          >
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
          </button>
        </div>
      </div>
    </div>
  </section>
</template>
