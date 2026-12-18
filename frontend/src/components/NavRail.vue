<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import {
  Archive,
  Check,
  CheckSquare,
  ChevronDown,
  ChevronRight,
  Clock,
  ExternalLink,
  Inbox,
  Keyboard,
  LayoutGrid,
  LogOut,
  Mail,
  PanelLeftClose,
  PanelLeftOpen,
  PenSquare,
  Pin,
  Send,
  ShieldAlert,
  Server,
  Settings,
  Sparkles,
  Star,
  Trash2,
  X,
} from "lucide-vue-next";
import { getPlatform } from "@/platform";
import { useMailStore } from "@/stores/mail";
import type { ViewFolder } from "@/client/types";

const store = useMailStore();
const platform = getPlatform();
const switcherRef = ref<HTMLElement | null>(null);
const menuOpen = ref<boolean>(false);
const appsOpen = ref<boolean>(false);
const isCollapsed = computed<boolean>(
  () => !store.isMobileViewport && store.settings.sidebarCollapsed,
);

const serverDisplayHost = computed<string>(() => {
  if (!store.serverUrl) return "";
  return store.serverUrl.replace("https://", "").replace("http://", "");
});

function resolveAsset(path: string): string {
  return platform.resolveUrl(path);
}

function handleAppRouteClick(event: MouseEvent, route: string, appName?: string): void {
  closeMenu();
  if (!store.isDesktop) return;
  event.preventDefault();
  if (appName === "mailclient" || route === "/mailclient") {
    return;
  }
  void platform.openExternal(route);
}

function openSwitchServerFromMenu(): void {
  closeMenu();
  store.switchServer();
}

function toggleMenu(): void {
  menuOpen.value = !menuOpen.value;
  if (!menuOpen.value) {
    appsOpen.value = false;
  }
}

function closeMenu(): void {
  menuOpen.value = false;
  appsOpen.value = false;
}

function openSettingsFromMenu(): void {
  closeMenu();
  store.mobileNavOpen = false;
  store.openSettings("general");
}

function openShortcutsFromMenu(): void {
  closeMenu();
  store.mobileNavOpen = false;
  store.showCommandPalette = true;
}

function handleDocumentMouseDown(event: MouseEvent): void {
  if (!menuOpen.value) return;
  const target = event.target;
  if (switcherRef.value && target instanceof Node && !switcherRef.value.contains(target)) {
    closeMenu();
  }
}

function handleDocumentKeydown(event: KeyboardEvent): void {
  if (event.key === "Escape" && menuOpen.value) {
    closeMenu();
  }
}

onMounted(() => {
  document.addEventListener("mousedown", handleDocumentMouseDown);
  document.addEventListener("keydown", handleDocumentKeydown);
});

onUnmounted(() => {
  document.removeEventListener("mousedown", handleDocumentMouseDown);
  document.removeEventListener("keydown", handleDocumentKeydown);
});

interface NavEntry {
  readonly id: ViewFolder;
  readonly label: string;
  readonly shortcut: string;
}

const navItems: readonly NavEntry[] = [
  { id: "inbox", label: "Inbox", shortcut: "g i" },
  { id: "sent", label: "Sent", shortcut: "g s" },
  { id: "proposals", label: "Proposals", shortcut: "g p" },
  { id: "todos", label: "Assigned ToDos", shortcut: "g t" },
  { id: "snoozed", label: "Snoozed", shortcut: "g z" },
  { id: "pinned", label: "Pinned", shortcut: "p" },
  { id: "starred", label: "Starred", shortcut: "s" },
  { id: "archived", label: "Archive", shortcut: "e" },
  { id: "junk", label: "Spam", shortcut: "g j" },
  { id: "trashed", label: "Trash", shortcut: "#" },
];

function toggleSidebar(): void {
  store.updateSettings({ sidebarCollapsed: !store.settings.sidebarCollapsed });
}

