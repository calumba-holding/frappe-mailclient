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
    <div class="w-full max-w-lg overflow-hidden rounded-lg border border-[#e5e5e0] bg-white shadow-xl">
      <div class="flex items-center justify-between border-b border-[#e5e5e0] px-5 py-3.5">
        <div>
          <h2 class="text-[14.5px] font-semibold text-[#141413]">App Settings &amp; Feature Flags</h2>
          <p class="text-[12px] text-[#5c5c57]">
            Saved per user ({{ store.currentUser }}). Press <kbd class="mc-key">,</kbd> anytime to open.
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

      <div class="space-y-5 px-5 py-4">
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

      <div class="flex items-center justify-between border-t border-[#e5e5e0] bg-[#fafaf8] px-5 py-3">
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
