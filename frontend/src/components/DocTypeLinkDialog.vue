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
    class="fixed inset-0 z-50 flex items-start justify-center bg-black/25 px-3 pt-16 md:pt-24"
    data-testid="doctype-link-dialog"
    @click.self="store.showLinkDialog = false"
  >
    <div class="w-full max-w-[460px] overflow-hidden rounded-lg border border-[#d6d6d0] bg-white shadow-2xl">
      <div class="border-b border-[#e5e5e0] p-3.5">
        <h2 class="text-[13.5px] font-semibold text-[#141413]">Link to Frappe DocType</h2>
        <input
          ref="inputRef"
          v-model="query"
          type="text"
          placeholder="Search Note, ToDo, Lead, Customer, Issue, CRM Deal..."
          class="mt-2 w-full rounded-md border border-[#d6d6d0] px-2.5 py-1.5 text-[13px] focus:border-[#1d4ed8] focus:outline-none"
          data-testid="link-search-input"
          @input="runSearch"
          @keydown.escape.prevent="store.showLinkDialog = false"
        />
      </div>
      <ul class="max-h-[280px] divide-y divide-[#f2f2ee] overflow-y-auto">
        <li
          v-for="item in results"
          :key="`${item.doctype}:${item.name}`"
          class="flex cursor-pointer items-center justify-between px-3.5 py-2 hover:bg-[#eff6ff]"
          :data-testid="`link-option-${item.doctype}-${item.name}`"
          @click="pick(item)"
        >
          <div>
            <div class="text-[13px] font-medium text-[#141413]">{{ item.title }}</div>
            <div class="text-[11.5px] text-[#7a7a74]">{{ item.doctype }} · {{ item.name }}</div>
          </div>
          <span class="text-[11.5px] font-medium text-[#1d4ed8]">Link</span>
        </li>
        <li v-if="results.length === 0" class="px-3.5 py-4 text-center text-[12px] text-[#7a7a74]">
          No matching records.
        </li>
      </ul>
    </div>
  </div>
</template>
