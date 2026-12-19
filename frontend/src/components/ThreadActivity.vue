<script setup lang="ts">
import { computed } from "vue";
import { Eye, MessageCircleMore } from "lucide-vue-next";
import { useMailStore } from "@/stores/mail";

const props = defineProps<{ threadId: string }>();
const store = useMailStore();

const activity = computed(() => {
  const typing = new Set(store.typingByThread[props.threadId]);
  const viewers = new Set(store.presenceByThread[props.threadId]);
  typing.delete(store.currentUser);
  viewers.delete(store.currentUser);
  for (const user of typing) viewers.delete(user);

  function describe(users: Set<string>, action: string): string {
    if (!users.size) return "";
    const names = [...users].map((id) => store.teammates.find((person) => person.name === id)?.full_name || id);
    return `${names.join(", ")} ${names.length === 1 ? "is" : "are"} ${action}`;
  }
  return {
    typing: typing.size > 0,
    text: [describe(typing, "typing…"), describe(viewers, "viewing")].filter(Boolean).join(" · "),
  };
});
</script>

<template>
  <span
    role="status"
    aria-atomic="true"
    data-testid="thread-activity"
    class="flex min-w-0 items-center gap-1.5 text-[12px] empty:hidden"
    :title="activity.text"
  >
    <template v-if="activity.text">
      <MessageCircleMore v-if="activity.typing" class="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      <Eye v-else class="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      <span class="truncate">{{ activity.text }}</span>
    </template>
  </span>
</template>
