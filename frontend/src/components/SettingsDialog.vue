<script setup lang="ts">
import { computed, reactive, ref, watch } from "vue";
import {
  Columns2,
  FolderSync,
  Layers,
  Mail,
  PanelBottom,
  Pencil,
  Plus,
  RefreshCw,
  RotateCcw,
  SlidersHorizontal,
  SquareStack,
  Trash2,
  X,
} from "lucide-vue-next";
import { matchesCustomSplit, useMailStore } from "@/stores/mail";
import type {
  CustomSplitInbox,
  ImapSyncConfig,
  ImapSyncMode,
  ReaderLayoutMode,
  SettingsTab,
} from "@/client/types";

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
  readonly key: "enableSplitInbox" | "compactListRows" | "showContextLens" | "showKeyboardHints";
  readonly title: string;
  readonly description: string;
}

const flagOptions: readonly FlagOption[] = [
  {
    key: "enableSplitInbox",
    title: "Split Inbox tabs",
    description: "Show Primary, Updates, Forums, Promotions, and custom split tabs above the inbox.",
  },
  {
    key: "compactListRows",
    title: "Compact single-line rows",
    description: "Dense single-line rows in bottom and modal layouts for faster scanning.",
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

const builtInSplits: readonly { readonly id: string; readonly title: string; readonly description: string }[] = [
  { id: "primary", title: "Primary", description: "Direct human and customer conversations." },
  { id: "updates", title: "Updates", description: "Automated notifications, invoices, CI, and alerts." },
  { id: "forums", title: "Forums", description: "Mailing lists and group threads." },
  { id: "promotions", title: "Promotions", description: "Newsletters and marketing campaigns." },
];

const showSplitForm = ref<boolean>(false);
const editingSplitId = ref<string | null>(null);
const formName = ref<string>("");
const formSenders = ref<string>("");
const formKeywords = ref<string>("");
const formAccounts = ref<string[]>([]);
const formUnreadOnly = ref<boolean>(false);
const formImapFolder = ref<string>("");
const formError = ref<string>("");

interface EditableImapConfig {
  mode: ImapSyncMode;
  inbox_folder: string;
  archive_folder: string;
  trash_folder: string;
  snoozed_folder: string;
  updates_folder: string;
  forums_folder: string;
  promotions_folder: string;
  delimiter: string;
  last_synced_folders: string[];
}

const imapDrafts = reactive<Record<string, EditableImapConfig>>({});
const detectingImapAccount = ref<string | null>(null);
const savingImapAccount = ref<string | null>(null);

function makeEditableImap(cfg: ImapSyncConfig | undefined): EditableImapConfig {
  return {
    mode: cfg?.mode ?? "flags_and_triage",
    inbox_folder: cfg?.inbox_folder ?? "INBOX",
    archive_folder: cfg?.archive_folder ?? "",
    trash_folder: cfg?.trash_folder ?? "",
    snoozed_folder: cfg?.snoozed_folder ?? "",
    updates_folder: cfg?.split_folders.updates ?? "",
    forums_folder: cfg?.split_folders.forums ?? "",
    promotions_folder: cfg?.split_folders.promotions ?? "",
    delimiter: cfg?.delimiter ?? "/",
    last_synced_folders: [...(cfg?.last_synced_folders ?? [])],
  };
}

function getImapDraft(accountName: string): EditableImapConfig {
  if (!imapDrafts[accountName]) {
    imapDrafts[accountName] = makeEditableImap(store.imapSyncConfigs[accountName]);
  }
  return imapDrafts[accountName];
}

watch(
  () => [store.showSettingsDialog, store.imapSyncConfigs] as const,
  () => {
    for (const acct of store.accounts) {
      imapDrafts[acct.name] = makeEditableImap(store.imapSyncConfigs[acct.name]);
    }
  },
  { immediate: true, deep: true },
);

const allKnownImapFolders = computed<string[]>(() => {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const cfg of Object.values(store.imapSyncConfigs)) {
    for (const folder of cfg.last_synced_folders) {
      const key = folder.toLowerCase();
      if (!seen.has(key)) {
        seen.add(key);
        out.push(folder);
      }
    }
  }
  return out;
});

async function handleDetectImap(accountName: string): Promise<void> {
  detectingImapAccount.value = accountName;
  try {
    const res = await store.discoverImapFolders(accountName);
    if (res) {
      const draft = getImapDraft(accountName);
      draft.inbox_folder = res.suggested.inbox_folder;
      draft.archive_folder = res.suggested.archive_folder;
      draft.trash_folder = res.suggested.trash_folder;
      draft.snoozed_folder = res.suggested.snoozed_folder;
      draft.delimiter = res.delimiter;
      draft.last_synced_folders = [...res.folders];
    }
  } finally {
    detectingImapAccount.value = null;
  }
}

async function handleSaveImap(accountName: string): Promise<void> {
  const draft = getImapDraft(accountName);
  savingImapAccount.value = accountName;
  try {
    await store.saveImapSyncConfig(accountName, {
      mode: draft.mode,
      inbox_folder: draft.inbox_folder.trim() || "INBOX",
      archive_folder: draft.archive_folder.trim() || "Archive",
      trash_folder: draft.trash_folder.trim() || "Trash",
      snoozed_folder: draft.snoozed_folder.trim() || "Snoozed",
      split_folders: {
        updates: draft.updates_folder.trim(),
        forums: draft.forums_folder.trim(),
        promotions: draft.promotions_folder.trim(),
      },
      delimiter: draft.delimiter || "/",
      last_synced_folders: draft.last_synced_folders,
    });
  } finally {
    savingImapAccount.value = null;
  }
}

function parseCsv(raw: string): string[] {
  return raw
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
}

function openNewSplitForm(): void {
  editingSplitId.value = null;
  formName.value = "";
  formSenders.value = "";
  formKeywords.value = "";
  formAccounts.value = [];
  formUnreadOnly.value = false;
  formImapFolder.value = "";
  formError.value = "";
  showSplitForm.value = true;
}

function openEditSplitForm(split: CustomSplitInbox): void {
  editingSplitId.value = split.id;
  formName.value = split.name;
  formSenders.value = split.senders.join(", ");
  formKeywords.value = split.keywords.join(", ");
  formAccounts.value = [...split.accounts];
  formUnreadOnly.value = split.unreadOnly;
  formImapFolder.value = split.imapFolder;
  formError.value = "";
  showSplitForm.value = true;
}

function cancelSplitForm(): void {
  showSplitForm.value = false;
  editingSplitId.value = null;
  formError.value = "";
}

function toggleFormAccount(accountName: string): void {
  if (formAccounts.value.includes(accountName)) {
    formAccounts.value = formAccounts.value.filter((name) => name !== accountName);
  } else {
    formAccounts.value = [...formAccounts.value, accountName];
  }
}

const draftRulePreviewCount = computed<number>(() => {
  const senders = parseCsv(formSenders.value);
  const keywords = parseCsv(formKeywords.value);
  const candidate: CustomSplitInbox = {
    id: "preview",
    name: formName.value || "Preview",
    enabled: true,
    senders,
    keywords,
    accounts: formAccounts.value,
    unreadOnly: formUnreadOnly.value,
    imapFolder: formImapFolder.value.trim(),
  };
  return store.conversations.filter(
    (row) =>
      row.folder_state === "inbox" &&
      store.isAccountEnabled(row.email_account) &&
      matchesCustomSplit(row, candidate),
  ).length;
});

function saveSplitForm(): void {
  const name = formName.value.trim();
  if (!name) {
    formError.value = "Enter a name for this Split Inbox.";
    return;
  }
  const senders = parseCsv(formSenders.value);
  const keywords = parseCsv(formKeywords.value);
  const imapFolder = formImapFolder.value.trim();
  if (
    senders.length === 0 &&
    keywords.length === 0 &&
    formAccounts.value.length === 0 &&
    !formUnreadOnly.value &&
    !imapFolder
  ) {
    formError.value = "Add at least one rule (sender, keyword, account, unread filter, or IMAP folder).";
    return;
  }
  if (editingSplitId.value) {
    store.updateCustomSplit(editingSplitId.value, {
      name,
      senders,
      keywords,
      accounts: formAccounts.value,
      unreadOnly: formUnreadOnly.value,
      imapFolder,
    });
  } else {
    store.addCustomSplit({
      name,
      enabled: true,
      senders,
      keywords,
      accounts: formAccounts.value,
      unreadOnly: formUnreadOnly.value,
      imapFolder,
    });
  }
  cancelSplitForm();
}

function describeSplitRules(split: CustomSplitInbox): string {
  const parts: string[] = [];
  if (split.senders.length > 0) parts.push(`From: ${split.senders.join(", ")}`);
  if (split.keywords.length > 0) parts.push(`Keywords: ${split.keywords.join(", ")}`);
  if (split.accounts.length > 0) parts.push(`Accounts: ${split.accounts.join(", ")}`);
  if (split.unreadOnly) parts.push("Unread only");
  if (split.imapFolder) parts.push(`IMAP: ${split.imapFolder}`);
  return parts.join(" · ") || "Matches all inbox mail";
}

function toggleFlag(key: FlagOption["key"]): void {
  store.updateSettings({ [key]: !store.settings[key] });
}

function setTab(tab: SettingsTab): void {
  store.settingsTab = tab;
}
</script>

<template>
  <div
    v-if="store.showSettingsDialog"
    class="fixed inset-0 z-50 flex items-center justify-center bg-mc-primary-deep/40 p-0 md:p-6"
    data-testid="settings-dialog"
    @click.self="store.showSettingsDialog = false"
  >
    <div
      class="flex h-dvh w-full flex-col overflow-hidden bg-mc-canvas text-mc-ink md:h-[82vh] md:max-h-[740px] md:max-w-[920px] md:rounded-[16px] md:border md:border-mc-hairline md:shadow-mc-2"
    >
      <div class="flex shrink-0 items-center justify-between border-b border-mc-hairline px-4 py-3.5 md:px-6 md:py-4">
        <div class="min-w-0">
          <h2 class="text-[18px] mc-w-display leading-[1.2] tracking-[-0.02em] text-mc-ink">
            App Settings &amp; Feature Flags
          </h2>
          <p class="mt-0.5 truncate text-[12.5px] text-mc-ink-mute">
            Saved for {{ store.currentUser }}<span class="hidden md:inline"> · Shortcut <kbd class="mc-key">,</kbd></span>
          </p>
        </div>
        <button
          type="button"
          class="rounded-[8px] p-1.5 text-mc-ink-mute hover:bg-mc-canvas-soft hover:text-mc-ink"
          aria-label="Close settings"
          data-testid="settings-close"
          @click="store.showSettingsDialog = false"
        >
          <X class="h-4 w-4" />
        </button>
      </div>

      <div class="flex min-h-0 flex-1 flex-col overflow-hidden md:flex-row">
        <nav
          class="w-full shrink-0 border-b border-mc-hairline bg-mc-canvas-soft p-2.5 md:w-[220px] md:border-b-0 md:border-r md:p-3.5"
          aria-label="Settings categories"
        >
          <div class="flex gap-1 overflow-x-auto no-scrollbar md:block md:space-y-1">
            <button
              type="button"
              class="flex shrink-0 items-center justify-between gap-2 rounded-[8px] px-3 py-2 text-left text-[13px] transition-colors md:w-full"
              :class="
                store.settingsTab === 'general'
                  ? 'bg-mc-primary mc-w-display text-white'
                  : 'text-mc-ink-mute hover:bg-mc-hairline/50 hover:text-mc-ink'
              "
              data-testid="settings-tab-general"
              @click="setTab('general')"
            >
              <span class="flex items-center gap-2">
                <SlidersHorizontal
                  class="h-4 w-4"
                  :class="store.settingsTab === 'general' ? 'text-mc-violet-soft' : 'text-mc-ink-mute'"
                />
                <span>General</span>
              </span>
            </button>

            <button
              type="button"
              class="flex shrink-0 items-center justify-between gap-2 rounded-[8px] px-3 py-2 text-left text-[13px] transition-colors md:w-full"
              :class="
                store.settingsTab === 'accounts'
                  ? 'bg-mc-primary mc-w-display text-white'
                  : 'text-mc-ink-mute hover:bg-mc-hairline/50 hover:text-mc-ink'
              "
              data-testid="settings-tab-accounts"
              @click="setTab('accounts')"
            >
              <span class="flex items-center gap-2">
                <Mail
                  class="h-4 w-4"
                  :class="store.settingsTab === 'accounts' ? 'text-mc-violet-soft' : 'text-mc-ink-mute'"
                />
                <span>Email Accounts</span>
              </span>
              <span
                class="text-[11px] tabular-nums"
                :class="store.settingsTab === 'accounts' ? 'text-white/75' : 'text-mc-ink-faint'"
              >
                {{ store.enabledAccounts.length }}/{{ store.accounts.length }}
              </span>
            </button>

            <button
              type="button"
              class="flex shrink-0 items-center justify-between gap-2 rounded-[8px] px-3 py-2 text-left text-[13px] transition-colors md:w-full"
              :class="
                store.settingsTab === 'splits'
                  ? 'bg-mc-primary mc-w-display text-white'
                  : 'text-mc-ink-mute hover:bg-mc-hairline/50 hover:text-mc-ink'
              "
              data-testid="settings-tab-splits"
              @click="setTab('splits')"
            >
              <span class="flex items-center gap-2">
                <Layers
                  class="h-4 w-4"
                  :class="store.settingsTab === 'splits' ? 'text-mc-violet-soft' : 'text-mc-ink-mute'"
                />
                <span>Split Inboxes</span>
              </span>
              <span
                v-if="store.settings.customSplits.length > 0"
                class="rounded-[4px] px-1.5 py-0.5 text-[10.5px] mc-w-cap tabular-nums"
                :class="
                  store.settingsTab === 'splits'
                    ? 'bg-mc-violet-soft text-mc-primary'
                    : 'bg-mc-hairline text-mc-ink'
                "
              >
                {{ store.settings.customSplits.length }}
              </span>
            </button>
          </div>
        </nav>

        <div class="flex-1 overflow-y-auto px-4 py-4 md:px-7 md:py-6">
          <div v-if="store.settingsTab === 'general'" class="space-y-6">
            <section>
              <div class="flex items-center justify-between gap-2">
                <div>
                  <h3 class="text-[14.5px] mc-w-display tracking-[-0.015em] text-mc-ink">Reading pane placement</h3>
                  <p class="mt-0.5 text-[12.5px] text-mc-ink-mute">
                    Choose where opened conversations are displayed on desktop.
                  </p>
                </div>
                <span class="hidden shrink-0 text-[12px] text-mc-ink-faint md:inline">
                  Shortcut <kbd class="mc-key">v</kbd>
                </span>
              </div>
              <div class="mt-3.5 grid grid-cols-1 gap-3 md:grid-cols-3">
                <button
                  v-for="opt in layoutOptions"
                  :key="opt.id"
                  type="button"
                  class="flex flex-col items-start rounded-[12px] border p-4 text-left transition-colors"
                  :class="
                    store.settings.readerLayout === opt.id
                      ? 'border-mc-primary bg-mc-primary-soft'
                      : 'border-mc-hairline bg-mc-canvas hover:border-mc-hairline-dark/40 hover:bg-mc-canvas-soft'
                  "
                  :data-testid="`setting-layout-${opt.id}`"
                  @click="store.updateSettings({ readerLayout: opt.id })"
                >
                  <PanelBottom
                    v-if="opt.id === 'bottom'"
                    class="h-4 w-4"
                    :class="store.settings.readerLayout === opt.id ? 'text-mc-primary' : 'text-mc-ink-mute'"
                  />
                  <SquareStack
                    v-else-if="opt.id === 'modal'"
                    class="h-4 w-4"
                    :class="store.settings.readerLayout === opt.id ? 'text-mc-primary' : 'text-mc-ink-mute'"
                  />
                  <Columns2
                    v-else
                    class="h-4 w-4"
                    :class="store.settings.readerLayout === opt.id ? 'text-mc-primary' : 'text-mc-ink-mute'"
                  />
                  <span class="mt-2.5 text-[13.5px] mc-w-display text-mc-ink">{{ opt.title }}</span>
                  <span class="mt-1 text-[12px] leading-relaxed text-mc-ink-mute">{{ opt.description }}</span>
                </button>
              </div>
            </section>

            <section class="border-t border-mc-hairline-subtle pt-5">
              <h3 class="text-[14.5px] mc-w-display tracking-[-0.015em] text-mc-ink">Feature flags</h3>
              <div class="mt-3 divide-y divide-mc-hairline-subtle">
                <div
                  v-for="flag in flagOptions"
                  :key="flag.key"
                  class="flex items-center justify-between gap-6 py-3.5 first:pt-0 last:pb-0"
                >
                  <div>
                    <div class="text-[13.5px] mc-w-display text-mc-ink">{{ flag.title }}</div>
                    <div class="mt-0.5 text-[12.5px] text-mc-ink-mute">{{ flag.description }}</div>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    :aria-checked="store.settings[flag.key]"
                    class="relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors"
                    :class="store.settings[flag.key] ? 'bg-mc-primary' : 'bg-mc-hairline'"
                    :data-testid="`setting-flag-${flag.key}`"
                    @click="toggleFlag(flag.key)"
                  >
                    <span
                      class="inline-block h-3.5 w-3.5 rounded-full bg-white shadow-mc-1 transition-transform"
                      :class="store.settings[flag.key] ? 'translate-x-[18px]' : 'translate-x-1'"
                    />
                  </button>
                </div>
              </div>
            </section>
          </div>

          <section
            v-else-if="store.settingsTab === 'accounts'"
            data-testid="settings-accounts-section"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 class="text-[15px] mc-w-display tracking-[-0.015em] text-mc-ink">Email accounts</h3>
                <p class="mt-0.5 text-[12.5px] text-mc-ink-mute">
                  Disable accounts for Frappe Mail only. Global Frappe Email Account settings stay unchanged.
                </p>
              </div>
              <div class="flex shrink-0 items-center gap-3 text-[12.5px] text-mc-ink-mute">
                <span class="tabular-nums">
                  {{ store.enabledAccounts.length }} of {{ store.accounts.length }} active
                </span>
                <button
                  v-if="store.disabledAccounts.length > 0"
                  type="button"
                  class="mc-w-cap text-mc-primary underline underline-offset-2 hover:text-mc-primary-deep"
                  data-testid="settings-enable-all-accounts"
                  @click="store.enableAllAccounts()"
                >
                  Enable all
                </button>
              </div>
            </div>

            <div
              v-if="store.accounts.length === 0"
              class="mt-4 rounded-[12px] border border-mc-hairline bg-mc-canvas-soft px-4 py-3.5 text-[13px] text-mc-ink-mute"
            >
              No Frappe Email Accounts are assigned to {{ store.currentUser }}.
            </div>

            <div v-else class="mt-4 space-y-3">
              <div
                v-for="acct in store.accounts"
                :key="acct.name"
                class="overflow-hidden rounded-[12px] border border-mc-hairline bg-mc-canvas"
                :data-testid="`setting-account-row-${acct.name}`"
              >
                <div class="flex items-center justify-between gap-4 px-4 py-3.5">
                  <div class="min-w-0">
                    <div class="flex items-center gap-2">
                      <span
                        class="truncate text-[13.5px] mc-w-display"
                        :class="acct.enabled_in_mailclient ? 'text-mc-ink' : 'text-mc-ink-faint line-through'"
                      >
                        {{ acct.label }}
                      </span>
                      <span v-if="acct.default_incoming" class="text-[11.5px] text-mc-ink-faint">
                        · Default
                      </span>
                      <span
                        v-else-if="!acct.enable_incoming && !acct.enable_outgoing"
                        class="text-[11.5px] text-mc-ink-faint"
                      >
                        · Inactive in Frappe
                      </span>
                    </div>
                    <div class="mt-0.5 truncate text-[12.5px] text-mc-ink-mute">{{ acct.email_id }}</div>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    :aria-checked="acct.enabled_in_mailclient"
                    :aria-label="`Toggle ${acct.label} in Frappe Mail`"
                    class="relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors"
                    :class="acct.enabled_in_mailclient ? 'bg-mc-primary' : 'bg-mc-hairline'"
                    :data-testid="`setting-account-${acct.name}`"
                    @click="store.toggleAccountEnabled(acct.name)"
                  >
                    <span
                      class="inline-block h-3.5 w-3.5 rounded-full bg-white shadow-mc-1 transition-transform"
                      :class="acct.enabled_in_mailclient ? 'translate-x-[18px]' : 'translate-x-1'"
                    />
                  </button>
                </div>

                <div
                  v-if="acct.enabled_in_mailclient"
                  class="border-t border-mc-hairline-subtle bg-mc-canvas-soft px-4 py-3.5"
                >
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="flex items-center gap-2 text-[12.5px] mc-w-display text-mc-ink">
                      <FolderSync class="h-3.5 w-3.5 text-mc-ink-mute" />
                      <span>IMAP writeback</span>
                    </div>
                    <div class="flex flex-wrap items-center gap-2">
                      <select
                        v-model="getImapDraft(acct.name).mode"
                        class="w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-2.5 py-1.5 text-[12.5px] text-mc-ink focus:border-mc-primary focus:outline-none sm:w-auto"
                        :data-testid="`imap-mode-${acct.name}`"
                      >
                        <option value="flags_and_triage">Flags &amp; Archive / Trash / Snoozed</option>
                        <option value="full_with_splits">Full (incl. Split Inbox folders)</option>
                      </select>
                      <button
                        type="button"
                        class="inline-flex items-center gap-1 rounded-[8px] border border-mc-hairline-dark bg-mc-canvas px-2.5 py-1.5 text-[12px] mc-w-cap leading-none text-mc-ink hover:bg-mc-canvas-soft disabled:opacity-50"
                        :disabled="detectingImapAccount === acct.name"
                        :data-testid="`imap-detect-${acct.name}`"
                        @click="handleDetectImap(acct.name)"
                      >
                        <RefreshCw
                          class="h-3 w-3"
                          :class="detectingImapAccount === acct.name ? 'animate-spin' : ''"
                        />
                        <span>Detect folders</span>
                      </button>
                      <button
                        type="button"
                        class="rounded-[8px] bg-mc-primary px-3 py-1.5 text-[12px] mc-w-cap leading-none text-white hover:bg-mc-primary-deep disabled:opacity-50"
                        :disabled="savingImapAccount === acct.name"
                        :data-testid="`imap-save-${acct.name}`"
                        @click="handleSaveImap(acct.name)"
                      >
                        Save sync
                      </button>
                    </div>
                  </div>

                  <datalist :id="`imap-folders-${acct.name}`">
                    <option
                      v-for="folder in getImapDraft(acct.name).last_synced_folders"
                      :key="folder"
                      :value="folder"
                    />
                  </datalist>

                  <div class="mt-3 space-y-2.5">
                    <div class="grid grid-cols-1 gap-2.5 md:grid-cols-3">
                      <div>
                        <label class="block text-[11.5px] mc-w-display text-mc-ink-mute">Archive folder</label>
                        <input
                          v-model="getImapDraft(acct.name).archive_folder"
                          type="text"
                          :list="`imap-folders-${acct.name}`"
                          placeholder="Auto-detect"
                          class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-2.5 py-1.5 text-[12.5px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
                          :data-testid="`imap-archive-${acct.name}`"
                        />
                      </div>
                      <div>
                        <label class="block text-[11.5px] mc-w-display text-mc-ink-mute">Trash folder</label>
                        <input
                          v-model="getImapDraft(acct.name).trash_folder"
                          type="text"
                          :list="`imap-folders-${acct.name}`"
                          placeholder="Auto-detect"
                          class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-2.5 py-1.5 text-[12.5px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
                          :data-testid="`imap-trash-${acct.name}`"
                        />
                      </div>
                      <div>
                        <label class="block text-[11.5px] mc-w-display text-mc-ink-mute">Snoozed folder</label>
                        <input
                          v-model="getImapDraft(acct.name).snoozed_folder"
                          type="text"
                          :list="`imap-folders-${acct.name}`"
                          placeholder="Auto-detect"
                          class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-2.5 py-1.5 text-[12.5px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
                          :data-testid="`imap-snoozed-${acct.name}`"
                        />
                      </div>
                    </div>

                    <div
                      v-if="getImapDraft(acct.name).mode === 'full_with_splits'"
                      class="grid grid-cols-1 gap-2.5 border-t border-mc-hairline-subtle pt-2.5 md:grid-cols-3"
                    >
                      <div>
                        <label class="block text-[11.5px] mc-w-display text-mc-ink-mute">
                          Updates split folder (optional)
                        </label>
                        <input
                          v-model="getImapDraft(acct.name).updates_folder"
                          type="text"
                          :list="`imap-folders-${acct.name}`"
                          placeholder="e.g. Updates"
                          class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-2.5 py-1.5 text-[12.5px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
                        />
                      </div>
                      <div>
                        <label class="block text-[11.5px] mc-w-display text-mc-ink-mute">
                          Forums split folder (optional)
                        </label>
                        <input
                          v-model="getImapDraft(acct.name).forums_folder"
                          type="text"
                          :list="`imap-folders-${acct.name}`"
                          placeholder="e.g. Forums"
                          class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-2.5 py-1.5 text-[12.5px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
                        />
                      </div>
                      <div>
                        <label class="block text-[11.5px] mc-w-display text-mc-ink-mute">
                          Promotions split folder (optional)
                        </label>
                        <input
                          v-model="getImapDraft(acct.name).promotions_folder"
                          type="text"
                          :list="`imap-folders-${acct.name}`"
                          placeholder="e.g. Promotions"
                          class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-2.5 py-1.5 text-[12.5px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
                        />
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </section>

          <div
            v-else
            class="space-y-6"
            data-testid="settings-splits-section"
          >
            <div class="flex items-center justify-between gap-4 rounded-[12px] border border-mc-hairline bg-mc-canvas-soft px-4 py-4">
              <div>
                <h3 class="text-[14.5px] mc-w-display tracking-[-0.015em] text-mc-ink">Enable Split Inbox</h3>
                <p class="mt-0.5 text-[12.5px] text-mc-ink-mute">
                  Filter your Inbox into focused tabs above the message list. Turn off for one unified Inbox.
                </p>
              </div>
              <button
                type="button"
                role="switch"
                :aria-checked="store.settings.enableSplitInbox"
                class="relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors"
                :class="store.settings.enableSplitInbox ? 'bg-mc-primary' : 'bg-mc-hairline'"
                data-testid="setting-flag-enableSplitInbox-tab"
                @click="toggleFlag('enableSplitInbox')"
              >
                <span
                  class="inline-block h-3.5 w-3.5 rounded-full bg-white shadow-mc-1 transition-transform"
                  :class="store.settings.enableSplitInbox ? 'translate-x-[18px]' : 'translate-x-1'"
                />
              </button>
            </div>

            <section>
              <div class="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h3 class="text-[14.5px] mc-w-display tracking-[-0.015em] text-mc-ink">Custom Split Inboxes</h3>
                  <p class="mt-0.5 text-[12.5px] text-mc-ink-mute">
                    Create custom Inbox tabs filtered by sender/domain, subject keywords, email account, or unread state.
                  </p>
                </div>
                <button
                  v-if="!showSplitForm"
                  type="button"
                  class="inline-flex shrink-0 items-center gap-1.5 rounded-[8px] bg-mc-primary px-3.5 py-2 text-[12.5px] mc-w-cap leading-none text-white hover:bg-mc-primary-deep"
                  data-testid="new-custom-split-button"
                  @click="openNewSplitForm"
                >
                  <Plus class="h-3.5 w-3.5" />
                  <span>New split</span>
                </button>
              </div>

              <div
                v-if="showSplitForm"
                class="mt-3.5 rounded-[12px] border border-mc-hairline bg-mc-canvas-soft p-4"
                data-testid="custom-split-form"
              >
                <div class="flex items-center justify-between">
                  <h4 class="text-[13.5px] mc-w-display text-mc-ink">
                    {{ editingSplitId ? "Edit custom split" : "Create custom split" }}
                  </h4>
                  <span class="text-[12px] text-mc-ink-mute tabular-nums" data-testid="custom-split-preview-count">
                    Matches {{ draftRulePreviewCount }} in Inbox
                  </span>
                </div>

                <div class="mt-3 grid grid-cols-1 gap-3 md:grid-cols-2">
                  <div class="md:col-span-2">
                    <label class="block text-[12px] mc-w-display text-mc-ink" for="cs-name">
                      Split name
                    </label>
                    <input
                      id="cs-name"
                      v-model="formName"
                      type="text"
                      placeholder="e.g. VIP Customers, Invoices, GitHub"
                      class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2 text-[13px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
                      data-testid="custom-split-name"
                    />
                  </div>

                  <div>
                    <label class="block text-[12px] mc-w-display text-mc-ink" for="cs-senders">
                      Senders or domains (comma-separated)
                    </label>
                    <input
                      id="cs-senders"
                      v-model="formSenders"
                      type="text"
                      placeholder="e.g. @nordwerk.example, billing@"
                      class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2 text-[13px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
                      data-testid="custom-split-senders"
                    />
                  </div>

                  <div>
                    <label class="block text-[12px] mc-w-display text-mc-ink" for="cs-keywords">
                      Subject or snippet keywords (comma-separated)
                    </label>
                    <input
                      id="cs-keywords"
                      v-model="formKeywords"
                      type="text"
                      placeholder="e.g. invoice, SO-1042, urgent"
                      class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2 text-[13px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
                      data-testid="custom-split-keywords"
                    />
                  </div>

                  <div class="md:col-span-2">
                    <label class="block text-[12px] mc-w-display text-mc-ink" for="cs-imap-folder">
                      IMAP folder (optional — syncs with Stalwart / Apple Mail / iPhone)
                    </label>
                    <input
                      id="cs-imap-folder"
                      v-model="formImapFolder"
                      type="text"
                      list="all-known-imap-folders"
                      placeholder="Leave empty for view-only filter, or enter folder name e.g. Rechnungen"
                      class="mt-1 w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2 text-[13px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none"
                      data-testid="custom-split-imap-folder"
                    />
                    <datalist id="all-known-imap-folders">
                      <option v-for="folder in allKnownImapFolders" :key="folder" :value="folder" />
                    </datalist>
                  </div>
                </div>

                <div v-if="store.enabledAccounts.length > 0" class="mt-3.5">
                  <span class="block text-[12px] mc-w-display text-mc-ink">
                    Limit to Email Accounts (optional)
                  </span>
                  <div class="mt-1.5 flex flex-wrap gap-1.5">
                    <button
                      v-for="acct in store.enabledAccounts"
                      :key="acct.name"
                      type="button"
                      class="rounded-[8px] border px-2.5 py-1 text-[12px] transition-colors"
                      :class="
                        formAccounts.includes(acct.name)
                          ? 'border-mc-primary bg-mc-primary-soft mc-w-display text-mc-primary'
                          : 'border-mc-hairline bg-mc-canvas text-mc-ink-mute hover:border-mc-hairline-dark hover:text-mc-ink'
                      "
                      @click="toggleFormAccount(acct.name)"
                    >
                      {{ acct.label }}
                    </button>
                  </div>
                </div>

                <label class="mt-3.5 inline-flex cursor-pointer items-center gap-2 text-[12.5px] text-mc-ink">
                  <input
                    v-model="formUnreadOnly"
                    type="checkbox"
                    class="h-3.5 w-3.5 rounded-[4px] border-mc-hairline accent-[#1b1938]"
                    data-testid="custom-split-unread-only"
                  />
                  <span>Only include unread threads</span>
                </label>

                <p v-if="formError" class="mt-2 text-[12.5px] text-mc-danger">
                  {{ formError }}
                </p>

                <div class="mt-4 flex items-center justify-end gap-2">
                  <button
                    type="button"
                    class="rounded-[8px] border border-mc-hairline-dark bg-mc-canvas px-3.5 py-2 text-[12.5px] mc-w-cap leading-none text-mc-ink hover:bg-mc-canvas-soft"
                    @click="cancelSplitForm"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    class="rounded-[8px] bg-mc-primary px-4 py-2 text-[12.5px] mc-w-strong leading-none text-white hover:bg-mc-primary-deep"
                    data-testid="custom-split-save"
                    @click="saveSplitForm"
                  >
                    {{ editingSplitId ? "Update split" : "Save split" }}
                  </button>
                </div>
              </div>

              <div
                v-if="store.settings.customSplits.length === 0 && !showSplitForm"
                class="mt-3.5 rounded-[12px] border border-dashed border-mc-hairline bg-mc-canvas-soft px-4 py-5 text-center text-[13px] text-mc-ink-mute"
              >
                No custom split inboxes yet. Click <strong class="mc-w-display text-mc-ink">New split</strong> to group VIP senders, invoices, or specific accounts into their own tab.
              </div>

              <div
                v-else-if="store.settings.customSplits.length > 0"
                class="mt-3.5 divide-y divide-mc-hairline-subtle rounded-[12px] border border-mc-hairline bg-mc-canvas"
              >
                <div
                  v-for="split in store.settings.customSplits"
                  :key="split.id"
                  class="flex items-center justify-between gap-4 px-4 py-3.5"
                  :data-testid="`custom-split-row-${split.id}`"
                >
                  <div class="min-w-0">
                    <div class="flex items-center gap-2">
                      <span
                        class="truncate text-[13.5px] mc-w-display"
                        :class="split.enabled ? 'text-mc-ink' : 'text-mc-ink-faint line-through'"
                      >
                        {{ split.name }}
                      </span>
                      <span class="rounded-[4px] border border-mc-hairline bg-mc-canvas-soft px-1.5 py-0.5 text-[11px] tabular-nums text-mc-ink-mute">
                        {{ store.countForCustomSplit(split) }}
                      </span>
                    </div>
                    <div class="mt-0.5 truncate text-[12.5px] text-mc-ink-mute">
                      {{ describeSplitRules(split) }}
                    </div>
                  </div>
                  <div class="flex shrink-0 items-center gap-1.5">
                    <button
                      type="button"
                      class="rounded-[8px] p-1.5 text-mc-ink-mute hover:bg-mc-canvas-soft hover:text-mc-ink"
                      title="Edit split"
                      @click="openEditSplitForm(split)"
                    >
                      <Pencil class="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      class="rounded-[8px] p-1.5 text-mc-ink-mute hover:bg-mc-danger-soft hover:text-mc-danger"
                      title="Delete split"
                      :data-testid="`delete-custom-split-${split.id}`"
                      @click="store.deleteCustomSplit(split.id)"
                    >
                      <Trash2 class="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      role="switch"
                      :aria-checked="split.enabled"
                      :aria-label="`Toggle ${split.name}`"
                      class="relative ml-1 inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors"
                      :class="split.enabled ? 'bg-mc-primary' : 'bg-mc-hairline'"
                      :data-testid="`toggle-custom-split-${split.id}`"
                      @click="store.updateCustomSplit(split.id, { enabled: !split.enabled })"
                    >
                      <span
                        class="inline-block h-3.5 w-3.5 rounded-full bg-white shadow-mc-1 transition-transform"
                        :class="split.enabled ? 'translate-x-[18px]' : 'translate-x-1'"
                      />
                    </button>
                  </div>
                </div>
              </div>
            </section>

            <section class="border-t border-mc-hairline-subtle pt-5">
              <h3 class="text-[14px] mc-w-display text-mc-ink">Built-in splits</h3>
              <div class="mt-2.5 grid grid-cols-1 gap-2.5 md:grid-cols-2">
                <div
                  v-for="item in builtInSplits"
                  :key="item.id"
                  class="rounded-[8px] border border-mc-hairline bg-mc-canvas-soft px-3.5 py-2.5"
                >
                  <div class="text-[13px] mc-w-display text-mc-ink">{{ item.title }}</div>
                  <div class="mt-0.5 text-[12px] text-mc-ink-mute">{{ item.description }}</div>
                </div>
              </div>
            </section>
          </div>
        </div>
      </div>

      <div class="flex shrink-0 items-center justify-between border-t border-mc-hairline bg-mc-canvas-soft px-4 py-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] md:px-6 md:pb-3">
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-[8px] border border-mc-hairline-dark bg-mc-canvas px-3.5 py-2 text-[12.5px] mc-w-cap leading-none text-mc-ink hover:bg-mc-canvas-soft"
          data-testid="settings-reset"
          @click="store.resetSettings()"
        >
          <RotateCcw class="h-3.5 w-3.5" />
          <span>Reset defaults</span>
        </button>
        <button
          type="button"
          class="rounded-[8px] bg-mc-primary px-5 py-2 text-[12.5px] mc-w-strong leading-none text-white hover:bg-mc-primary-deep"
          @click="store.showSettingsDialog = false"
        >
          Done
        </button>
      </div>
    </div>
  </div>
</template>
