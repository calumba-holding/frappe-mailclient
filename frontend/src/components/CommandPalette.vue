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
    { id: "compose", label: "Compose new message", shortcut: "c", run: () => store.openNewComposer() },
    { id: "go-inbox", label: "Go to Inbox", shortcut: "g i", run: () => { store.activeFolder = "inbox"; } },
    { id: "go-sent", label: "Go to Sent", shortcut: "g s", run: () => { store.activeFolder = "sent"; } },
    { id: "go-junk", label: "Go to Spam", shortcut: "g j", run: () => { store.activeFolder = "junk"; } },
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
    class="fixed inset-0 z-50 flex items-start justify-center bg-mc-primary-deep/40 px-3 pt-16 md:pt-24"
    data-testid="command-palette"
    @click.self="store.showCommandPalette = false"
  >
    <div class="w-full max-w-[540px] overflow-hidden rounded-[16px] border border-mc-hairline bg-mc-canvas shadow-mc-2">
      <div class="border-b border-mc-hairline px-4 py-3">
        <input
          ref="inputRef"
          v-model="query"
          type="text"
          placeholder="Type a command or DocType action..."
          class="w-full bg-transparent text-[14px] text-mc-ink placeholder:text-mc-ink-faint focus:outline-none"
          data-testid="command-palette-input"
          @keydown.down.prevent="selectedIndex = Math.min(commands.length - 1, selectedIndex + 1)"
          @keydown.up.prevent="selectedIndex = Math.max(0, selectedIndex - 1)"
          @keydown.enter.prevent="executeSelected()"
          @keydown.escape.prevent="store.showCommandPalette = false"
        />
      </div>
      <ul class="max-h-[340px] divide-y divide-mc-hairline-subtle overflow-y-auto p-1.5">
        <li
          v-for="(cmd, idx) in commands"
          :key="cmd.id"
          class="flex cursor-pointer items-center justify-between rounded-[8px] px-3 py-2 text-[13px] transition-colors"
          :class="
            idx === selectedIndex
              ? 'bg-mc-primary-soft mc-w-display text-mc-primary'
              : 'text-mc-ink hover:bg-mc-canvas-soft'
          "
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
