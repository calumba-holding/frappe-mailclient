<script setup lang="ts">
import DOMPurify from "dompurify";
import { CheckCircle2, Circle, ExternalLink, Link2, Plus, Zap } from "lucide-vue-next";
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
  if (!store.isDesktop) return;
  event.preventDefault();
  void platform.openExternal(route);
}
</script>

<template>
  <aside
    v-if="store.activeConversation"
    class="flex flex-col bg-[#fafaf8] overflow-y-auto"
    :class="
      store.isMobileViewport
        ? 'w-full'
        : 'h-full w-[300px] shrink-0 border-l border-[#e5e5e0]'
    "
    data-testid="context-lens-rail"
  >
    <section class="border-b border-[#e5e5e0] p-3.5">
      <div class="flex items-center justify-between">
        <h2 class="text-[12px] font-semibold text-[#141413]">Linked Frappe DocTypes</h2>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11.5px] font-medium text-[#1d4ed8] hover:bg-[#eff6ff]"
          data-testid="context-link-button"
          @click="store.showLinkDialog = true"
        >
          <Plus class="h-3 w-3" /> Link
        </button>
      </div>

      <div
        v-if="store.activeConversation.context_lens.linked_entities.length === 0"
        class="mt-2 text-[12px] text-[#7a7a74]"
      >
        <template v-if="store.isMobileViewport">
          Not linked yet. Tap + Link to add to a DocType Activity Log.
        </template>
        <template v-else>
          Not linked yet. Press <kbd class="mc-key">l</kbd> to add to a DocType Activity Log.
        </template>
      </div>

      <div v-else class="mt-2 space-y-1.5">
        <div
          v-for="entity in store.activeConversation.context_lens.linked_entities"
          :key="`${entity.doctype}:${entity.name}`"
          class="rounded-md border border-[#e5e5e0] bg-white px-2.5 py-2"
          :data-testid="`linked-entity-${entity.doctype}-${entity.name}`"
        >
          <div class="flex items-center justify-between gap-2">
            <span class="text-[11px] font-medium text-[#5c5c57]">{{ entity.doctype }}</span>
            <a
              :href="platform.resolveUrl(entity.desk_route)"
              target="_blank"
              rel="noopener"
              class="inline-flex items-center gap-0.5 text-[11px] text-[#1d4ed8] hover:underline"
              @click="openDeskRoute($event, entity.desk_route)"
            >
              Desk <ExternalLink class="h-3 w-3" />
            </a>
          </div>
          <div class="mt-0.5 truncate text-[12.5px] font-medium text-[#141413]">
            {{ entity.title }}
          </div>
          <div v-if="entity.status" class="mt-0.5 text-[11px] text-[#5c5c57]">
            {{ entity.status }}
          </div>
        </div>
      </div>

      <div
        v-if="store.activeConversation.context_lens.suggested_entities.length > 0"
        class="mt-3 border-t border-[#efefe9] pt-2.5"
      >
        <div class="text-[11px] font-medium text-[#5c5c57]">Suggested from Contacts</div>
        <button
          v-for="sug in store.activeConversation.context_lens.suggested_entities"
          :key="`sug:${sug.doctype}:${sug.name}`"
          type="button"
          class="mt-1.5 flex w-full items-center justify-between rounded border border-dashed border-[#d6d6d0] bg-white px-2 py-1.5 text-left text-[12px] hover:border-[#1d4ed8]"
          @click="
            store.linkDocType(
              store.activeConversation.thread.thread_id,
              sug.doctype,
              sug.name,
            )
          "
        >
          <span class="truncate">{{ sug.doctype }}: {{ sug.title }}</span>
          <Link2 class="h-3 w-3 shrink-0 text-[#1d4ed8]" />
        </button>
      </div>
    </section>

    <section v-if="store.activeVerbs.length > 0" class="border-b border-[#e5e5e0] p-3.5">
      <div class="flex items-center gap-1.5 text-[12px] font-semibold text-[#141413]">
        <Zap class="h-3.5 w-3.5 text-[#1d4ed8]" />
        <span>DocType actions</span>
      </div>
      <div class="mt-2 space-y-1">
        <button
          v-for="verb in store.activeVerbs"
          :key="`${verb.doctype}:${verb.docname}:${verb.verb}`"
          type="button"
          class="w-full rounded border border-[#e5e5e0] bg-white px-2.5 py-1.5 text-left text-[12px] text-[#141413] hover:border-[#1d4ed8]"
          :data-testid="`verb-${verb.verb}`"
          @click="store.executeVerb(store.activeConversation.thread.thread_id, verb)"
        >
          {{ verb.label }}
        </button>
      </div>
    </section>

    <section class="p-3.5">
      <div class="flex items-center justify-between">
        <h2 class="text-[12px] font-semibold text-[#141413]">Assigned ToDos</h2>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11.5px] font-medium text-[#1d4ed8] hover:bg-[#eff6ff]"
          data-testid="context-todo-button"
          @click="store.showTodoDialog = true"
        >
          <Plus class="h-3 w-3" /> Assign
        </button>
      </div>

      <div
        v-if="store.activeConversation.todos.length === 0"
        class="mt-2 text-[12px] text-[#7a7a74]"
      >
        <template v-if="store.isMobileViewport">
          No tasks on this thread. Tap + Assign to add a teammate or agent.
        </template>
        <template v-else>
          No tasks on this thread. Press <kbd class="mc-key">t</kbd> to assign a teammate or agent.
        </template>
      </div>

      <div v-else class="mt-2 space-y-1.5">
        <div
          v-for="todo in store.activeConversation.todos"
          :key="todo.name"
          class="flex items-start gap-2 rounded-md border border-[#e5e5e0] bg-white px-2.5 py-2"
          :data-testid="`thread-todo-${todo.name}`"
        >
          <button
            type="button"
            class="mt-0.5 shrink-0 text-[#5c5c57] hover:text-[#15803d]"
            @click="store.updateTodoStatus(todo.name, todo.status === 'Closed' ? 'Open' : 'Closed')"
          >
            <CheckCircle2 v-if="todo.status === 'Closed'" class="h-3.5 w-3.5 text-[#15803d]" />
            <Circle v-else class="h-3.5 w-3.5" />
          </button>
          <div class="min-w-0 flex-1">
            <div
              class="text-[12px]"
              :class="todo.status === 'Closed' ? 'line-through text-[#7a7a74]' : 'text-[#141413]'"
              v-html="sanitizeTodoHtml(todo.description)"
            />
            <div class="mt-0.5 text-[11px] text-[#7a7a74]">
              {{ todo.allocated_to }} · {{ todo.priority }} · {{ todo.handoff_status }}
            </div>
          </div>
        </div>
      </div>
    </section>
  </aside>
</template>
