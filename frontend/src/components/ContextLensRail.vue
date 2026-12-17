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
    class="flex flex-col overflow-y-auto bg-mc-canvas-soft"
    :class="
      store.isMobileViewport
        ? 'w-full'
        : 'h-full w-[304px] shrink-0 border-l border-mc-hairline'
    "
    data-testid="context-lens-rail"
  >
    <section class="border-b border-mc-hairline p-4">
      <div class="flex items-center justify-between">
        <h2 class="text-[13px] mc-w-display tracking-[-0.01em] text-mc-ink">Linked Frappe DocTypes</h2>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded-[8px] px-2 py-1 text-[12px] mc-w-cap text-mc-primary hover:bg-mc-primary-soft"
          data-testid="context-link-button"
          @click="store.showLinkDialog = true"
        >
          <Plus class="h-3 w-3" /> Link
        </button>
      </div>

      <div
        v-if="store.activeConversation.context_lens.linked_entities.length === 0"
        class="mt-2.5 text-[12.5px] text-mc-ink-mute"
      >
        <template v-if="store.isMobileViewport">
          Not linked yet. Tap + Link to add to a DocType Activity Log.
        </template>
        <template v-else>
          Not linked yet. Press <kbd class="mc-key">l</kbd> to add to a DocType Activity Log.
        </template>
      </div>

      <div v-else class="mt-2.5 space-y-2">
        <div
          v-for="entity in store.activeConversation.context_lens.linked_entities"
          :key="`${entity.doctype}:${entity.name}`"
          class="rounded-[12px] border border-mc-hairline bg-mc-canvas px-3 py-2.5 transition-shadow hover:shadow-mc-1"
          :data-testid="`linked-entity-${entity.doctype}-${entity.name}`"
        >
          <div class="flex items-center justify-between gap-2">
            <span class="text-[11.5px] mc-w-display text-mc-ink-mute">{{ entity.doctype }}</span>
            <a
              :href="platform.resolveUrl(entity.desk_route)"
              target="_blank"
              rel="noopener"
              class="inline-flex items-center gap-0.5 text-[11.5px] text-mc-ink underline decoration-mc-hairline-dark underline-offset-2 hover:text-mc-primary"
              @click="openDeskRoute($event, entity.desk_route)"
            >
              Desk <ExternalLink class="h-3 w-3" />
            </a>
          </div>
          <div class="mt-0.5 truncate text-[13px] mc-w-display text-mc-ink">
            {{ entity.title }}
          </div>
          <div v-if="entity.status" class="mt-0.5 text-[11.5px] text-mc-ink-mute">
            {{ entity.status }}
          </div>
        </div>
      </div>

      <div
        v-if="store.activeConversation.context_lens.suggested_entities.length > 0"
        class="mt-3.5 border-t border-mc-hairline-subtle pt-3"
      >
        <div class="text-[11.5px] mc-w-display text-mc-ink-mute">Suggested from Contacts</div>
        <button
          v-for="sug in store.activeConversation.context_lens.suggested_entities"
          :key="`sug:${sug.doctype}:${sug.name}`"
          type="button"
          class="mt-1.5 flex w-full items-center justify-between rounded-[8px] border border-dashed border-mc-hairline bg-mc-canvas px-2.5 py-2 text-left text-[12.5px] text-mc-ink transition-colors hover:border-mc-primary"
          @click="
            store.linkDocType(
              store.activeConversation.thread.thread_id,
              sug.doctype,
              sug.name,
            )
          "
        >
          <span class="truncate">{{ sug.doctype }}: {{ sug.title }}</span>
          <Link2 class="h-3.5 w-3.5 shrink-0 text-mc-primary" />
        </button>
      </div>
    </section>

    <section v-if="store.activeVerbs.length > 0" class="border-b border-mc-hairline p-4">
      <div class="flex items-center gap-1.5 text-[13px] mc-w-display tracking-[-0.01em] text-mc-ink">
        <Zap class="h-3.5 w-3.5 text-mc-primary" />
        <span>DocType actions</span>
      </div>
      <div class="mt-2.5 space-y-1.5">
        <button
          v-for="verb in store.activeVerbs"
          :key="`${verb.doctype}:${verb.docname}:${verb.verb}`"
          type="button"
          class="w-full rounded-[8px] border border-mc-hairline bg-mc-canvas px-3 py-2 text-left text-[12.5px] mc-w-display text-mc-ink transition-colors hover:border-mc-primary hover:bg-mc-primary-soft/50"
          :data-testid="`verb-${verb.verb}`"
          @click="store.executeVerb(store.activeConversation.thread.thread_id, verb)"
        >
          {{ verb.label }}
        </button>
      </div>
    </section>

    <section class="p-4">
      <div class="flex items-center justify-between">
        <h2 class="text-[13px] mc-w-display tracking-[-0.01em] text-mc-ink">Assigned ToDos</h2>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded-[8px] px-2 py-1 text-[12px] mc-w-cap text-mc-primary hover:bg-mc-primary-soft"
          data-testid="context-todo-button"
          @click="store.showTodoDialog = true"
        >
          <Plus class="h-3 w-3" /> Assign
        </button>
      </div>

      <div
        v-if="store.activeConversation.todos.length === 0"
        class="mt-2.5 text-[12.5px] text-mc-ink-mute"
      >
        <template v-if="store.isMobileViewport">
          No tasks on this thread. Tap + Assign to add a teammate or agent.
        </template>
        <template v-else>
          No tasks on this thread. Press <kbd class="mc-key">t</kbd> to assign a teammate or agent.
        </template>
      </div>

      <div v-else class="mt-2.5 space-y-2">
        <div
          v-for="todo in store.activeConversation.todos"
          :key="todo.name"
          class="flex items-start gap-2.5 rounded-[12px] border border-mc-hairline bg-mc-canvas px-3 py-2.5"
          :data-testid="`thread-todo-${todo.name}`"
        >
          <button
            type="button"
            class="mt-0.5 shrink-0 text-mc-ink-mute hover:text-mc-teal-deep"
            @click="store.updateTodoStatus(todo.name, todo.status === 'Closed' ? 'Open' : 'Closed')"
          >
            <CheckCircle2 v-if="todo.status === 'Closed'" class="h-4 w-4 text-mc-teal-mid" />
            <Circle v-else class="h-4 w-4" />
          </button>
          <div class="min-w-0 flex-1">
            <div
              class="text-[12.5px]"
              :class="todo.status === 'Closed' ? 'line-through text-mc-ink-faint' : 'text-mc-ink'"
              v-html="sanitizeTodoHtml(todo.description)"
            />
            <div class="mt-0.5 text-[11.5px] text-mc-ink-faint">
              {{ todo.allocated_to }} · {{ todo.priority }} · {{ todo.handoff_status }}
            </div>
          </div>
        </div>
      </div>
    </section>
  </aside>
</template>
