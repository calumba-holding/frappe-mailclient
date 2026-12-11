<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();
const query = ref<string>("");
const selectedIndex = ref<number>(0);
const inputRef = ref<HTMLInputElement | null>(null);

interface PaletteCommand {
  readonly id: string;
  readonly label: string;
  readonly shortcut?: string;
  readonly run: () => void | Promise<void>;
}

const commands = computed<PaletteCommand[]>(() => {
  const tid = store.selectedThreadId;
  const list: PaletteCommand[] = [
    { id: "compose", label: "Compose new message", shortcut: "c", run: () => store.openReplyComposer() },
    { id: "go-inbox", label: "Go to Inbox", shortcut: "g i", run: () => { store.activeFolder = "inbox"; } },
    { id: "go-proposals", label: "Go to Agent Proposal Lane", shortcut: "g p", run: () => { store.activeFolder = "proposals"; } },
    { id: "go-todos", label: "Go to Assigned ToDos", shortcut: "g t", run: () => { store.activeFolder = "todos"; } },
    { id: "go-snoozed", label: "Go to Snoozed", shortcut: "g z", run: () => { store.activeFolder = "snoozed"; } },
    { id: "go-archive", label: "Go to Archive", run: () => { store.activeFolder = "archived"; } },
    { id: "open-settings", label: "Open App Settings & Feature Flags", shortcut: ",", run: () => { store.showSettingsDialog = true; } },
    { id: "layout-bottom", label: "Reading pane: Bottom split", shortcut: "v", run: () => { store.updateSettings({ readerLayout: "bottom" }); } },
    { id: "layout-modal", label: "Reading pane: Open as Modal", run: () => { store.updateSettings({ readerLayout: "modal" }); } },
    { id: "layout-right", label: "Reading pane: Right split", run: () => { store.updateSettings({ readerLayout: "right" }); } },
  ];
  if (tid) {
    list.push(
      { id: "forward", label: "Forward message", shortcut: "f", run: () => store.openForwardComposer(tid) },
      { id: "archive", label: "Archive conversation(s)", shortcut: "e", run: () => store.runBulkTriage("archive") },
      {
        id: "snooze",
        label: "Snooze conversation",
        shortcut: "h",
        run: () => {
          store.snoozeMode = "snooze";
          store.showSnoozeDialog = true;
        },
      },
      {
        id: "reminder",
        label: "Set Reply Reminder (No reply yet)",
        shortcut: "H",
        run: () => {
          store.snoozeMode = "reply_reminder";
          store.showSnoozeDialog = true;
        },
      },
      { id: "link", label: "Link Frappe DocType to Activity Log", shortcut: "l", run: () => { store.showLinkDialog = true; } },
      { id: "todo", label: "Assign ToDo / Agent Handoff", shortcut: "t", run: () => { store.showTodoDialog = true; } },
      { id: "trash", label: "Move conversation(s) to Trash", shortcut: "#", run: () => store.runBulkTriage("trash") },
    );
    for (const verb of store.activeVerbs) {
      list.push({
        id: `verb:${verb.doctype}:${verb.docname}:${verb.verb}`,
        label: `DocType action: ${verb.label}`,
        run: () => store.executeVerb(tid, verb),
      });
    }
  }
  const needle = query.value.trim().toLowerCase();
  if (!needle) return list;
  return list.filter((c) => c.label.toLowerCase().includes(needle));
});

watch(
  () => store.showCommandPalette,
  async (open) => {
    if (open) {
      query.value = "";
      selectedIndex.value = 0;
      await nextTick();
      inputRef.value?.focus();
    }
  },
);

function executeSelected(idx?: number): void {
  const target = commands.value[idx ?? selectedIndex.value];
  if (!target) return;
  store.showCommandPalette = false;
  void target.run();
}
</script>

<template>
  <div
    v-if="store.showCommandPalette"
    class="fixed inset-0 z-50 flex items-start justify-center bg-black/25 px-3 pt-16 md:pt-24"
    data-testid="command-palette"
    @click.self="store.showCommandPalette = false"
  >
    <div class="w-full max-w-[520px] overflow-hidden rounded-lg border border-[#d6d6d0] bg-white shadow-2xl">
      <div class="border-b border-[#e5e5e0] px-3.5 py-2.5">
        <input
          ref="inputRef"
          v-model="query"
          type="text"
          placeholder="Type a command or DocType action..."
          class="w-full text-[13.5px] text-[#141413] placeholder:text-[#7a7a74] focus:outline-none"
          data-testid="command-palette-input"
          @keydown.down.prevent="selectedIndex = Math.min(commands.length - 1, selectedIndex + 1)"
          @keydown.up.prevent="selectedIndex = Math.max(0, selectedIndex - 1)"
          @keydown.enter.prevent="executeSelected()"
          @keydown.escape.prevent="store.showCommandPalette = false"
        />
      </div>
      <ul class="max-h-[320px] divide-y divide-[#f2f2ee] overflow-y-auto">
        <li
          v-for="(cmd, idx) in commands"
          :key="cmd.id"
          class="flex cursor-pointer items-center justify-between px-3.5 py-2 text-[13px]"
          :class="idx === selectedIndex ? 'bg-[#eff6ff] text-[#1d4ed8]' : 'text-[#141413] hover:bg-[#fafaf8]'"
          :data-testid="`palette-cmd-${cmd.id}`"
          @click="executeSelected(idx)"
        >
          <span>{{ cmd.label }}</span>
          <kbd v-if="cmd.shortcut" class="mc-key">{{ cmd.shortcut }}</kbd>
        </li>
      </ul>
    </div>
  </div>
</template>
