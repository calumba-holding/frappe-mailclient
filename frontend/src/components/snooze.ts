import { computed, ref, shallowRef } from "vue";
import * as chrono from "chrono-node";

export function useSnoozeTime(now = () => new Date()) {
  const raw = ref("");
  const parsedDate = shallowRef<Date | null>(null);
  const text = computed({
    get: () => raw.value,
    set(value: string) {
      // Reopening with unchanged text must still resolve "tomorrow" against the new day.
      raw.value = value;
      const reference = now();
      const date = chrono.parseDate(value.trim(), reference, { forwardDate: true });
      date?.setMilliseconds(0);
      parsedDate.value = date && date > reference ? date : null;
    },
  });

  function reset() {
    text.value = "tomorrow 9am";
  }

  function confirmTime() {
    const date = parsedDate.value;
    // Never silently move a stale preview to a different time on submit.
    if (!date || date <= now()) {
      parsedDate.value = null;
      return null;
    }
    return date.toISOString().slice(0, 19).replace("T", " ");
  }

  return { text, parsedDate, reset, confirmTime };
}
