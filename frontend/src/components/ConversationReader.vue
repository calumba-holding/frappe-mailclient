<script setup lang="ts">
import { computed, ref, watch } from "vue";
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
import { useTyping } from "@/client/typing";
import ThreadActivity from "@/components/ThreadActivity.vue";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();
const typing = useTyping();
const commentDraft = computed(() => store.commentDrafts.get(store.selectedThreadId ?? ""));
const commentInput = computed({
  get: () => commentDraft.value?.text ?? "",
  set(text: string) {
    const id = store.selectedThreadId;
    if (!id) return;
    typing(id, Boolean(text.trim()));
    const sending = commentDraft.value?.sending ?? false;
    if (text || sending) store.commentDrafts.set(id, { text, sending });
    else store.commentDrafts.delete(id);
  },
});
const commentFieldRef = ref<HTMLInputElement | null>(null);
const mentionActiveIdx = ref<number>(0);
const mentionDismissedAt = ref<number | null>(null);

watch(() => store.selectedThreadId, () => {
  mentionActiveIdx.value = 0;
  mentionDismissedAt.value = null;
});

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
    html,body{margin:0;padding:0;background:#ffffff;color:#292827;font-family:"Inter Variable",Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;font-weight:460;font-variation-settings:"wght" 460;line-height:1.55;word-break:break-word;}
    a{color:#292827;text-decoration:underline;text-underline-offset:2px;text-decoration-color:#3f3a52;}
    a:hover{color:#1b1938;text-decoration-color:#1b1938;}
    p{margin:0 0 0.7em 0;} p:last-child{margin-bottom:0;}
    blockquote{margin:0.6em 0;padding-left:0.85em;border-left:2px solid #e8e4dd;color:#73706d;}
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
  const id = store.activeConversation?.thread.thread_id;
  const drafts = store.commentDrafts;
  const draft = id && drafts.get(id);
  if (!id || !draft || draft.sending || !draft.text.trim()) return;
  const text = draft.text.trim();
  typing(id, false);
  draft.sending = true;
  mentionActiveIdx.value = 0;
  mentionDismissedAt.value = null;
  try {
    const accepted = await store.addComment(id, text, extractMentionsFromText(text));
    // Typing replaces the draft, even if the new text happens to match.
    if (accepted && drafts.get(id) === draft) drafts.delete(id);
  } finally {
    const current = drafts.get(id);
    if (current?.text) current.sending = false;
    else drafts.delete(id);
  }
}

function focusComment(): void {
  commentFieldRef.value?.focus();
}

defineExpose({ focusComment });
</script>

<template>
  <main class="flex h-full min-w-0 flex-1 flex-col bg-mc-canvas" data-testid="conversation-reader">
    <div
      v-if="!store.activeConversation"
      class="flex flex-1 flex-col items-center justify-center text-mc-ink-mute"
    >
      <p class="text-[16px] mc-w-display tracking-[-0.015em] text-mc-ink">Select a conversation</p>
      <p class="mt-1.5 text-[13px] text-mc-ink-mute">
        Use <kbd class="mc-key">j</kbd>/<kbd class="mc-key">k</kbd> to navigate or
        <kbd class="mc-key">⌘K</kbd> for any action.
      </p>
    </div>

    <template v-else>
      <header
        class="border-b border-mc-hairline bg-mc-canvas"
        :class="store.isMobileViewport ? 'px-3.5 py-3' : 'px-6 py-4'"
      >
        <div class="flex items-center justify-between gap-2">
          <div class="flex min-w-0 items-center gap-2">
            <button
              v-if="store.isMobileViewport"
              type="button"
              class="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-[8px] text-mc-ink hover:bg-mc-canvas-soft"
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
              class="truncate rounded-[4px] border border-mc-hairline bg-mc-canvas-soft px-2 py-0.5 text-[11.5px] mc-w-display text-mc-ink-mute"
              :class="store.isMobileViewport ? 'max-w-[120px]' : 'shrink-0'"
            >
              {{ store.activeConversation.thread.email_account }}
            </span>
          </div>

          <div class="flex shrink-0 items-center gap-1">
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded-[8px] text-[12.5px] text-mc-ink-mute transition-colors hover:bg-mc-canvas-soft hover:text-mc-ink"
              :class="store.isMobileViewport ? 'p-2.5' : 'px-2 py-1.5'"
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
              class="inline-flex items-center gap-1 rounded-[8px] text-[12.5px] text-mc-ink-mute transition-colors hover:bg-mc-canvas-soft hover:text-mc-ink"
              :class="store.isMobileViewport ? 'p-2.5' : 'px-2 py-1.5'"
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
              class="inline-flex items-center gap-1 rounded-[8px] px-2 py-1.5 text-[12.5px] text-mc-ink-mute transition-colors hover:bg-mc-canvas-soft hover:text-mc-ink"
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
              class="inline-flex items-center gap-1 rounded-[8px] px-2 py-1.5 text-[12.5px] text-mc-ink-mute transition-colors hover:bg-mc-canvas-soft hover:text-mc-ink"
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
              class="rounded-[8px] p-1.5 text-mc-ink-mute transition-colors hover:bg-mc-canvas-soft hover:text-mc-ink"
              title="Pin (p)"
              @click="
                store.toggleFlag(
                  store.activeConversation.thread.thread_id,
                  store.activeConversation.thread.pinned ? 'unpin' : 'pin',
                )
              "
            >
              <Pin class="h-3.5 w-3.5" :class="store.activeConversation.thread.pinned ? 'text-mc-primary' : ''" />
            </button>
            <button
              type="button"
              class="rounded-[8px] text-mc-ink-mute transition-colors hover:bg-mc-canvas-soft hover:text-mc-ink"
              :class="store.isMobileViewport ? 'p-2.5' : 'p-1.5'"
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
                :class="store.activeConversation.thread.starred ? 'fill-mc-violet-soft text-mc-primary' : ''"
              />
            </button>
            <button
              type="button"
              class="rounded-[8px] text-mc-ink-mute transition-colors hover:bg-mc-danger-soft hover:text-mc-danger"
              :class="store.isMobileViewport ? 'p-2.5' : 'p-1.5'"
              title="Move to Trash (#)"
              aria-label="Move to Trash"
              @click="store.runTriage(store.activeConversation.thread.thread_id, 'trash')"
            >
              <Trash2 class="h-3.5 w-3.5" />
            </button>
            <button
              v-if="store.isMobileViewport && store.settings.showContextLens"
              type="button"
              class="inline-flex items-center gap-1 rounded-[8px] border border-mc-hairline bg-mc-canvas-soft px-2.5 py-1.5 text-[12px] mc-w-display text-mc-ink hover:border-mc-hairline-dark"
              aria-label="Open Frappe Context"
              data-testid="mobile-context-button"
              @click="store.mobileContextOpen = true"
            >
              <Layers class="h-3.5 w-3.5 text-mc-primary" />
              <span v-if="contextBadgeCount > 0" class="tabular-nums">{{ contextBadgeCount }}</span>
            </button>
            <button
              type="button"
              class="ml-1 inline-flex items-center gap-1.5 rounded-[8px] bg-mc-primary px-3 py-1.5 text-[12.5px] mc-w-cap leading-none text-white transition-colors hover:bg-mc-primary-deep"
              data-testid="action-reply"
              @click="store.openReplyComposer(store.activeConversation.thread.thread_id)"
            >
              <Reply class="h-3.5 w-3.5" />
              <span>Reply</span>
            </button>
            <button
              type="button"
              class="inline-flex items-center gap-1.5 rounded-[8px] border border-mc-hairline-dark bg-mc-canvas px-3 py-1.5 text-[12.5px] mc-w-cap leading-none text-mc-ink transition-colors hover:bg-mc-canvas-soft"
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
                class="rounded-[8px] p-1.5 text-mc-ink-mute transition-colors hover:bg-mc-canvas-soft hover:text-mc-ink"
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
                  class="rounded-[8px] p-1.5 text-mc-ink-mute transition-colors hover:bg-mc-canvas-soft hover:text-mc-ink"
                  title="Dock reading pane to bottom"
                  data-testid="reader-dock-bottom"
                  @click="store.updateSettings({ readerLayout: 'bottom' })"
                >
                  <PanelBottom class="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  class="rounded-[8px] p-1.5 text-mc-ink-mute transition-colors hover:bg-mc-canvas-soft hover:text-mc-ink"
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

        <div class="mt-2.5 flex flex-wrap items-baseline justify-between gap-2">
          <h1
            class="min-w-0 break-words text-[18px] mc-w-display leading-[1.2] tracking-[-0.02em] text-mc-ink md:text-[20px]"
            data-testid="reader-subject"
          >
            {{ store.activeConversation.thread.subject }}
          </h1>
          <span
            v-if="store.activeConversation.thread.claim_holder"
            class="shrink-0 rounded-[4px] bg-mc-teal-soft px-2 py-0.5 text-[11.5px] mc-w-display text-mc-teal-deep"
            data-testid="presence-bar"
          >
            {{ store.activeConversation.thread.claim_holder }} is
            {{ store.activeConversation.thread.claim_kind }}
          </span>
        </div>
        <ThreadActivity
          v-if="!store.showComposer || store.composeSession?.threadId !== store.activeConversation.thread.thread_id"
          :thread-id="store.activeConversation.thread.thread_id"
          class="mt-1.5 text-mc-teal-mid"
        />
      </header>

      <div
        class="flex-1 overflow-y-auto"
        :class="store.isMobileViewport ? 'px-4 py-4' : 'px-6 py-5'"
      >
        <div
          v-if="store.activeConversation.proposals.length > 0"
          class="mb-5 rounded-[12px] border border-mc-violet-soft/80 bg-mc-violet-tint p-4"
          data-testid="inline-proposals"
        >
          <div class="text-[12.5px] mc-w-display text-mc-primary">
            Pending agent proposals ({{ store.activeConversation.proposals.length }})
          </div>
          <div
            v-for="prop in store.activeConversation.proposals"
            :key="prop.name"
            class="mt-2.5 flex flex-wrap items-center justify-between gap-2 border-t border-mc-violet-soft/45 pt-2.5 first:border-t-0 first:pt-0"
          >
            <div class="min-w-0 text-[13px] text-mc-ink">
              <span class="mc-w-display text-mc-primary">{{ prop.op_kind }}</span>
              <span class="text-mc-ink-mute"> by {{ prop.proposer_user }}: {{ prop.rationale }}</span>
            </div>
            <div class="flex shrink-0 items-center gap-1.5">
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-[8px] bg-mc-teal-deep px-3 py-1.5 text-[12px] mc-w-cap leading-none text-white hover:bg-mc-teal-mid"
                @click="store.decideProposal(prop.name, 'accept')"
              >
                <Check class="h-3 w-3" /> Accept
              </button>
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-[8px] border border-mc-hairline-dark bg-mc-canvas px-3 py-1.5 text-[12px] mc-w-cap leading-none text-mc-ink hover:bg-mc-canvas-soft"
                @click="store.decideProposal(prop.name, 'reject')"
              >
                <X class="h-3 w-3" /> Reject
              </button>
            </div>
          </div>
        </div>

        <div
          v-if="store.activeConversation.drafts.length > 0"
          class="mb-5 rounded-[12px] border border-mc-hairline bg-mc-primary-soft p-4"
          data-testid="inline-draft-banner"
        >
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="text-[13px] mc-w-display text-mc-primary">
              Unsealed draft ({{ store.activeConversation.drafts[0]?.actor_kind }} ·
              {{ store.activeConversation.drafts[0]?.draft_state }})
              <span
                v-if="store.activeConversation.drafts[0]?.draft_state === 'stale'"
                class="ml-1.5 inline-flex items-center gap-1 text-mc-danger"
              >
                <ShieldAlert class="h-3.5 w-3.5" /> New reply arrived
              </span>
            </div>
            <button
              type="button"
              class="rounded-[8px] bg-mc-primary px-3 py-1.5 text-[12px] mc-w-cap leading-none text-white hover:bg-mc-primary-deep"
              @click="store.openReplyComposer(store.activeConversation.thread.thread_id)"
            >
              Review and seal
            </button>
          </div>
          <p v-if="store.activeConversation.drafts[0]?.rationale" class="mt-1.5 text-[12.5px] text-mc-ink-mute">
            {{ store.activeConversation.drafts[0]?.rationale }}
          </p>
        </div>

        <div class="space-y-5">
          <article
            v-for="msg in store.activeConversation.messages"
            :key="msg.name"
            class="border-b border-mc-hairline-subtle pb-5 last:border-b-0"
            :data-testid="`message-${msg.name}`"
          >
            <div class="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5">
              <div class="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-0.5">
                <span class="text-[13.5px] mc-w-display text-mc-ink">
                  {{ msg.sender_full_name || msg.sender }}
                </span>
                <span class="break-all text-[12px] text-mc-ink-faint">&lt;{{ msg.sender }}&gt;</span>
                <span
                  v-if="msg.sent_or_received === 'Sent'"
                  class="rounded-[4px] bg-mc-teal-soft px-1.5 py-0.5 text-[11px] mc-w-display text-mc-teal-deep"
                >
                  Sent
                </span>
              </div>
              <span class="shrink-0 text-[12px] tabular-nums text-mc-ink-faint">
                {{ formatMessageDate(msg.communication_date) }}
              </span>
            </div>
            <div class="mt-0.5 break-words text-[12px] text-mc-ink-mute">
              To: {{ msg.recipients }}<span v-if="msg.cc"> · Cc: {{ msg.cc }}</span>
            </div>
            <iframe
              v-if="store.isDesktop"
              class="mt-3.5 block w-full border-0 bg-mc-canvas"
              :style="{ height: `${estimateEmailFrameHeight(msg.body_html)}px` }"
              sandbox="allow-popups allow-popups-to-escape-sandbox"
              referrerpolicy="no-referrer"
              title="Email message content"
              :srcdoc="buildSandboxedEmailDoc(msg.body_html)"
            />
            <div
              v-else
              class="mc-mail-body mt-3.5"
              v-html="sanitizeHtml(msg.body_html)"
            />
          </article>
        </div>

        <section
          class="mt-6 rounded-[12px] border border-mc-hairline bg-mc-canvas-soft p-4"
          data-testid="internal-comments"
        >
          <div class="flex flex-wrap items-center justify-between gap-1">
            <div class="flex items-center gap-1.5 text-[13px] mc-w-display text-mc-ink">
              <MessageSquare class="h-3.5 w-3.5 text-mc-ink-mute" />
              <span>Internal team notes</span>
            </div>
            <span class="text-[11.5px] text-mc-ink-faint">Never sent to external recipients</span>
          </div>

          <div v-if="store.activeConversation.comments.length > 0" class="mt-3 space-y-2">
            <div
              v-for="comment in store.activeConversation.comments"
              :key="comment.name"
              class="rounded-[8px] border border-mc-hairline bg-mc-canvas px-3.5 py-2.5 text-[13px]"
            >
              <div class="flex items-center justify-between text-[11.5px] text-mc-ink-faint">
                <span class="mc-w-display text-mc-ink">{{ comment.author_name }}</span>
                <span>{{ formatMessageDate(comment.creation) }}</span>
              </div>
              <div class="mt-1 text-mc-ink" v-html="sanitizeHtml(comment.content)" />
            </div>
          </div>

          <form class="relative mt-3 flex gap-2" @submit.prevent="submitComment">
            <div
              v-if="mentionCandidates.length > 0"
              class="absolute bottom-full left-0 z-30 mb-1.5 w-full max-w-[320px] rounded-[12px] border border-mc-hairline bg-mc-canvas p-1.5 shadow-mc-2"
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
                class="flex w-full items-center justify-between gap-2 rounded-[8px] px-2.5 py-1.5 text-left text-[12.5px]"
                :class="
                  idx === mentionActiveIdx
                    ? 'bg-mc-primary-soft mc-w-display text-mc-primary'
                    : 'text-mc-ink hover:bg-mc-canvas-soft'
                "
                @mousedown.prevent="insertMention(user)"
              >
                <span class="truncate mc-w-display">{{ user.full_name }}</span>
                <span class="truncate text-[11.5px] text-mc-ink-faint">{{ user.name }}</span>
              </button>
            </div>
            <input
              ref="commentFieldRef"
              v-model="commentInput"
              type="text"
              placeholder="Write an internal note with @mentions..."
              class="min-w-0 flex-1 rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2 text-[13px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
              data-testid="comment-input"
              @keydown="handleCommentKeydown"
              @blur="store.selectedThreadId && typing(store.selectedThreadId, false)"
            />
            <button
              type="submit"
              :disabled="commentDraft?.sending"
              class="shrink-0 rounded-[8px] bg-mc-primary px-4 py-2 text-[12.5px] mc-w-cap leading-none text-white hover:bg-mc-primary-deep disabled:opacity-50"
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
