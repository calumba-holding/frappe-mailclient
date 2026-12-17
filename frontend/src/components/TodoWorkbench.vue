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
    class="flex h-full flex-col bg-mc-canvas"
    :class="
      !store.isMobileViewport && store.settings.readerLayout === 'right'
        ? 'w-[420px] shrink-0 border-r border-mc-hairline'
        : 'w-full min-h-0 flex-1'
    "
    data-testid="todo-workbench"
  >
    <div class="border-b border-mc-hairline px-5 py-3.5">
      <h2 class="text-[16px] mc-w-display tracking-[-0.015em] text-mc-ink">Collaborative ToDos</h2>
      <p class="mt-0.5 text-[12.5px] text-mc-ink-mute">
        Synced with native Frappe ToDo and WebMCP-to-MCP agent handoffs.
      </p>
    </div>

    <div
      v-if="store.visibleTodos.length === 0"
      class="flex flex-1 items-center justify-center px-6 text-center text-[13.5px] text-mc-ink-mute"
    >
      No collaborative ToDos assigned yet. Press <kbd class="mc-key">t</kbd> on a thread to assign one.
    </div>

    <div v-else class="flex-1 divide-y divide-mc-hairline-subtle overflow-y-auto">
      <div
        v-for="todo in store.visibleTodos"
        :key="todo.name"
        class="flex cursor-pointer items-start gap-3 px-5 py-3.5 transition-colors hover:bg-mc-canvas-soft"
        :data-testid="`todo-item-${todo.name}`"
        @click="todo.thread_id && store.openThread(todo.thread_id)"
      >
        <button
          type="button"
          class="mt-0.5 shrink-0 text-mc-ink-mute hover:text-mc-teal-deep"
          :aria-label="todo.status === 'Closed' ? 'Reopen ToDo' : 'Close ToDo'"
          :data-testid="`toggle-todo-${todo.name}`"
          @click.stop="store.updateTodoStatus(todo.name, todo.status === 'Closed' ? 'Open' : 'Closed')"
        >
          <CheckCircle2 v-if="todo.status === 'Closed'" class="h-4 w-4 text-mc-teal-mid" />
          <Circle v-else class="h-4 w-4" />
        </button>

        <div class="min-w-0 flex-1">
          <div class="flex items-center justify-between gap-2">
            <span
              class="text-[13.5px] mc-w-display"
              :class="todo.status === 'Closed' ? 'line-through text-mc-ink-faint' : 'text-mc-ink'"
              v-html="sanitizeTodoHtml(todo.description)"
            />
            <span
              class="shrink-0 rounded-[4px] px-1.5 py-0.5 text-[11px] mc-w-display"
              :class="
                todo.priority === 'High'
                  ? 'bg-mc-danger-soft text-mc-danger'
                  : 'border border-mc-hairline bg-mc-canvas-soft text-mc-ink-mute'
              "
            >
              {{ todo.priority }}
            </span>
          </div>

          <div class="mt-1 flex flex-wrap items-center gap-2 text-[12px] text-mc-ink-mute">
            <span>Assigned to {{ todo.allocated_to }}</span>
            <span>·</span>
            <span>Handoff: {{ todo.handoff_status }}</span>
            <a
              v-if="todo.desk_route"
              :href="platform.resolveUrl(todo.desk_route)"
              target="_blank"
              rel="noopener"
              class="inline-flex items-center gap-0.5 text-mc-ink underline decoration-mc-hairline-dark underline-offset-2 hover:text-mc-primary"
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
