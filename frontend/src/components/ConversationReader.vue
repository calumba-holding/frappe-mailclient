<script setup lang="ts">
import { ref } from "vue";
import DOMPurify from "dompurify";
import {
  Archive,
  Check,
  CheckSquare,
  Clock,
  Link2,
  Maximize2,
  MessageSquare,
  PanelBottom,
  Pin,
  Reply,
  ShieldAlert,
  Star,
  Trash2,
  X,
} from "lucide-vue-next";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();
const commentInput = ref<string>("");
const commentFieldRef = ref<HTMLInputElement | null>(null);

function sanitizeHtml(raw: string): string {
  return DOMPurify.sanitize(raw, {
    USE_PROFILES: { html: true },
    FORBID_TAGS: ["script", "iframe", "object", "embed", "style"],
  });
}

function formatMessageDate(raw: string): string {
  if (!raw) return "";
  const cleaned = raw.split(".")[0]?.replace(" ", "T") ?? raw;
  const parsed = new Date(cleaned);
  if (Number.isNaN(parsed.getTime())) return raw.slice(0, 16);
  return parsed.toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

async function submitComment(): Promise<void> {
  const detail = store.activeConversation;
  const text = commentInput.value.trim();
  if (!detail || !text) return;
  commentInput.value = "";
  await store.addComment(detail.thread.thread_id, text);
}

function focusComment(): void {
  commentFieldRef.value?.focus();
}

defineExpose({ focusComment });
</script>

<template>
  <main class="flex h-full min-w-0 flex-1 flex-col bg-white" data-testid="conversation-reader">
    <div
      v-if="!store.activeConversation"
      class="flex flex-1 flex-col items-center justify-center text-[#5c5c57]"
    >
      <p class="text-[14px] font-medium text-[#141413]">Select a conversation</p>
      <p class="mt-1 text-[12px]">
        Use <kbd class="mc-key">j</kbd>/<kbd class="mc-key">k</kbd> to navigate or
        <kbd class="mc-key">⌘K</kbd> for any action.
      </p>
    </div>

    <template v-else>
      <header class="border-b border-[#e5e5e0] px-5 py-3">
        <div class="flex items-center justify-between gap-3">
          <div class="flex min-w-0 items-center gap-2">
            <span class="shrink-0 rounded bg-[#f0f0ec] px-2 py-0.5 text-[11px] font-medium text-[#5c5c57]">
              {{ store.activeConversation.thread.email_account }}
            </span>
          </div>

          <div class="flex shrink-0 items-center gap-1">
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded px-2 py-1 text-[12px] text-[#444440] hover:bg-[#f0f0ec]"
              title="Archive (e)"
              data-testid="action-archive"
              @click="store.runTriage(store.activeConversation.thread.thread_id, 'archive')"
            >
              <Archive class="h-3.5 w-3.5" />
              <span>Archive</span>
            </button>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded px-2 py-1 text-[12px] text-[#444440] hover:bg-[#f0f0ec]"
              title="Snooze (h)"
              data-testid="action-snooze"
              @click="
                store.snoozeMode = 'snooze';
                store.showSnoozeDialog = true;
              "
            >
              <Clock class="h-3.5 w-3.5" />
              <span>Snooze</span>
            </button>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded px-2 py-1 text-[12px] text-[#444440] hover:bg-[#f0f0ec]"
              title="Link DocType (l)"
              data-testid="action-link"
              @click="store.showLinkDialog = true"
            >
              <Link2 class="h-3.5 w-3.5" />
              <span>Link</span>
            </button>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded px-2 py-1 text-[12px] text-[#444440] hover:bg-[#f0f0ec]"
              title="Assign ToDo (t)"
              data-testid="action-todo"
              @click="store.showTodoDialog = true"
            >
              <CheckSquare class="h-3.5 w-3.5" />
              <span>ToDo</span>
            </button>
            <button
              type="button"
              class="rounded p-1.5 text-[#444440] hover:bg-[#f0f0ec]"
              title="Pin (p)"
              @click="
                store.toggleFlag(
                  store.activeConversation.thread.thread_id,
                  store.activeConversation.thread.pinned ? 'unpin' : 'pin',
                )
              "
            >
              <Pin class="h-3.5 w-3.5" :class="store.activeConversation.thread.pinned ? 'text-[#1d4ed8]' : ''" />
            </button>
            <button
              type="button"
              class="rounded p-1.5 text-[#444440] hover:bg-[#f0f0ec]"
              title="Star (s)"
              @click="
                store.toggleFlag(
                  store.activeConversation.thread.thread_id,
                  store.activeConversation.thread.starred ? 'unstar' : 'star',
                )
              "
            >
              <Star
                class="h-3.5 w-3.5"
                :class="store.activeConversation.thread.starred ? 'fill-[#b45309] text-[#b45309]' : ''"
              />
            </button>
            <button
              type="button"
              class="rounded p-1.5 text-[#444440] hover:bg-[#f0f0ec]"
              title="Move to Trash (#)"
              @click="store.runTriage(store.activeConversation.thread.thread_id, 'trash')"
            >
              <Trash2 class="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              class="ml-1 inline-flex items-center gap-1 rounded-md bg-[#1d4ed8] px-2.5 py-1 text-[12px] font-medium text-white hover:bg-[#1e40af]"
              data-testid="action-reply"
              @click="store.openReplyComposer(store.activeConversation.thread.thread_id)"
            >
              <Reply class="h-3.5 w-3.5" />
              <span>Reply</span>
            </button>
            <button
              v-if="store.settings.readerLayout !== 'modal'"
              type="button"
              class="rounded p-1.5 text-[#5c5c57] hover:bg-[#f0f0ec] hover:text-[#141413]"
              title="Open reading pane as modal"
              data-testid="reader-pop-modal"
              @click="
                store.updateSettings({ readerLayout: 'modal' });
                store.modalReaderOpen = true;
              "
            >
              <Maximize2 class="h-3.5 w-3.5" />
            </button>
            <template v-else>
              <button
                type="button"
                class="rounded p-1.5 text-[#5c5c57] hover:bg-[#f0f0ec] hover:text-[#141413]"
                title="Dock reading pane to bottom"
                data-testid="reader-dock-bottom"
                @click="store.updateSettings({ readerLayout: 'bottom' })"
              >
                <PanelBottom class="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                class="rounded p-1.5 text-[#5c5c57] hover:bg-[#f0f0ec] hover:text-[#141413]"
                title="Close modal (Esc)"
                aria-label="Close modal"
                data-testid="reader-modal-close"
                @click="store.modalReaderOpen = false"
              >
                <X class="h-4 w-4" />
              </button>
            </template>
          </div>
        </div>

        <div class="mt-2 flex flex-wrap items-baseline justify-between gap-2">
          <h1
            class="text-[17px] font-semibold leading-snug tracking-tight text-[#141413]"
            data-testid="reader-subject"
          >
            {{ store.activeConversation.thread.subject }}
          </h1>
          <span
            v-if="store.activeConversation.thread.claim_holder"
            class="shrink-0 rounded bg-[#f0fdf4] px-2 py-0.5 text-[11.5px] font-medium text-[#15803d]"
            data-testid="presence-bar"
          >
            {{ store.activeConversation.thread.claim_holder }} is
            {{ store.activeConversation.thread.claim_kind }}
          </span>
        </div>
      </header>

      <div class="flex-1 overflow-y-auto px-5 py-4">
        <div
          v-if="store.activeConversation.proposals.length > 0"
          class="mb-4 rounded-md border border-[#fde68a] bg-[#fffbeb] p-3"
          data-testid="inline-proposals"
        >
          <div class="text-[12px] font-semibold text-[#92400e]">
            Pending agent proposals ({{ store.activeConversation.proposals.length }})
          </div>
          <div
            v-for="prop in store.activeConversation.proposals"
            :key="prop.name"
            class="mt-2 flex items-center justify-between gap-3 border-t border-[#fde68a] pt-2 first:border-t-0 first:pt-0"
          >
            <div class="min-w-0 text-[12.5px] text-[#78350f]">
              <span class="font-medium">{{ prop.op_kind }}</span>
              <span> by {{ prop.proposer_user }}: {{ prop.rationale }}</span>
            </div>
            <div class="flex shrink-0 items-center gap-1.5">
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded bg-[#15803d] px-2 py-1 text-[11.5px] font-medium text-white"
                @click="store.decideProposal(prop.name, 'accept')"
              >
                <Check class="h-3 w-3" /> Accept
              </button>
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded border border-[#d6d6d0] bg-white px-2 py-1 text-[11.5px] text-[#444440]"
                @click="store.decideProposal(prop.name, 'reject')"
              >
                <X class="h-3 w-3" /> Reject
              </button>
            </div>
          </div>
        </div>

        <div
          v-if="store.activeConversation.drafts.length > 0"
          class="mb-4 rounded-md border border-[#bfdbfe] bg-[#eff6ff] p-3"
          data-testid="inline-draft-banner"
        >
          <div class="flex items-center justify-between gap-2">
            <div class="text-[12.5px] font-medium text-[#1e3a8a]">
              Unsealed draft ({{ store.activeConversation.drafts[0]?.actor_kind }} ·
              {{ store.activeConversation.drafts[0]?.draft_state }})
              <span v-if="store.activeConversation.drafts[0]?.draft_state === 'stale'" class="ml-1 inline-flex items-center gap-1 text-[#b45309]">
                <ShieldAlert class="h-3.5 w-3.5" /> New reply arrived
              </span>
            </div>
            <button
              type="button"
              class="rounded bg-[#1d4ed8] px-2.5 py-1 text-[11.5px] font-medium text-white"
              @click="store.openReplyComposer(store.activeConversation.thread.thread_id)"
            >
              Review and seal
            </button>
          </div>
          <p v-if="store.activeConversation.drafts[0]?.rationale" class="mt-1 text-[12px] text-[#1e40af]">
            {{ store.activeConversation.drafts[0]?.rationale }}
          </p>
        </div>

        <div class="space-y-4">
          <article
            v-for="msg in store.activeConversation.messages"
            :key="msg.name"
            class="border-b border-[#efefe9] pb-4 last:border-b-0"
            :data-testid="`message-${msg.name}`"
          >
            <div class="flex items-baseline justify-between gap-2">
              <div class="flex items-baseline gap-2">
                <span class="text-[13px] font-semibold text-[#141413]">
                  {{ msg.sender_full_name || msg.sender }}
                </span>
                <span class="text-[11.5px] text-[#7a7a74]">&lt;{{ msg.sender }}&gt;</span>
                <span
                  v-if="msg.sent_or_received === 'Sent'"
                  class="rounded bg-[#f0fdf4] px-1.5 py-0.5 text-[10.5px] text-[#15803d]"
                >
                  Sent
                </span>
              </div>
              <span class="text-[11.5px] tabular-nums text-[#7a7a74]">
                {{ formatMessageDate(msg.communication_date) }}
              </span>
            </div>
            <div class="mt-0.5 text-[11.5px] text-[#7a7a74]">
              To: {{ msg.recipients }}<span v-if="msg.cc"> · Cc: {{ msg.cc }}</span>
            </div>
            <div class="mc-mail-body mt-3" v-html="sanitizeHtml(msg.body_html)" />
          </article>
        </div>

        <section
          class="mt-6 rounded-md border border-[#e5e5e0] bg-[#f8f8f5] p-3.5"
          data-testid="internal-comments"
        >
          <div class="flex items-center justify-between">
            <div class="flex items-center gap-1.5 text-[12px] font-semibold text-[#141413]">
              <MessageSquare class="h-3.5 w-3.5 text-[#5c5c57]" />
              <span>Internal team notes</span>
            </div>
            <span class="text-[11px] text-[#7a7a74]">Never sent to external recipients</span>
          </div>

          <div v-if="store.activeConversation.comments.length > 0" class="mt-2.5 space-y-2">
            <div
              v-for="comment in store.activeConversation.comments"
              :key="comment.name"
              class="rounded bg-white px-3 py-2 text-[12.5px] border border-[#ebebea]"
            >
              <div class="flex items-center justify-between text-[11px] text-[#7a7a74]">
                <span class="font-medium text-[#141413]">{{ comment.author_name }}</span>
                <span>{{ formatMessageDate(comment.creation) }}</span>
              </div>
              <div class="mt-1 text-[#2e2e2b]" v-html="sanitizeHtml(comment.content)" />
            </div>
          </div>

          <form class="mt-2.5 flex gap-2" @submit.prevent="submitComment">
            <input
              ref="commentFieldRef"
              v-model="commentInput"
              type="text"
              placeholder="Write an internal note with @mentions (m)..."
              class="flex-1 rounded-md border border-[#d6d6d0] bg-white px-2.5 py-1.5 text-[12.5px] focus:border-[#1d4ed8] focus:outline-none"
              data-testid="comment-input"
            />
            <button
              type="submit"
              class="rounded-md bg-[#141413] px-3 py-1.5 text-[12px] font-medium text-white hover:bg-[#2a2a28]"
              data-testid="comment-submit"
            >
              Post note
            </button>
          </form>
        </section>
      </div>
    </template>
  </main>
</template>
