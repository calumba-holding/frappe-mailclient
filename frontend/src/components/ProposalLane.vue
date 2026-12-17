<script setup lang="ts">
import Badge from "@/components/ui/Badge.vue";
import { Check, X } from "lucide-vue-next";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();

function describeOp(opKind: string, args: Record<string, unknown>): string {
  if (opKind === "link_doctype") {
    return `Link to ${String(args.link_doctype ?? "")} ${String(args.link_name ?? "")}`;
  }
  if (opKind === "assign_todo") {
    return `Assign ToDo to ${String(args.allocated_to ?? "")}: ${String(args.description ?? "")}`;
  }
  if (opKind === "draft_reply") {
    return `Propose reply to ${Array.isArray(args.recipients) ? args.recipients.join(", ") : ""}`;
  }
  if (opKind === "snooze") {
    return `Snooze until ${String(args.snooze_until ?? "")}`;
  }
  return opKind.replaceAll("_", " ");
}
function previewDraftBody(args: Record<string, unknown>): string {
  const raw = typeof args.body_html === "string" ? args.body_html : "";
  if (!raw) return "";
  return raw.replaceAll("<p>", " ").replaceAll("</p>", " ").replaceAll("<br>", " ").trim().slice(0, 180);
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
    data-testid="proposal-lane"
  >
    <div class="flex items-center justify-between border-b border-mc-hairline px-5 py-3.5">
      <div>
        <h2 class="text-[16px] mc-w-display tracking-[-0.015em] text-mc-ink">Agent Proposal Lane</h2>
        <p class="mt-0.5 text-[12.5px] text-mc-ink-mute">
          Review agent diffs before applying. Press <kbd class="mc-key">y</kbd> to accept or
          <kbd class="mc-key">n</kbd> to reject.
        </p>
      </div>
    </div>

    <div
      v-if="store.visibleProposals.length === 0"
      class="flex flex-1 items-center justify-center px-6 text-center text-[13.5px] text-mc-ink-mute"
      data-testid="empty-proposals"
    >
      No pending agent proposals.
    </div>

    <div
      v-else
      class="flex-1 overflow-y-auto"
      :class="
        !store.isMobileViewport && store.settings.readerLayout === 'right'
          ? 'divide-y divide-mc-hairline-subtle'
          : 'grid grid-cols-1 gap-3.5 p-4 md:grid-cols-2'
      "
    >
      <article
        v-for="proposal in store.visibleProposals"
        :key="proposal.name"
        class="cursor-pointer transition-colors hover:bg-mc-canvas-soft"
        :class="
          !store.isMobileViewport && store.settings.readerLayout === 'right'
            ? 'px-5 py-3.5'
            : 'rounded-[12px] border border-mc-hairline bg-mc-canvas p-4 hover:shadow-mc-1'
        "
        :data-testid="`proposal-card-${proposal.name}`"
        @click="store.openThread(proposal.thread_id)"
      >
        <div class="flex items-center justify-between gap-2">
          <Badge variant="subtle" theme="amber" :label="proposal.op_kind" />
          <span class="text-[11.5px] text-mc-ink-faint">
            by {{ proposal.proposer_user }} ({{ proposal.via }})
          </span>
        </div>

        <p class="mt-2 text-[13.5px] mc-w-display text-mc-ink">
          {{ describeOp(proposal.op_kind, proposal.args) }}
        </p>

        <p v-if="proposal.rationale" class="mt-1 text-[12.5px] text-mc-ink-mute">
          {{ proposal.rationale }}
        </p>

        <div
          v-if="previewDraftBody(proposal.args)"
          class="mt-2.5 rounded-[8px] border border-mc-hairline bg-mc-canvas-soft px-3 py-2 text-[12.5px] text-mc-ink"
        >
          {{ previewDraftBody(proposal.args) }}
        </div>

        <div class="mt-3 flex items-center gap-2">
          <button
            type="button"
            class="inline-flex items-center gap-1.5 rounded-[8px] bg-mc-teal-deep px-3 py-1.5 text-[12px] mc-w-cap leading-none text-white transition-colors hover:bg-mc-teal-mid"
            :data-testid="`accept-proposal-${proposal.name}`"
            @click.stop="store.decideProposal(proposal.name, 'accept')"
          >
            <Check class="h-3.5 w-3.5" />
            Accept <kbd class="mc-key-dark ml-1">y</kbd>
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-1.5 rounded-[8px] border border-mc-hairline-dark bg-mc-canvas px-3 py-1.5 text-[12px] mc-w-cap leading-none text-mc-ink transition-colors hover:bg-mc-canvas-soft"
            :data-testid="`reject-proposal-${proposal.name}`"
            @click.stop="store.decideProposal(proposal.name, 'reject', 'Rejected in Proposal Lane')"
          >
            <X class="h-3.5 w-3.5" />
            Reject <kbd class="mc-key ml-1">n</kbd>
          </button>
        </div>
      </article>
    </div>
  </section>
</template>
