<script setup lang="ts">
import { computed, ref } from "vue";
import DOMPurify from "dompurify";
import {
  Archive,
  ArrowLeft,
  Check,
  CheckSquare,
  Clock,
  Forward,
  Layers,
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
import type { TeammateSummary } from "@/client/types";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();
const commentInput = ref<string>("");
const commentFieldRef = ref<HTMLInputElement | null>(null);
const mentionActiveIdx = ref<number>(0);
const mentionDismissedAt = ref<number | null>(null);

const contextBadgeCount = computed<number>(() => {
  const conv = store.activeConversation;
  if (!conv) return 0;
  return conv.context_lens.linked_entities.length + conv.todos.length;
});

interface MentionContext {
  readonly startIdx: number;
  readonly query: string;
}

const activeMention = computed<MentionContext | null>(() => {
  const text = commentInput.value;
  const atIdx = text.lastIndexOf("@");
  if (atIdx < 0) return null;
  if (mentionDismissedAt.value === atIdx) return null;
  if (atIdx > 0 && text[atIdx - 1] !== " " && text[atIdx - 1] !== "\n") {
    return null;
  }
  const after = text.slice(atIdx + 1);
  if (after.includes(" ")) return null;
  return { startIdx: atIdx, query: after.toLowerCase() };
});

const mentionCandidates = computed<readonly TeammateSummary[]>(() => {
  const ctx = activeMention.value;
  if (!ctx || store.teammates.length === 0) return [];
  const q = ctx.query;
  return store.teammates
    .filter(
      (user) =>
        !q ||
        user.name.toLowerCase().includes(q) ||
        user.full_name.toLowerCase().includes(q),
    )
    .slice(0, 6);
});

function insertMention(user: TeammateSummary): void {
  const ctx = activeMention.value;
  if (!ctx) return;
  const prefix = commentInput.value.slice(0, ctx.startIdx);
  commentInput.value = `${prefix}@${user.name} `;
  mentionActiveIdx.value = 0;
  mentionDismissedAt.value = null;
  commentFieldRef.value?.focus();
}

function handleCommentKeydown(event: KeyboardEvent): void {
  const candidates = mentionCandidates.value;
  if (candidates.length === 0) return;
  if (event.key === "ArrowDown") {
    event.preventDefault();
    mentionActiveIdx.value = (mentionActiveIdx.value + 1) % candidates.length;
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    mentionActiveIdx.value = (mentionActiveIdx.value - 1 + candidates.length) % candidates.length;
  } else if (event.key === "Tab" || (event.key === "Enter" && activeMention.value)) {
    const picked = candidates[mentionActiveIdx.value] ?? candidates[0];
    if (picked) {
      event.preventDefault();
      insertMention(picked);
    }
  } else if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    mentionDismissedAt.value = activeMention.value?.startIdx ?? null;
    mentionActiveIdx.value = 0;
  }
}

function extractMentionsFromText(text: string): string[] {
  const lower = text.toLowerCase();
  const found: string[] = [];
  for (const user of store.teammates) {
    const token = `@${user.name.toLowerCase()}`;
    let searchFrom = 0;
    while (searchFrom < lower.length) {
      const idx = lower.indexOf(token, searchFrom);
      if (idx < 0) break;
      const before = idx > 0 ? lower[idx - 1] : " ";
      const after = idx + token.length < lower.length ? lower[idx + token.length] : " ";
      const validBefore = before === " " || before === "\n" || before === "\t" || before === "(";
      const validAfter =
        after === " " ||
        after === "\n" ||
        after === "\t" ||
        after === "," ||
        after === "." ||
        after === ":" ||
        after === ";" ||
        after === ")" ||
        after === "!" ||
        after === "?";
      if (validBefore && validAfter) {
        found.push(user.name);
        break;
      }
      searchFrom = idx + token.length;
    }
  }
  return found;
}

function sanitizeHtml(raw: string): string {
  return DOMPurify.sanitize(raw, {
    USE_PROFILES: { html: true },
    FORBID_TAGS: [
      "script",
      "iframe",
      "object",
      "embed",
      "style",
      "form",
      "input",
      "button",
      "textarea",
      "select",
      "meta",
      "link",
      "base",
    ],
    FORBID_ATTR: ["style", "formaction", "action"],
  });
}

