<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import * as chrono from "chrono-node";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();
const text = ref<string>("tomorrow 9am");
const inputRef = ref<HTMLInputElement | null>(null);

const parsedDate = computed<Date | null>(() => {
  const cleaned = text.value.trim();
  if (!cleaned) return null;
  return chrono.parseDate(cleaned, new Date(), { forwardDate: true });
});

function formatSqlDatetime(dt: Date): string {
  return dt.toISOString().slice(0, 19).replace("T", " ");
}

watch(
  () => store.showSnoozeDialog,
  async (open) => {
    if (open) {
      text.value = "tomorrow 9am";
      await nextTick();
      inputRef.value?.focus();
      inputRef.value?.select();
    }
  },
);

async function confirm(): Promise<void> {
  const hasTarget = Boolean(store.selectedThreadId) || store.selectedThreadIds.length > 0;
  const target = parsedDate.value;
  if (!hasTarget || !target) return;
  const formatted = formatSqlDatetime(target);
  store.showSnoozeDialog = false;
  if (store.snoozeMode === "reply_reminder") {
    await store.runBulkTriage("set_reply_reminder", { reply_reminder_at: formatted });
  } else {
    await store.runBulkTriage("snooze", { snooze_until: formatted });
  }
}
</script>

<template>
  <div
    v-if="store.showSnoozeDialog"
    class="fixed inset-0 z-50 flex items-start justify-center bg-mc-primary-deep/40 px-3 pt-20 md:pt-28"
    data-testid="snooze-dialog"
    @click.self="store.showSnoozeDialog = false"
  >
    <form
      class="w-full max-w-[440px] rounded-[16px] border border-mc-hairline bg-mc-canvas p-5 shadow-mc-2"
      @submit.prevent="confirm"
    >
      <h2 class="text-[16px] mc-w-display tracking-[-0.015em] text-mc-ink">
        {{
          store.snoozeMode === "reply_reminder"
            ? store.selectedThreadIds.length > 1
              ? `Set Reply Reminder (${store.selectedThreadIds.length} conversations)`
              : "Set Reply Reminder"
            : store.selectedThreadIds.length > 1
              ? `Snooze ${store.selectedThreadIds.length} conversations`
              : "Snooze conversation"
        }}
      </h2>
      <p class="mt-1 text-[12.5px] text-mc-ink-mute">
        Type a natural time such as "tomorrow 9am", "in 2 hours", or "next monday 8:30".
      </p>
      <input
        ref="inputRef"
        v-model="text"
        type="text"
        class="mt-3.5 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2 text-[13.5px] text-mc-ink focus:border-mc-primary focus:outline-none"
        data-testid="snooze-input"
        @keydown.escape.prevent="store.showSnoozeDialog = false"
      />
      <div class="mt-2 text-[12.5px]" data-testid="snooze-preview">
        <span v-if="parsedDate" class="mc-w-display text-mc-teal-mid">
          Scheduled for {{ parsedDate.toLocaleString() }}
        </span>
        <span v-else class="text-mc-ink-mute">Enter a recognizable date or time.</span>
      </div>
      <div class="mt-5 flex justify-end gap-2">
        <button
          type="button"
          class="rounded-[8px] border border-mc-hairline-dark bg-mc-canvas px-3.5 py-2 text-[12.5px] mc-w-cap leading-none text-mc-ink hover:bg-mc-canvas-soft"
          @click="store.showSnoozeDialog = false"
        >
          Cancel
        </button>
        <button
          type="submit"
          :disabled="!parsedDate"
          class="rounded-[8px] bg-mc-primary px-4 py-2 text-[12.5px] mc-w-strong leading-none text-white hover:bg-mc-primary-deep disabled:opacity-40"
          data-testid="snooze-confirm"
        >
          Confirm
        </button>
      </div>
    </form>
  </div>
</template>