function selectFolder(folder: ViewFolder): void {
  store.activeFolder = folder;
  if (store.isMobileViewport) {
    store.mobileNavOpen = false;
    store.mobileReaderOpen = false;
    store.mobileContextOpen = false;
  }
}

function selectAccountFilter(accountName: string | null): void {
  store.selectedAccount = accountName;
  if (store.isMobileViewport) {
    store.mobileNavOpen = false;
    store.mobileReaderOpen = false;
    store.mobileContextOpen = false;
  }
}

function handleComposeClick(): void {
  if (store.isMobileViewport) store.mobileNavOpen = false;
  store.openNewComposer();
}

function unreadCountForAccount(accountName: string | null): number {
  return store.conversations.filter(
    (c) =>
      c.folder_state === "inbox" &&
      !c.seen &&
      store.isAccountEnabled(c.email_account) &&
      (accountName === null || c.email_account === accountName),
  ).length;
}
</script>

<template>
  <aside
    class="flex h-full shrink-0 flex-col border-r border-mc-hairline-dark bg-mc-primary text-white select-none"
    :class="
      store.isMobileViewport
        ? 'w-full'
        : isCollapsed
          ? store.isNativeMac
            ? 'w-[78px]'
            : 'w-[60px]'
          : 'w-[232px]'
    "
    data-testid="nav-rail"
  >
    <div
      v-if="store.isNativeMac"
      class="h-[36px] w-full shrink-0"
      data-tauri-drag-region
      data-testid="macos-traffic-light-spacer"
    />
    <div
      v-if="!store.isDesktop"
      ref="switcherRef"
      class="relative px-2.5 pt-3 pb-1.5"
    >
      <div class="flex items-center gap-1.5">
        <button
          type="button"
          class="flex min-w-0 flex-1 items-center rounded-[8px] border py-1.5 text-left transition-colors"
          :class="[
            isCollapsed ? 'justify-center px-1' : 'gap-2.5 px-2',
            menuOpen
              ? 'border-mc-hairline-dark bg-mc-primary-deep'
              : 'border-transparent hover:bg-white/10',
          ]"
          :title="isCollapsed ? `${store.brandName} · ${store.currentUserFullName}` : undefined"
          :aria-expanded="menuOpen"
          aria-haspopup="menu"
          data-testid="app-switcher-trigger"
          @click="toggleMenu"
        >
          <div
            class="flex h-8 w-8 shrink-0 items-center justify-center overflow-hidden rounded-[8px] border border-mc-hairline-dark bg-white/10"
          >
            <img
              v-if="store.brandLogo"
              :src="resolveAsset(store.brandLogo)"
              :alt="store.brandName"
              class="h-6 w-6 rounded-[4px] bg-white object-contain p-0.5"
            />
            <Mail v-else class="h-4 w-4 text-mc-violet-soft" />
          </div>
          <template v-if="!isCollapsed">
            <div class="min-w-0 flex-1">
              <div class="truncate text-[14px] mc-w-display leading-tight tracking-[-0.015em] text-white">
                {{ store.brandName }}
              </div>
              <div class="truncate text-[11.5px] leading-tight text-white/70">
                {{ store.currentUserFullName }}
              </div>
            </div>
            <ChevronDown
              class="h-3.5 w-3.5 shrink-0 text-white/60 transition-transform"
              :class="menuOpen ? 'rotate-180' : ''"
            />
          </template>
        </button>

        <button
          v-if="store.isMobileViewport"
          type="button"
          class="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-[8px] text-white/75 hover:bg-white/10 hover:text-white"
          aria-label="Close navigation"
          data-testid="mobile-nav-close"
          @click="store.mobileNavOpen = false"
        >
          <X class="h-4 w-4" />
        </button>
      </div>

      <div
        v-if="menuOpen"
        role="menu"
        class="absolute top-full z-50 mt-1 rounded-[12px] border border-mc-hairline bg-mc-canvas p-1.5 text-mc-ink shadow-mc-2"
        :class="store.isMobileViewport ? 'inset-x-2.5' : 'left-2.5 w-[216px]'"
        data-testid="app-switcher-menu"
      >
        <div
          class="relative"
          @mouseenter="!store.isMobileViewport && (appsOpen = true)"
          @mouseleave="!store.isMobileViewport && (appsOpen = false)"
        >
          <button
            type="button"
            role="menuitem"
            class="flex w-full items-center justify-between rounded-[8px] px-2.5 py-2 text-left text-[13px] text-mc-ink hover:bg-mc-canvas-soft"
            :class="appsOpen ? 'bg-mc-canvas-soft' : ''"
            data-testid="app-switcher-apps-trigger"
            @click="appsOpen = !appsOpen"
          >
            <span class="flex items-center gap-2.5">
              <LayoutGrid class="h-4 w-4 text-mc-ink-mute" />
              <span>Apps</span>
            </span>
            <ChevronDown
              v-if="store.isMobileViewport"
              class="h-3.5 w-3.5 text-mc-ink-faint"
              :class="appsOpen ? 'rotate-180' : ''"
            />
            <ChevronRight v-else class="h-3.5 w-3.5 text-mc-ink-faint" />
          </button>

          <div
            v-if="appsOpen && store.isMobileViewport"
            role="menu"
            class="mt-1 space-y-0.5 border-l border-mc-hairline pl-2"
            data-testid="app-switcher-apps-list"
          >
            <a
              v-for="app in store.installedApps"
              :key="`m:${app.name}:${app.route}`"
              :href="resolveAsset(app.route)"
              role="menuitem"
              class="flex items-center gap-2.5 rounded-[8px] px-2 py-1.5 text-[12.5px] text-mc-ink hover:bg-mc-canvas-soft"
              :class="app.name === 'mailclient' ? 'bg-mc-primary-soft mc-w-display text-mc-primary' : ''"
              :data-testid="`app-switch-${app.name}`"
              @click="handleAppRouteClick($event, app.route, app.name)"
            >
              <img
                :src="resolveAsset(app.logo)"
                :alt="app.title"
                class="h-4 w-4 shrink-0 rounded-[4px] object-contain"
              />
              <span class="min-w-0 flex-1 truncate">{{ app.title }}</span>
              <Check v-if="app.name === 'mailclient'" class="h-3.5 w-3.5 shrink-0 text-mc-teal-mid" />
            </a>
          </div>

          <div
            v-else-if="appsOpen"
            class="absolute left-full top-0 z-50 pl-1.5"
          >
            <div
              role="menu"
              class="w-[228px] rounded-[12px] border border-mc-hairline bg-mc-canvas p-1.5 text-mc-ink shadow-mc-2"
              data-testid="app-switcher-apps-list"
            >
              <a
                v-for="app in store.installedApps"
                :key="`${app.name}:${app.route}`"
                :href="resolveAsset(app.route)"
                role="menuitem"
                class="flex items-center gap-2.5 rounded-[8px] px-2.5 py-2 text-[13px] text-mc-ink hover:bg-mc-canvas-soft"
                :class="app.name === 'mailclient' ? 'bg-mc-primary-soft mc-w-display text-mc-primary' : ''"
                :data-testid="`app-switch-${app.name}`"
                @click="handleAppRouteClick($event, app.route, app.name)"
              >
                <img
                  :src="resolveAsset(app.logo)"
                  :alt="app.title"
                  class="h-5 w-5 shrink-0 rounded-[4px] object-contain"
                />
                <span class="min-w-0 flex-1 truncate">{{ app.title }}</span>
                <Check v-if="app.name === 'mailclient'" class="h-3.5 w-3.5 shrink-0 text-mc-teal-mid" />
              </a>
            </div>
          </div>
        </div>

        <a
          :href="resolveAsset('/app')"
          role="menuitem"
          class="flex w-full items-center gap-2.5 rounded-[8px] px-2.5 py-2 text-left text-[13px] text-mc-ink hover:bg-mc-canvas-soft"
          data-testid="app-switcher-desk"
          @click="handleAppRouteClick($event, '/app')"
        >
          <ExternalLink class="h-4 w-4 text-mc-ink-mute" />
          <span>Frappe Desk</span>
        </a>

        <button
          v-if="!store.isMobileViewport"
          type="button"
          role="menuitem"
          class="flex w-full items-center justify-between rounded-[8px] px-2.5 py-2 text-left text-[13px] text-mc-ink hover:bg-mc-canvas-soft"
          data-testid="app-switcher-shortcuts"
          @click="openShortcutsFromMenu"
        >
          <span class="flex items-center gap-2.5">
            <Keyboard class="h-4 w-4 text-mc-ink-mute" />
            <span>Shortcuts</span>
          </span>
          <kbd class="mc-key">⌘K</kbd>
        </button>

        <button
          type="button"
          role="menuitem"
          class="flex w-full items-center justify-between rounded-[8px] px-2.5 py-2 text-left text-[13px] text-mc-ink hover:bg-mc-canvas-soft"
          data-testid="app-switcher-settings"
          @click="openSettingsFromMenu"
        >
          <span class="flex items-center gap-2.5">
            <Settings class="h-4 w-4 text-mc-ink-mute" />
            <span>Settings</span>
          </span>
          <kbd v-if="!store.isMobileViewport" class="mc-key">,</kbd>
        </button>

        <div class="my-1 border-t border-mc-hairline-subtle" />

        <button
          type="button"
          role="menuitem"
          class="flex w-full items-center gap-2.5 rounded-[8px] px-2.5 py-2 text-left text-[13px] text-mc-ink hover:bg-mc-canvas-soft"
          data-testid="app-switcher-logout"
          @click="store.logout()"
        >
          <LogOut class="h-4 w-4 text-mc-ink-mute" />
          <span>Log out</span>
        </button>
      </div>
    </div>

    <div
      class="flex items-center gap-2 pb-2.5 pt-1"
      :class="[
        isCollapsed && store.isNativeMac ? 'px-4' : 'px-2.5',
      ]"
    >
      <button
        type="button"
        class="inline-flex flex-1 items-center justify-center gap-1.5 rounded-full bg-mc-violet-soft py-2 text-[13px] mc-w-cap leading-none text-mc-primary transition-colors hover:bg-[#d8c8fc] active:bg-[#baa0f7]"
        :class="isCollapsed ? 'h-9 px-0' : 'px-3.5'"
        :title="isCollapsed ? 'Compose (c)' : undefined"
        aria-label="Compose"
        data-testid="compose-button"
        @click="handleComposeClick"
      >
        <PenSquare class="h-3.5 w-3.5 shrink-0" />
        <span v-if="!isCollapsed">Compose</span>
      </button>
      <button
        v-if="!isCollapsed && !store.isMobileViewport"
        type="button"
        class="inline-flex h-8 items-center justify-center rounded-[8px] border border-mc-hairline-dark bg-white/5 px-2 text-[11.5px] text-white/75 transition-colors hover:bg-white/15 hover:text-white"
        title="Command palette (⌘K)"
        data-testid="open-command-palette"
        @click="store.showCommandPalette = true"
      >
        <kbd class="mc-key-dark border-0 bg-transparent px-0">⌘K</kbd>
      </button>
    </div>

    <nav class="flex-1 overflow-y-auto px-2.5 py-1" aria-label="Mailbox folders">
      <div class="space-y-0.5">
        <button
          v-for="item in navItems"
          :key="item.id"
          type="button"
          class="relative flex w-full items-center rounded-[8px] text-left text-[13px] transition-colors"
          :class="[
            store.isMobileViewport ? 'min-h-[44px] py-2.5' : 'py-1.5',
            isCollapsed ? 'justify-center px-0' : 'justify-between px-2.5',
            store.activeFolder === item.id
              ? 'bg-white/15 mc-w-display text-white'
              : 'text-white/75 hover:bg-white/10 hover:text-white',
          ]"
          :title="isCollapsed ? `${item.label} (${item.shortcut})` : undefined"
          :aria-label="item.label"
          :data-testid="`nav-${item.id}`"
          @click="selectFolder(item.id)"
        >
          <span class="flex items-center gap-2.5">
            <Inbox
              v-if="item.id === 'inbox'"
              class="h-4 w-4"
              :class="store.activeFolder === item.id ? 'text-mc-violet-soft' : 'text-white/60'"
            />
            <Sparkles
              v-else-if="item.id === 'proposals'"
              class="h-4 w-4 text-mc-violet-soft"
            />
            <CheckSquare
              v-else-if="item.id === 'todos'"
              class="h-4 w-4"
              :class="store.activeFolder === item.id ? 'text-mc-violet-soft' : 'text-white/65'"
            />
            <Clock v-else-if="item.id === 'snoozed'" class="h-4 w-4 text-white/60" />
            <Pin v-else-if="item.id === 'pinned'" class="h-4 w-4 text-white/60" />
            <Star v-else-if="item.id === 'starred'" class="h-4 w-4 text-white/60" />
            <Archive v-else-if="item.id === 'archived'" class="h-4 w-4 text-white/60" />
            <Send v-else-if="item.id === 'sent'" class="h-4 w-4 text-white/60" />
            <ShieldAlert v-else-if="item.id === 'junk'" class="h-4 w-4 text-white/60" />
            <Trash2 v-else class="h-4 w-4 text-white/60" />
            <span v-if="!isCollapsed">{{ item.label }}</span>
          </span>
          <span
            v-if="isCollapsed && item.id === 'inbox' && unreadCountForAccount(store.selectedAccount) > 0"
            class="absolute right-1.5 top-1.5 h-1.5 w-1.5 rounded-full bg-mc-violet-soft"
          />
          <span
            v-else-if="isCollapsed && item.id === 'proposals' && store.pendingProposalCount > 0"
            class="absolute right-1.5 top-1.5 h-1.5 w-1.5 rounded-full bg-mc-violet-soft"
          />
          <span v-else-if="!isCollapsed" class="flex items-center gap-1.5">
            <span
              v-if="item.id === 'inbox' && unreadCountForAccount(store.selectedAccount) > 0"
              class="rounded-[4px] bg-mc-violet-soft px-1.5 py-0.5 text-[11px] mc-w-cap leading-none tabular-nums text-mc-primary"
            >
              {{ unreadCountForAccount(store.selectedAccount) }}
            </span>
            <span
              v-else-if="item.id === 'proposals' && store.pendingProposalCount > 0"
              class="rounded-[4px] border border-mc-violet-soft/40 bg-mc-violet-soft/15 px-1.5 py-0.5 text-[11px] mc-w-cap leading-none tabular-nums text-mc-violet-soft"
              data-testid="proposal-count-badge"
            >
              {{ store.pendingProposalCount }}
            </span>
            <span
              v-else-if="item.id === 'todos' && store.openTodoCount > 0"
              class="rounded-[4px] bg-mc-teal-mid px-1.5 py-0.5 text-[11px] mc-w-cap leading-none tabular-nums text-white"
              data-testid="todo-count-badge"
            >
              {{ store.openTodoCount }}
            </span>
            <kbd
              v-else-if="store.settings.showKeyboardHints && !store.isMobileViewport"
              class="mc-key-dark"
            >{{ item.shortcut }}</kbd>
          </span>
        </button>
      </div>

      <div v-if="!isCollapsed" class="mt-5 border-t border-mc-hairline-dark pt-3.5">
        <div class="flex items-center justify-between px-2.5 pb-1.5">
          <span class="text-[11.5px] mc-w-display text-white/50">Accounts</span>
          <button
            v-if="store.disabledAccounts.length > 0"
            type="button"
            class="text-[11px] text-white/55 hover:text-mc-violet-soft hover:underline"
            data-testid="nav-disabled-accounts-hint"
            @click="
              store.mobileNavOpen = false;
              store.openSettings('accounts');
            "
          >
            {{ store.disabledAccounts.length }} disabled
          </button>
        </div>
        <button
          type="button"
          class="flex w-full items-center justify-between rounded-[8px] px-2.5 py-1.5 text-left text-[12.5px] transition-colors"
          :class="
            store.selectedAccount === null
              ? 'bg-white/15 mc-w-display text-white'
              : 'text-white/75 hover:bg-white/10 hover:text-white'
          "
          data-testid="account-all"
          @click="selectAccountFilter(null)"
        >
          <span>All Inboxes</span>
          <span class="text-[11px] tabular-nums text-white/55">
            {{ unreadCountForAccount(null) }}
          </span>
        </button>

        <button
          v-for="acct in store.enabledAccounts"
          :key="acct.name"
          type="button"
          class="mt-0.5 flex w-full items-center justify-between rounded-[8px] px-2.5 py-1.5 text-left text-[12.5px] transition-colors"
          :class="
            store.selectedAccount === acct.name
              ? 'bg-white/15 mc-w-display text-white'
              : 'text-white/75 hover:bg-white/10 hover:text-white'
          "
          :data-testid="`account-${acct.name}`"
          @click="selectAccountFilter(acct.name)"
        >
          <span class="truncate" :title="acct.email_id">{{ acct.label }}</span>
          <span class="text-[11px] tabular-nums text-white/55">
            {{ unreadCountForAccount(acct.name) }}
          </span>
        </button>
      </div>
    </nav>

    <div
      v-if="store.isDesktop"
      ref="switcherRef"
      class="relative border-t border-mc-hairline-dark p-2.5 text-[11.5px] text-white/70"
    >
      <div
        v-if="
          store.isOffline ||
          store.pendingSyncCount > 0 ||
          store.conflictSyncCount > 0 ||
          store.syncingOutbox
        "
        class="mb-2"
      >
        <button
          type="button"
          class="flex w-full items-center rounded-[8px] border text-[11.5px] mc-w-display"
          :class="[
            store.settings.sidebarCollapsed ? 'justify-center px-1 py-1.5' : 'justify-between px-2.5 py-1.5',
            store.conflictSyncCount > 0
              ? 'border-mc-danger-border/50 bg-mc-danger/25 text-[#fecaca]'
              : store.isOffline
                ? 'border-mc-violet-soft/40 bg-mc-violet-soft/15 text-mc-violet-soft'
                : 'border-mc-teal-mid bg-mc-teal-deep text-white',
          ]"
          :title="
            store.conflictSyncCount > 0
              ? `${store.conflictSyncCount} sync conflict(s) preserved locally — click to retry`
              : store.isOffline
                ? `Offline (${store.pendingSyncCount} queued)`
                : `${store.pendingSyncCount} pending sync`
          "
          data-testid="desktop-sync-status"
          @click="store.conflictSyncCount > 0 ? store.retrySyncConflicts() : store.flushOutbox()"
        >
          <span v-if="store.settings.sidebarCollapsed" class="tabular-nums">
            {{
              store.conflictSyncCount > 0
                ? `!${store.conflictSyncCount}`
                : store.pendingSyncCount > 0
                  ? store.pendingSyncCount
                  : "•"
            }}
          </span>
          <span v-else>
            {{
              store.syncingOutbox
                ? "Syncing…"
                : store.conflictSyncCount > 0
                  ? `${store.conflictSyncCount} conflict${store.conflictSyncCount === 1 ? "" : "s"}`
                  : store.isOffline
                    ? store.pendingSyncCount > 0
                      ? `Offline · ${store.pendingSyncCount} queued`
                      : "Offline"
                    : `${store.pendingSyncCount} pending sync`
            }}
          </span>
        </button>
        <div
          v-if="!store.settings.sidebarCollapsed && store.conflictSyncCount > 0"
          class="mt-1.5 flex gap-1.5"
          data-testid="desktop-conflict-actions"
        >
          <button
            type="button"
            class="flex-1 rounded-[6px] border border-mc-hairline-dark bg-white/10 px-2 py-1 text-[11px] mc-w-display text-white hover:bg-white/15"
            @click="store.retrySyncConflicts()"
          >
            Retry
          </button>
          <button
            type="button"
            class="flex-1 rounded-[6px] border border-mc-danger-border/40 bg-mc-danger/20 px-2 py-1 text-[11px] mc-w-display text-[#fecaca] hover:bg-mc-danger/35"
            @click="store.discardSyncConflicts()"
          >
            Discard
          </button>
        </div>
      </div>
      <div
        v-if="menuOpen"
        role="menu"
        class="absolute bottom-full left-2.5 z-50 mb-1.5 w-[216px] rounded-[12px] border border-mc-hairline bg-mc-canvas p-1.5 text-mc-ink shadow-mc-2"
        data-testid="app-switcher-menu"
      >
        <a
          :href="resolveAsset('/app')"
          role="menuitem"
          class="flex w-full items-center gap-2.5 rounded-[8px] px-2.5 py-2 text-left text-[13px] text-mc-ink hover:bg-mc-canvas-soft"
          data-testid="app-switcher-desk"
          @click="handleAppRouteClick($event, '/app')"
        >
          <ExternalLink class="h-4 w-4 text-mc-ink-mute" />
          <span>Open Frappe Desk</span>
        </a>

        <button
          type="button"
          role="menuitem"
          class="flex w-full items-center justify-between rounded-[8px] px-2.5 py-2 text-left text-[13px] text-mc-ink hover:bg-mc-canvas-soft"
          data-testid="app-switcher-settings"
          @click="openSettingsFromMenu"
        >
          <span class="flex items-center gap-2.5">
            <Settings class="h-4 w-4 text-mc-ink-mute" />
            <span>Settings</span>
          </span>
          <kbd class="mc-key">⌘,</kbd>
        </button>

        <div class="my-1 border-t border-mc-hairline-subtle" />

        <button
          type="button"
          role="menuitem"
          class="flex w-full items-center gap-2.5 rounded-[8px] px-2.5 py-2 text-left text-[13px] text-mc-ink hover:bg-mc-canvas-soft"
          data-testid="app-switcher-server"
          @click="openSwitchServerFromMenu"
        >
          <Server class="h-4 w-4 shrink-0 text-mc-ink-mute" />
          <span class="truncate">{{ serverDisplayHost || "Switch server" }}</span>
        </button>

        <button
          type="button"
          role="menuitem"
          class="flex w-full items-center gap-2.5 rounded-[8px] px-2.5 py-2 text-left text-[13px] text-mc-ink hover:bg-mc-canvas-soft"
          data-testid="app-switcher-logout"
          @click="store.logout()"
        >
          <LogOut class="h-4 w-4 text-mc-ink-mute" />
          <span>Log out</span>
        </button>
      </div>

      <div
        class="flex items-center gap-1"
        :class="store.settings.sidebarCollapsed ? 'flex-col' : 'justify-between'"
      >
        <button
          type="button"
          class="flex items-center rounded-[8px] transition-colors hover:bg-white/10"
          :class="[
            store.settings.sidebarCollapsed
              ? 'h-8 w-8 justify-center text-[12px] mc-w-cap text-white'
              : 'min-w-0 flex-1 gap-2 px-2 py-1.5 text-left',
            menuOpen ? 'bg-white/15' : '',
          ]"
          :title="store.settings.sidebarCollapsed ? `${store.currentUserFullName} (${serverDisplayHost || 'Account'})` : undefined"
          :aria-expanded="menuOpen"
          aria-haspopup="menu"
          data-testid="app-switcher-trigger"
          @click="toggleMenu"
        >
          <span v-if="store.settings.sidebarCollapsed" class="uppercase">
            {{ (store.currentUserFullName || store.currentUser || "U").slice(0, 1) }}
          </span>
          <template v-else>
            <div class="min-w-0 flex-1">
              <div class="truncate text-[12.5px] mc-w-display leading-tight text-white" data-testid="current-user">
                {{ store.currentUserFullName }}
              </div>
              <div v-if="serverDisplayHost" class="truncate text-[11px] leading-tight text-white/55">
                {{ serverDisplayHost }}
              </div>
            </div>
            <ChevronDown
              class="h-3.5 w-3.5 shrink-0 text-white/60"
              :class="menuOpen ? 'rotate-180' : ''"
            />
          </template>
        </button>

        <button
          type="button"
          class="inline-flex shrink-0 items-center justify-center rounded-[8px] p-1.5 text-white/65 hover:bg-white/10 hover:text-white"
          :title="store.settings.sidebarCollapsed ? 'Expand sidebar (⌘B)' : 'Collapse sidebar (⌘B)'"
          :aria-label="store.settings.sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'"
          data-testid="sidebar-collapse-toggle"
          @click="toggleSidebar"
        >
          <PanelLeftOpen v-if="store.settings.sidebarCollapsed" class="h-4 w-4" />
          <PanelLeftClose v-else class="h-4 w-4" />
        </button>
      </div>
    </div>

    <div v-else class="border-t border-mc-hairline-dark p-2.5 text-[11.5px] text-white/70">
      <button
        v-if="!store.isMobileViewport"
        type="button"
        class="flex w-full items-center rounded-[8px] py-1.5 text-[12.5px] text-white/75 transition-colors hover:bg-white/10 hover:text-white"
        :class="isCollapsed ? 'justify-center px-0' : 'justify-between px-2.5'"
        :title="isCollapsed ? 'Expand sidebar (⌘B)' : 'Collapse sidebar (⌘B)'"
        :aria-label="isCollapsed ? 'Expand sidebar' : 'Collapse sidebar'"
        data-testid="sidebar-collapse-toggle"
        @click="toggleSidebar"
      >
        <span class="flex items-center gap-2">
          <PanelLeftOpen v-if="isCollapsed" class="h-4 w-4 text-white/65" />
          <PanelLeftClose v-else class="h-4 w-4 text-white/65" />
          <span v-if="!isCollapsed">Collapse</span>
        </span>
        <kbd v-if="!isCollapsed && store.settings.showKeyboardHints" class="mc-key-dark">⌘B</kbd>
      </button>

      <div
        v-if="!isCollapsed"
        class="px-2.5"
        :class="store.isMobileViewport ? 'py-1' : 'mt-2 border-t border-mc-hairline-dark pt-2'"
      >
        <div class="flex items-center justify-between gap-2">
          <div class="truncate text-[12px] mc-w-display text-white" data-testid="current-user">
            {{ store.currentUser }}
          </div>
          <button
            v-if="store.isMobileViewport"
            type="button"
            class="inline-flex shrink-0 items-center gap-1.5 rounded-[8px] border border-mc-hairline-dark bg-white/10 px-2.5 py-1.5 text-[12px] mc-w-display text-white hover:bg-white/15"
            data-testid="mobile-nav-settings"
            @click="openSettingsFromMenu"
          >
            <Settings class="h-3.5 w-3.5 text-mc-violet-soft" />
            <span>Settings</span>
          </button>
        </div>
        <div
          v-if="store.settings.showKeyboardHints && !store.isMobileViewport"
          class="mt-2 flex items-center justify-between whitespace-nowrap text-[11px] text-white/55"
        >
          <span><kbd class="mc-key-dark">j</kbd><kbd class="mc-key-dark ml-0.5">k</kbd> move</span>
          <span><kbd class="mc-key-dark">e</kbd> archive</span>
          <span><kbd class="mc-key-dark">h</kbd> snooze</span>
        </div>
      </div>
    </div>
  </aside>
</template>