function buildSandboxedEmailDoc(rawHtml: string): string {
  const fragment = DOMPurify.sanitize(rawHtml, {
    USE_PROFILES: { html: true },
    RETURN_DOM_FRAGMENT: true,
    FORBID_TAGS: [
      "script",
      "iframe",
      "object",
      "embed",
      "style",
      "form",
      "input",
      "button",
      "textarea",
      "select",
      "meta",
      "link",
      "base",
    ],
    FORBID_ATTR: ["style", "formaction", "action"],
  });
  const container = document.createElement("div");
  if (fragment) {
    container.appendChild(fragment);
  }
  for (const anchor of container.querySelectorAll("a[href]")) {
    anchor.setAttribute("target", "_blank");
    anchor.setAttribute("rel", "noopener noreferrer");
  }
  return `<!doctype html><html><head><meta charset="utf-8"><style>
    html,body{margin:0;padding:0;background:#ffffff;color:#242422;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;font-size:13.5px;line-height:1.55;word-break:break-word;}
    a{color:#1d4ed8;text-decoration:underline;}
    p{margin:0 0 0.65em 0;} p:last-child{margin-bottom:0;}
    blockquote{margin:0.5em 0;padding-left:0.75em;border-left:2px solid #d6d6d0;color:#5c5c57;}
    pre,code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;}
    img{max-width:100%;height:auto;}
    table{max-width:100%;border-collapse:collapse;}
  </style></head><body>${container.innerHTML}</body></html>`;
}

