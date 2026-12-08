<script setup lang="ts">
import { computed, ref } from "vue";
import { useVirtualizer } from "@tanstack/vue-virtual";
import { Clock, Pin, Search, Star } from "lucide-vue-next";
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

const virtualizer = useVirtualizer(
  computed(() => ({
    count: rows.value.length,
    getScrollElement: () => listContainerRef.value,
    estimateSize: () => 96,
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
    class="flex h-full w-[360px] shrink-0 flex-col border-r border-[#e5e5e0] bg-white"
    data-testid="conversation-list"
  >
    <div class="border-b border-[#e5e5e0] px-3 py-2.5">
      <div class="relative flex items-center">
        <Search class="pointer-events-none absolute left-2.5 h-3.5 w-3.5 text-[#7a7a74]" />
        <input
          ref="searchInputRef"
          v-model="store.searchQuery"
          type="search"
          placeholder="Search mail (/)"
          class="w-full rounded-md border border-[#e5e5e0] bg-[#f8f8f6] py-1.5 pl-8 pr-2.5 text-[12.5px] text-[#141413] placeholder:text-[#7a7a74] focus:border-[#1d4ed8] focus:bg-white focus:outline-none"
          data-testid="search-input"
        />
      </div>

      <div
        v-if="store.activeFolder === 'inbox'"
        class="mt-2 flex items-center gap-1"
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
          :key="rows[vRow.index]?.thread_id ?? vRow.index"
          :ref="measureRow"
          :data-index="vRow.index"
          class="absolute left-0 top-0 w-full"
          :style="{ transform: `translateY(${vRow.start}px)` }"
        >
          <button
            v-if="rows[vRow.index]"
            type="button"
            class="flex w-full flex-col border-b border-[#efefe9] px-3.5 py-2.5 text-left transition-colors"
            :class="
              store.selectedThreadId === rows[vRow.index]?.thread_id
                ? 'bg-[#eff6ff] border-l-2 border-l-[#1d4ed8]'
                : 'hover:bg-[#f9f9f7]'
            "
            :data-testid="`thread-row-${rows[vRow.index]?.thread_id}`"
            @click="store.selectThread(rows[vRow.index]!.thread_id)"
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
                class="rounded bg-[#f0fdf4] px-1.5 py-0.5 text-[10.5px] text-[#15803d]"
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
