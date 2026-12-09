<script setup lang="ts">
import DOMPurify from "dompurify";
import { CheckCircle2, Circle, ExternalLink } from "lucide-vue-next";
import { getPlatform } from "@/platform";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();
const platform = getPlatform();

function sanitizeTodoHtml(raw: string): string {
  return DOMPurify.sanitize(raw, {
    ALLOWED_TAGS: ["b", "strong", "i", "em", "code", "br", "span", "p"],
    ALLOWED_ATTR: [],
  });
}

function openDeskRoute(event: MouseEvent, route: string): void {
  event.stopPropagation();
  if (!store.isDesktop) return;
  event.preventDefault();
  void platform.openExternal(route);
}
</script>

<template>
  <section
    class="flex h-full flex-col bg-white"
    :class="
      !store.isMobileViewport && store.settings.readerLayout === 'right'
        ? 'w-[420px] shrink-0 border-r border-[#e5e5e0]'
        : 'w-full min-h-0 flex-1'
    "
    data-testid="todo-workbench"
  >
    <div class="border-b border-[#e5e5e0] px-4 py-3">
      <h2 class="text-[14px] font-semibold text-[#141413]">Collaborative ToDos</h2>
      <p class="text-[12px] text-[#5c5c57]">
        Synced with native Frappe ToDo and WebMCP-to-MCP agent handoffs.
      </p>
    </div>

    <div
      v-if="store.visibleTodos.length === 0"
      class="flex flex-1 items-center justify-center px-6 text-center text-[#5c5c57]"
    >
      No collaborative ToDos assigned yet. Press <kbd class="mc-key">t</kbd> on a thread to assign one.
    </div>

    <div v-else class="flex-1 divide-y divide-[#efefe9] overflow-y-auto">
      <div
        v-for="todo in store.visibleTodos"
        :key="todo.name"
        class="flex items-start gap-2.5 px-4 py-3 hover:bg-[#fafaf8]"
        :data-testid="`todo-item-${todo.name}`"
        @click="todo.thread_id && store.openThread(todo.thread_id)"
      >
        <button
          type="button"
          class="mt-0.5 shrink-0 text-[#5c5c57] hover:text-[#15803d]"
          :aria-label="todo.status === 'Closed' ? 'Reopen ToDo' : 'Close ToDo'"
          :data-testid="`toggle-todo-${todo.name}`"
          @click.stop="store.updateTodoStatus(todo.name, todo.status === 'Closed' ? 'Open' : 'Closed')"
        >
          <CheckCircle2 v-if="todo.status === 'Closed'" class="h-4 w-4 text-[#15803d]" />
          <Circle v-else class="h-4 w-4" />
        </button>

        <div class="min-w-0 flex-1">
          <div class="flex items-center justify-between gap-2">
            <span
              class="text-[13px] font-medium"
              :class="todo.status === 'Closed' ? 'line-through text-[#7a7a74]' : 'text-[#141413]'"
              v-html="sanitizeTodoHtml(todo.description)"
            />
            <span
              class="shrink-0 rounded px-1.5 py-0.5 text-[10.5px] font-medium"
              :class="
                todo.priority === 'High'
                  ? 'bg-[#fef2f2] text-[#b91c1c]'
                  : 'bg-[#f0f0ec] text-[#5c5c57]'
              "
            >
              {{ todo.priority }}
            </span>
          </div>

          <div class="mt-1 flex flex-wrap items-center gap-2 text-[11.5px] text-[#5c5c57]">
            <span>Assigned to {{ todo.allocated_to }}</span>
            <span>·</span>
            <span>Handoff: {{ todo.handoff_status }}</span>
            <a
              v-if="todo.desk_route"
              :href="platform.resolveUrl(todo.desk_route)"
              target="_blank"
              rel="noopener"
              class="inline-flex items-center gap-0.5 text-[#1d4ed8] hover:underline"
              @click="openDeskRoute($event, todo.desk_route)"
            >
              Desk <ExternalLink class="h-3 w-3" />
            </a>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>