function estimateEmailFrameHeight(rawHtml: string): number {
  const clean = sanitizeHtml(rawHtml);
  const blockCount = (clean.match(/<(?:p|div|br|li|tr|blockquote|h[1-6])\b/gi) ?? []).length;
  const plainLen = clean.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim().length;
  const estLines = Math.max(2, Math.ceil(plainLen / 72) + Math.ceil(blockCount * 0.7));
  return Math.min(640, Math.max(88, estLines * 24 + 24));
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
  const mentions = extractMentionsFromText(text);
  commentInput.value = "";
  mentionActiveIdx.value = 0;
  mentionDismissedAt.value = null;
  await store.addComment(detail.thread.thread_id, text, mentions);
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
      <header
        class="border-b border-[#e5e5e0]"
        :class="store.isMobileViewport ? 'px-3 py-2.5' : 'px-5 py-3'"
      >
        <div class="flex items-center justify-between gap-2">
          <div class="flex min-w-0 items-center gap-1.5">
            <button
              v-if="store.isMobileViewport"
              type="button"
              class="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-[#141413] hover:bg-[#f0f0ec]"
              aria-label="Back to inbox"
              data-testid="mobile-reader-back"
              @click="
                store.mobileReaderOpen = false;
                store.mobileContextOpen = false;
              "
            >
              <ArrowLeft class="h-4 w-4" />
            </button>
            <span
              class="truncate rounded bg-[#f0f0ec] px-2 py-0.5 text-[11px] font-medium text-[#5c5c57]"
              :class="store.isMobileViewport ? 'max-w-[110px]' : 'shrink-0'"
            >
              {{ store.activeConversation.thread.email_account }}
            </span>
          </div>

          <div class="flex shrink-0 items-center gap-0.5 md:gap-1">
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded text-[12px] text-[#444440] hover:bg-[#f0f0ec]"
              :class="store.isMobileViewport ? 'p-2' : 'px-2 py-1'"
              title="Archive (e)"
              aria-label="Archive"
              data-testid="action-archive"
              @click="store.runTriage(store.activeConversation.thread.thread_id, 'archive')"
            >
              <Archive class="h-3.5 w-3.5" />
              <span v-if="!store.isMobileViewport">Archive</span>
            </button>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded text-[12px] text-[#444440] hover:bg-[#f0f0ec]"
              :class="store.isMobileViewport ? 'p-2' : 'px-2 py-1'"
              title="Snooze (h)"
              aria-label="Snooze"
              data-testid="action-snooze"
              @click="
                store.snoozeMode = 'snooze';
                store.showSnoozeDialog = true;
              "
            >
              <Clock class="h-3.5 w-3.5" />
              <span v-if="!store.isMobileViewport">Snooze</span>
            </button>
            <button
              v-if="!store.isMobileViewport"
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
              v-if="!store.isMobileViewport"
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
              v-if="!store.isMobileViewport"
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
              class="rounded text-[#444440] hover:bg-[#f0f0ec]"
              :class="store.isMobileViewport ? 'p-2' : 'p-1.5'"
              title="Star (s)"
              aria-label="Star"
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
              class="rounded text-[#444440] hover:bg-[#f0f0ec]"
              :class="store.isMobileViewport ? 'p-2' : 'p-1.5'"
              title="Move to Trash (#)"
              aria-label="Move to Trash"
              @click="store.runTriage(store.activeConversation.thread.thread_id, 'trash')"
            >
              <Trash2 class="h-3.5 w-3.5" />
            </button>
            <button
              v-if="store.isMobileViewport && store.settings.showContextLens"
              type="button"
              class="inline-flex items-center gap-1 rounded-md border border-[#e5e5e0] bg-[#fafaf8] px-2 py-1 text-[11.5px] font-medium text-[#141413] hover:bg-[#f0f0ec]"
              aria-label="Open Frappe Context"
              data-testid="mobile-context-button"
              @click="store.mobileContextOpen = true"
            >
              <Layers class="h-3.5 w-3.5 text-[#1d4ed8]" />
              <span v-if="contextBadgeCount > 0" class="tabular-nums">{{ contextBadgeCount }}</span>
            </button>
            <button
              type="button"
              class="ml-0.5 inline-flex items-center gap-1 rounded-md bg-[#1d4ed8] px-2.5 py-1 text-[12px] font-medium text-white hover:bg-[#1e40af] md:ml-1"
              data-testid="action-reply"
              @click="store.openReplyComposer(store.activeConversation.thread.thread_id)"
            >
              <Reply class="h-3.5 w-3.5" />
              <span>Reply</span>
            </button>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded-md border border-[#d6d6d0] bg-white px-2.5 py-1 text-[12px] font-medium text-[#141413] hover:bg-[#f0f0ec]"
              title="Forward (f)"
              aria-label="Forward"
              data-testid="action-forward"
              @click="store.openForwardComposer(store.activeConversation.thread.thread_id)"
            >
              <Forward class="h-3.5 w-3.5" />
              <span v-if="!store.isMobileViewport">Forward</span>
            </button>
            <template v-if="!store.isMobileViewport">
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
            </template>
          </div>
        </div>

        <div class="mt-2 flex flex-wrap items-baseline justify-between gap-2">
          <h1
            class="min-w-0 break-words text-[16px] font-semibold leading-snug tracking-tight text-[#141413] md:text-[17px]"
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

      <div
        class="flex-1 overflow-y-auto"
        :class="store.isMobileViewport ? 'px-3.5 py-3' : 'px-5 py-4'"
      >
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
            class="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-[#fde68a] pt-2 first:border-t-0 first:pt-0"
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
          <div class="flex flex-wrap items-center justify-between gap-2">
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
            <div class="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5">
              <div class="flex min-w-0 flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
                <span class="text-[13px] font-semibold text-[#141413]">
                  {{ msg.sender_full_name || msg.sender }}
                </span>
                <span class="break-all text-[11.5px] text-[#7a7a74]">&lt;{{ msg.sender }}&gt;</span>
                <span
                  v-if="msg.sent_or_received === 'Sent'"
                  class="rounded bg-[#f0fdf4] px-1.5 py-0.5 text-[10.5px] text-[#15803d]"
                >
                  Sent
                </span>
              </div>
              <span class="shrink-0 text-[11.5px] tabular-nums text-[#7a7a74]">
                {{ formatMessageDate(msg.communication_date) }}
              </span>
            </div>
            <div class="mt-0.5 break-words text-[11.5px] text-[#7a7a74]">
              To: {{ msg.recipients }}<span v-if="msg.cc"> · Cc: {{ msg.cc }}</span>
            </div>
            <iframe
              v-if="store.isDesktop"
              class="mt-3 block w-full border-0 bg-white"
              :style="{ height: `${estimateEmailFrameHeight(msg.body_html)}px` }"
              sandbox="allow-popups allow-popups-to-escape-sandbox"
              referrerpolicy="no-referrer"
              title="Email message content"
              :srcdoc="buildSandboxedEmailDoc(msg.body_html)"
            />
            <div
              v-else
              class="mc-mail-body mt-3"
              v-html="sanitizeHtml(msg.body_html)"
            />
          </article>
        </div>

        <section
          class="mt-6 rounded-md border border-[#e5e5e0] bg-[#f8f8f5] p-3.5"
          data-testid="internal-comments"
        >
          <div class="flex flex-wrap items-center justify-between gap-1">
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

          <form class="relative mt-2.5 flex gap-2" @submit.prevent="submitComment">
            <div
              v-if="mentionCandidates.length > 0"
              class="absolute bottom-full left-0 z-30 mb-1 w-full max-w-[320px] rounded-lg border border-[#d6d6d0] bg-white p-1 shadow-lg"
              role="listbox"
              aria-label="Mention teammate"
              data-testid="mention-autocomplete"
            >
              <button
                v-for="(user, idx) in mentionCandidates"
                :key="user.name"
                type="button"
                role="option"
                :aria-selected="idx === mentionActiveIdx"
                class="flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-left text-[12px]"
                :class="
                  idx === mentionActiveIdx
                    ? 'bg-[#eff6ff] text-[#1e3a8a]'
                    : 'text-[#141413] hover:bg-[#f6f6f3]'
                "
                @mousedown.prevent="insertMention(user)"
              >
                <span class="truncate font-medium">{{ user.full_name }}</span>
                <span class="truncate text-[11px] text-[#7a7a74]">{{ user.name }}</span>
              </button>
            </div>
            <input
              ref="commentFieldRef"
              v-model="commentInput"
              type="text"
              placeholder="Write an internal note with @mentions..."
              class="min-w-0 flex-1 rounded-md border border-[#d6d6d0] bg-white px-2.5 py-1.5 text-[12.5px] focus:border-[#1d4ed8] focus:outline-none"
              data-testid="comment-input"
              @keydown="handleCommentKeydown"
            />
            <button
              type="submit"
              class="shrink-0 rounded-md bg-[#141413] px-3 py-1.5 text-[12px] font-medium text-white hover:bg-[#2a2a28]"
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
