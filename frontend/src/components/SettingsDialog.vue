<script setup lang="ts">
import { Columns2, PanelBottom, RotateCcw, SquareStack, X } from "lucide-vue-next";
import { useMailStore } from "@/stores/mail";
import type { ReaderLayoutMode } from "@/client/types";

const store = useMailStore();

interface LayoutOption {
  readonly id: ReaderLayoutMode;
  readonly title: string;
  readonly description: string;
}

const layoutOptions: readonly LayoutOption[] = [
  {
    id: "bottom",
    title: "Bottom pane",
    description: "Full-width message list on top, reading pane below with resizable split.",
  },
  {
    id: "modal",
    title: "Modal overlay",
    description: "Full-height inbox list. Opening a conversation displays it in a focused modal.",
  },
  {
    id: "right",
    title: "Right pane",
    description: "Classic side-by-side column split between list and conversation reader.",
  },
];

interface FlagOption {
  readonly key: "compactListRows" | "showContextLens" | "showKeyboardHints";
  readonly title: string;
  readonly description: string;
}

const flagOptions: readonly FlagOption[] = [
  {
    key: "compactListRows",
    title: "Compact single-line rows",
    description: "Dense Superhuman-style rows in bottom and modal layouts for faster scanning.",
  },
  {
    key: "showContextLens",
    title: "Frappe Context Lens sidebar",
    description: "Show linked DocTypes, workflow verbs, and assigned ToDos alongside the reader.",
  },
  {
    key: "showKeyboardHints",
    title: "Keyboard shortcut keycaps",
    description: "Display inline keycap hints on folders and navigation controls.",
  },
];

function toggleFlag(key: FlagOption["key"]): void {
  store.updateSettings({ [key]: !store.settings[key] });
}
</script>

