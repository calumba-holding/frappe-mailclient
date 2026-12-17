<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();
const assignee = ref<string>("");
const description = ref<string>("");
const priority = ref<"High" | "Medium" | "Low">("Medium");
const dueDate = ref<string>("");
const descRef = ref<HTMLInputElement | null>(null);

const matchingTeammates = computed(() => {
  const q = assignee.value.trim().toLowerCase();
  const list = store.teammates;
  const exactMatch = list.some((u) => u.name.toLowerCase() === q);
  if (!q || exactMatch) return list.slice(0, 6);
  return list
    .filter(
      (u) =>
        u.name.toLowerCase().includes(q) ||
        u.full_name.toLowerCase().includes(q),
    )
    .slice(0, 6);
});

watch(
  () => store.showTodoDialog,
  async (open) => {
    if (open) {
      assignee.value = store.currentUser;
      description.value = "";
      priority.value = "Medium";
      dueDate.value = "";
      await nextTick();
      descRef.value?.focus();
    }
  },
);

async function submit(): Promise<void> {
  const tid = store.selectedThreadId;
  if (!tid || !assignee.value.trim() || !description.value.trim()) return;
  store.showTodoDialog = false;
  await store.createTodo({
    thread_id: tid,
    allocated_to: assignee.value.trim(),
    description: description.value.trim(),
    priority: priority.value,
    ...(dueDate.value ? { due_date: dueDate.value } : {}),
  });
}
</script>

<template>
  <div
    v-if="store.showTodoDialog"
    class="fixed inset-0 z-50 flex items-start justify-center bg-mc-primary-deep/40 px-3 pt-16 md:pt-24"
    data-testid="todo-assign-dialog"
    @click.self="store.showTodoDialog = false"
  >
    <form
      class="w-full max-w-[460px] rounded-[16px] border border-mc-hairline bg-mc-canvas p-5 shadow-mc-2"
      @submit.prevent="submit"
    >
      <h2 class="text-[16px] mc-w-display tracking-[-0.015em] text-mc-ink">Assign collaborative ToDo</h2>
      <p class="mt-1 text-[12.5px] text-mc-ink-mute">
        Creates a native Frappe ToDo and Mail Handoff for a teammate or Agent User.
      </p>

      <div class="mt-4 space-y-3 text-[13px]">
        <div>
          <label class="block text-[12.5px] mc-w-display text-mc-ink" for="mc-todo-desc">Task</label>
          <input
            id="mc-todo-desc"
            ref="descRef"
            v-model="description"
            type="text"
            required
            placeholder="Verify invoice and draft follow-up"
            class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2 text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
            data-testid="todo-description-input"
          />
        </div>
        <div>
          <label class="block text-[12.5px] mc-w-display text-mc-ink" for="mc-todo-user">Assign to (Frappe User)</label>
          <input
            id="mc-todo-user"
            v-model="assignee"
            type="text"
            required
            autocomplete="off"
            class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2 text-mc-ink focus:border-mc-primary focus:outline-none"
            data-testid="todo-assignee-input"
          />
          <div
            v-if="matchingTeammates.length > 0"
            class="mt-2 flex flex-wrap gap-1.5"
            data-testid="todo-teammate-suggestions"
          >
            <button
              v-for="user in matchingTeammates"
              :key="user.name"
              type="button"
              class="rounded-[4px] border px-2 py-0.5 text-[11.5px] transition-colors"
              :class="
                assignee.trim() === user.name
                  ? 'border-mc-primary bg-mc-primary-soft mc-w-display text-mc-primary'
                  : 'border-mc-hairline bg-mc-canvas-soft text-mc-ink-mute hover:border-mc-hairline-dark hover:text-mc-ink'
              "
              @click="assignee = user.name"
            >
              {{ user.full_name !== user.name ? `${user.full_name} (${user.name})` : user.name }}
            </button>
          </div>
        </div>
        <div class="grid grid-cols-2 gap-2.5">
          <div>
            <label class="block text-[12.5px] mc-w-display text-mc-ink" for="mc-todo-prio">Priority</label>
            <select
              id="mc-todo-prio"
              v-model="priority"
              class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2 text-mc-ink focus:border-mc-primary focus:outline-none"
              data-testid="todo-priority-select"
            >
              <option value="High">High</option>
              <option value="Medium">Medium</option>
              <option value="Low">Low</option>
            </select>
          </div>
          <div>
            <label class="block text-[12.5px] mc-w-display text-mc-ink" for="mc-todo-date">Due date</label>
            <input
              id="mc-todo-date"
              v-model="dueDate"
              type="date"
              class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2 text-mc-ink focus:border-mc-primary focus:outline-none"
            />
          </div>
        </div>
      </div>

      <div class="mt-5 flex justify-end gap-2">
        <button
          type="button"
          class="rounded-[8px] border border-mc-hairline-dark bg-mc-canvas px-3.5 py-2 text-[12.5px] mc-w-cap leading-none text-mc-ink hover:bg-mc-canvas-soft"
          @click="store.showTodoDialog = false"
        >
          Cancel
        </button>
        <button
          type="submit"
          class="rounded-[8px] bg-mc-primary px-4 py-2 text-[12.5px] mc-w-strong leading-none text-white hover:bg-mc-primary-deep"
          data-testid="todo-submit-button"
        >
          Assign ToDo
        </button>
      </div>
    </form>
  </div>
</template>
