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
    class="flex h-full flex-col bg-white"
    :class="
      !store.isMobileViewport && store.settings.readerLayout === 'right'
        ? 'w-[420px] shrink-0 border-r border-[#e5e5e0]'
        : 'w-full min-h-0 flex-1'
    "
    data-testid="proposal-lane"
  >
    <div class="flex items-center justify-between border-b border-[#e5e5e0] px-4 py-3">
      <div>
        <h2 class="text-[14px] font-semibold text-[#141413]">Agent Proposal Lane</h2>
        <p class="text-[12px] text-[#5c5c57]">
          Review agent diffs before applying. Press <kbd class="mc-key">y</kbd> to accept or
          <kbd class="mc-key">n</kbd> to reject.
        </p>
      </div>
    </div>

    <div
      v-if="store.visibleProposals.length === 0"
      class="flex flex-1 items-center justify-center px-6 text-center text-[#5c5c57]"
      data-testid="empty-proposals"
    >
      No pending agent proposals.
    </div>

    <div
      v-else
      class="flex-1 overflow-y-auto"
      :class="
        !store.isMobileViewport && store.settings.readerLayout === 'right'
          ? 'divide-y divide-[#efefe9]'
          : 'grid grid-cols-1 gap-3 p-3.5 md:grid-cols-2'
      "
    >
      <article
        v-for="proposal in store.visibleProposals"
        :key="proposal.name"
        class="hover:bg-[#fafaf8]"
        :class="
          !store.isMobileViewport && store.settings.readerLayout === 'right'
            ? 'px-4 py-3'
            : 'rounded-md border border-[#e5e5e0] bg-white p-3.5'
        "
        :data-testid="`proposal-card-${proposal.name}`"
        @click="store.openThread(proposal.thread_id)"
      >
        <div class="flex items-center justify-between gap-2">
          <Badge variant="subtle" theme="amber" :label="proposal.op_kind" />
          <span class="text-[11px] text-[#7a7a74]">
            by {{ proposal.proposer_user }} ({{ proposal.via }})
          </span>
        </div>

        <p class="mt-1.5 text-[13px] font-medium text-[#141413]">
          {{ describeOp(proposal.op_kind, proposal.args) }}
        </p>

        <p v-if="proposal.rationale" class="mt-1 text-[12px] text-[#5c5c57]">
          {{ proposal.rationale }}
        </p>

        <div
          v-if="previewDraftBody(proposal.args)"
          class="mt-2 rounded border border-[#e5e5e0] bg-[#fafaf8] px-2.5 py-1.5 text-[12px] text-[#2e2e2b]"
        >
          {{ previewDraftBody(proposal.args) }}
        </div>

        <div class="mt-2.5 flex items-center gap-2">
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-md bg-[#15803d] px-2.5 py-1 text-[12px] font-medium text-white hover:bg-[#166534]"
            :data-testid="`accept-proposal-${proposal.name}`"
            @click.stop="store.decideProposal(proposal.name, 'accept')"
          >
            <Check class="h-3.5 w-3.5" />
            Accept <kbd class="mc-key ml-1">y</kbd>
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-md border border-[#d6d6d0] bg-white px-2.5 py-1 text-[12px] text-[#444440] hover:bg-[#f6f6f3]"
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