<template>
  <div
    v-if="store.showSettingsDialog"
    class="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4"
    data-testid="settings-dialog"
    @click.self="store.showSettingsDialog = false"
  >
    <div class="flex max-h-[86vh] w-full max-w-lg flex-col overflow-hidden rounded-lg border border-[#e5e5e0] bg-white shadow-xl">
      <div class="flex shrink-0 items-center justify-between border-b border-[#e5e5e0] px-5 py-3.5">
        <div>
          <h2 class="text-[14.5px] font-semibold text-[#141413]">App Settings &amp; Feature Flags</h2>
          <p class="text-[12px] text-[#5c5c57]">
            Saved for {{ store.currentUser }} · Shortcut <kbd class="mc-key">,</kbd>
          </p>
        </div>
        <button
          type="button"
          class="rounded p-1 text-[#5c5c57] hover:bg-[#f0f0ec]"
          aria-label="Close settings"
          data-testid="settings-close"
          @click="store.showSettingsDialog = false"
        >
          <X class="h-4 w-4" />
        </button>
      </div>

      <div class="flex-1 space-y-5 overflow-y-auto px-5 py-4">
        <section>
          <div class="flex items-center justify-between">
            <h3 class="text-[12.5px] font-semibold text-[#141413]">Reading pane placement</h3>
            <span class="text-[11px] text-[#7a7a74]">Shortcut: <kbd class="mc-key">v</kbd></span>
          </div>
          <div class="mt-2.5 grid grid-cols-3 gap-2">
            <button
              v-for="opt in layoutOptions"
              :key="opt.id"
              type="button"
              class="flex flex-col items-start rounded-md border p-3 text-left transition-colors"
              :class="
                store.settings.readerLayout === opt.id
                  ? 'border-[#1d4ed8] bg-[#eff6ff]'
                  : 'border-[#e5e5e0] bg-white hover:border-[#cfcfc8] hover:bg-[#fafaf8]'
              "
              :data-testid="`setting-layout-${opt.id}`"
              @click="store.updateSettings({ readerLayout: opt.id })"
            >
              <PanelBottom
                v-if="opt.id === 'bottom'"
                class="h-4 w-4"
                :class="store.settings.readerLayout === opt.id ? 'text-[#1d4ed8]' : 'text-[#5c5c57]'"
              />
              <SquareStack
                v-else-if="opt.id === 'modal'"
                class="h-4 w-4"
                :class="store.settings.readerLayout === opt.id ? 'text-[#1d4ed8]' : 'text-[#5c5c57]'"
              />
              <Columns2
                v-else
                class="h-4 w-4"
                :class="store.settings.readerLayout === opt.id ? 'text-[#1d4ed8]' : 'text-[#5c5c57]'"
              />
              <span class="mt-2 text-[12.5px] font-medium text-[#141413]">{{ opt.title }}</span>
              <span class="mt-0.5 text-[11px] leading-snug text-[#5c5c57]">{{ opt.description }}</span>
            </button>
          </div>
        </section>

        <section class="border-t border-[#efefe9] pt-4" data-testid="settings-accounts-section">
          <div class="flex items-center justify-between gap-2">
            <h3 class="text-[12.5px] font-semibold text-[#141413]">Email accounts</h3>
            <div class="flex items-center gap-2 text-[11px] text-[#7a7a74]">
              <span class="tabular-nums">
                {{ store.enabledAccounts.length }} of {{ store.accounts.length }} active
              </span>
              <button
                v-if="store.disabledAccounts.length > 0"
                type="button"
                class="font-medium text-[#1d4ed8] hover:underline"
                data-testid="settings-enable-all-accounts"
                @click="store.enableAllAccounts()"
              >
                Enable all
              </button>
            </div>
          </div>
          <p class="mt-0.5 text-[11.5px] text-[#5c5c57]">
            Disable accounts for Frappe Mail only. Global Frappe Email Account settings stay unchanged.
          </p>

          <div
            v-if="store.accounts.length === 0"
            class="mt-2.5 rounded-md border border-[#efefe9] bg-[#fafaf8] px-3 py-2 text-[12px] text-[#5c5c57]"
          >
            No Frappe Email Accounts are assigned to {{ store.currentUser }}.
          </div>

          <div v-else class="mt-2.5 divide-y divide-[#efefe9]">
            <div
              v-for="acct in store.accounts"
              :key="acct.name"
              class="flex items-center justify-between gap-4 py-2.5 first:pt-0 last:pb-0"
              :data-testid="`setting-account-row-${acct.name}`"
            >
              <div class="min-w-0">
                <div class="flex items-center gap-1.5">
                  <span
                    class="truncate text-[12.5px] font-medium"
                    :class="acct.enabled_in_mailclient ? 'text-[#141413]' : 'text-[#7a7a74] line-through'"
                  >
                    {{ acct.label }}
                  </span>
                  <span
                    v-if="acct.default_incoming"
                    class="text-[11px] text-[#7a7a74]"
                  >
                    · Default
                  </span>
                  <span
                    v-else-if="!acct.enable_incoming && !acct.enable_outgoing"
                    class="text-[11px] text-[#7a7a74]"
                  >
                    · Inactive in Frappe
                  </span>
                </div>
                <div class="truncate text-[11.5px] text-[#5c5c57]">{{ acct.email_id }}</div>
              </div>
              <button
                type="button"
                role="switch"
                :aria-checked="acct.enabled_in_mailclient"
                :aria-label="`Toggle ${acct.label} in Frappe Mail`"
                class="relative inline-flex h-5 w-9 shrink-0 items-center rounded-full"
                :class="acct.enabled_in_mailclient ? 'bg-[#1d4ed8]' : 'bg-[#d6d6d0]'"
                :data-testid="`setting-account-${acct.name}`"
                @click="store.toggleAccountEnabled(acct.name)"
              >
                <span
                  class="inline-block h-3.5 w-3.5 rounded-full bg-white shadow"
                  :class="acct.enabled_in_mailclient ? 'translate-x-4.5' : 'translate-x-1'"
                />
              </button>
            </div>
          </div>
        </section>

        <section class="border-t border-[#efefe9] pt-4">
          <h3 class="text-[12.5px] font-semibold text-[#141413]">Feature flags</h3>
          <div class="mt-2.5 divide-y divide-[#efefe9]">
            <div
              v-for="flag in flagOptions"
              :key="flag.key"
              class="flex items-center justify-between gap-4 py-2.5 first:pt-0 last:pb-0"
            >
              <div>
                <div class="text-[12.5px] font-medium text-[#141413]">{{ flag.title }}</div>
                <div class="text-[11.5px] text-[#5c5c57]">{{ flag.description }}</div>
              </div>
              <button
                type="button"
                role="switch"
                :aria-checked="store.settings[flag.key]"
                class="relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors"
                :class="store.settings[flag.key] ? 'bg-[#1d4ed8]' : 'bg-[#d6d6d0]'"
                :data-testid="`setting-flag-${flag.key}`"
                @click="toggleFlag(flag.key)"
              >
                <span
                  class="inline-block h-3.5 w-3.5 rounded-full bg-white shadow transition-transform"
                  :class="store.settings[flag.key] ? 'translate-x-4.5' : 'translate-x-1'"
                />
              </button>
            </div>
          </div>
        </section>
      </div>

      <div class="flex shrink-0 items-center justify-between border-t border-[#e5e5e0] bg-[#fafaf8] px-5 py-3">
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-md border border-[#d6d6d0] bg-white px-2.5 py-1 text-[12px] text-[#444440] hover:bg-[#f0f0ec]"
          data-testid="settings-reset"
          @click="store.resetSettings()"
        >
          <RotateCcw class="h-3.5 w-3.5" />
          <span>Reset defaults</span>
        </button>
        <button
          type="button"
          class="rounded-md bg-[#141413] px-3.5 py-1.5 text-[12px] font-medium text-white hover:bg-[#2a2a28]"
          @click="store.showSettingsDialog = false"
        >
          Done
        </button>
      </div>
    </div>
  </div>
</template>
