<script setup lang="ts">
import { nextTick, ref, watch } from "vue";
import { callMailApi } from "@/client/api";
import type { ContextEntity } from "@/client/types";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();
const query = ref<string>("");
const results = ref<ContextEntity[]>([]);
const inputRef = ref<HTMLInputElement | null>(null);

async function runSearch(): Promise<void> {
  try {
    results.value = await callMailApi<ContextEntity[]>(
      "search_doctypes",
      { query: query.value, limit: 12 },
      "GET",
    );
  } catch {
    results.value = [];
  }
}

watch(
  () => store.showLinkDialog,
  async (open) => {
    if (open) {
      query.value = "";
      await runSearch();
      await nextTick();
      inputRef.value?.focus();
    }
  },
);

async function pick(entity: ContextEntity): Promise<void> {
  const tid = store.selectedThreadId;
  if (!tid) return;
  store.showLinkDialog = false;
  await store.linkDocType(tid, entity.doctype, entity.name);
}
</script>

<template>
  <div
    v-if="store.showLinkDialog"
    class="fixed inset-0 z-50 flex items-start justify-center bg-mc-primary-deep/40 px-3 pt-16 md:pt-24"
    data-testid="doctype-link-dialog"
    @click.self="store.showLinkDialog = false"
  >
    <div class="w-full max-w-[480px] overflow-hidden rounded-[16px] border border-mc-hairline bg-mc-canvas shadow-mc-2">
      <div class="border-b border-mc-hairline p-4">
        <h2 class="text-[16px] mc-w-display tracking-[-0.015em] text-mc-ink">Link to Frappe DocType</h2>
        <input
          ref="inputRef"
          v-model="query"
          type="text"
          placeholder="Search Note, ToDo, Lead, Customer, Issue, CRM Deal..."
          class="mt-2.5 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2 text-[13.5px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
          data-testid="link-search-input"
          @input="runSearch"
          @keydown.escape.prevent="store.showLinkDialog = false"
        />
      </div>
      <ul class="max-h-[300px] divide-y divide-mc-hairline-subtle overflow-y-auto p-1.5">
        <li
          v-for="item in results"
          :key="`${item.doctype}:${item.name}`"
          class="flex cursor-pointer items-center justify-between rounded-[8px] px-3 py-2.5 transition-colors hover:bg-mc-primary-soft"
          :data-testid="`link-option-${item.doctype}-${item.name}`"
          @click="pick(item)"
        >
          <div>
            <div class="text-[13.5px] mc-w-display text-mc-ink">{{ item.title }}</div>
            <div class="text-[12px] text-mc-ink-mute">{{ item.doctype }} · {{ item.name }}</div>
          </div>
          <span class="text-[12px] mc-w-cap text-mc-primary">Link</span>
        </li>
        <li v-if="results.length === 0" class="px-3.5 py-5 text-center text-[12.5px] text-mc-ink-mute">
          No matching records.
        </li>
      </ul>
    </div>
  </div>
</template>
