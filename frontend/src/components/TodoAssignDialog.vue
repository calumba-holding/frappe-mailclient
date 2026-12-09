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
    class="fixed inset-0 z-50 flex items-start justify-center bg-black/25 px-3 pt-16 md:pt-24"
    data-testid="todo-assign-dialog"
    @click.self="store.showTodoDialog = false"
  >
    <form
      class="w-full max-w-[440px] rounded-lg border border-[#d6d6d0] bg-white p-4 shadow-2xl"
      @submit.prevent="submit"
    >
      <h2 class="text-[14px] font-semibold text-[#141413]">Assign collaborative ToDo</h2>
      <p class="mt-0.5 text-[12px] text-[#5c5c57]">
        Creates a native Frappe ToDo and Mail Handoff for a teammate or Agent User.
      </p>

      <div class="mt-3 space-y-2.5 text-[12.5px]">
        <div>
          <label class="block text-[#5c5c57]" for="mc-todo-desc">Task</label>
          <input
            id="mc-todo-desc"
            ref="descRef"
            v-model="description"
            type="text"
            required
            placeholder="Verify invoice and draft follow-up"
            class="mt-1 w-full rounded border border-[#d6d6d0] px-2.5 py-1.5 focus:border-[#1d4ed8] focus:outline-none"
            data-testid="todo-description-input"
          />
        </div>
        <div>
          <label class="block text-[#5c5c57]" for="mc-todo-user">Assign to (Frappe User)</label>
          <input
            id="mc-todo-user"
            v-model="assignee"
            type="text"
            required
            autocomplete="off"
            class="mt-1 w-full rounded border border-[#d6d6d0] px-2.5 py-1.5 focus:border-[#1d4ed8] focus:outline-none"
            data-testid="todo-assignee-input"
          />
          <div
            v-if="matchingTeammates.length > 0"
            class="mt-1.5 flex flex-wrap gap-1"
            data-testid="todo-teammate-suggestions"
          >
            <button
              v-for="user in matchingTeammates"
              :key="user.name"
              type="button"
              class="rounded border px-2 py-0.5 text-[11px] transition-colors"
              :class="
                assignee.trim() === user.name
                  ? 'border-[#1d4ed8] bg-[#eff6ff] font-medium text-[#1d4ed8]'
                  : 'border-[#e5e5e0] bg-[#f6f6f3] text-[#444440] hover:border-[#cfcfc8] hover:text-[#141413]'
              "
              @click="assignee = user.name"
            >
              {{ user.full_name !== user.name ? `${user.full_name} (${user.name})` : user.name }}
            </button>
          </div>
        </div>
        <div class="grid grid-cols-2 gap-2">
          <div>
            <label class="block text-[#5c5c57]" for="mc-todo-prio">Priority</label>
            <select
              id="mc-todo-prio"
              v-model="priority"
              class="mt-1 w-full rounded border border-[#d6d6d0] bg-white px-2.5 py-1.5"
              data-testid="todo-priority-select"
            >
              <option value="High">High</option>
              <option value="Medium">Medium</option>
              <option value="Low">Low</option>
            </select>
          </div>
          <div>
            <label class="block text-[#5c5c57]" for="mc-todo-date">Due date</label>
            <input
              id="mc-todo-date"
              v-model="dueDate"
              type="date"
              class="mt-1 w-full rounded border border-[#d6d6d0] px-2.5 py-1.5"
            />
          </div>
        </div>
      </div>

      <div class="mt-4 flex justify-end gap-2">
        <button
          type="button"
          class="rounded border border-[#d6d6d0] px-3 py-1.5 text-[12px]"
          @click="store.showTodoDialog = false"
        >
          Cancel
        </button>
        <button
          type="submit"
          class="rounded bg-[#141413] px-3 py-1.5 text-[12px] font-medium text-white"
          data-testid="todo-submit-button"
        >
          Assign ToDo
        </button>
      </div>
    </form>
  </div>
</template>
