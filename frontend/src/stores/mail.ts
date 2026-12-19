import { defineStore } from "pinia";
import { get as idbGet, set as idbSet } from "idb-keyval";
import { ref, computed, shallowRef, watch } from "vue";
import {
  callMailApi,
  fetchBootContext,
  getBootPayload,
  isNetworkError,
  loginWithFrappeCredentials,
  logoutFrappe,
  MailApiError,
  setRuntimeBootPayload,
  type FrappeLoginOutcome,
} from "@/client/api";
import { buildForwardBody, forwardSubject } from "@/client/compose";
import type { MailOperationName } from "@/client/generated";
import type {
  ActiveSplitSelection,
  ActorVia,
  AppSettings,
  BootPayload,
  ComposePrefill,
  ComposeSession,
  ContextEntity,
  ConversationDetail,
  ConversationRow,
  CustomSplitInbox,
  DocTypeVerb,
  DraftItem,
  EmailAccountSummary,
  FrappeAppEntry,
  ImapSyncConfig,
  ProposalItem,
  ReaderLayoutMode,
  SettingsTab,
  TeammateSummary,
  TodoItem,
  ViewFolder,
} from "@/client/types";
import { getPlatform, isDesktopPlatform } from "@/platform";
import type {
  OfflineConversationQuery,
  OfflinePageCursor,
  OfflineSnapshotData,
  SyncStatusEvent,
} from "@/platform/types";
import {
  applyFlagOp,
  applyRevisionAwareUndo,
  applyTriageOp,
  type FlagActionKind,
  type SplitCategory,
  type ThreadStateModel,
  type TriageActionKind,
  type TriageUndoToken,
} from "@/policy/triage";
import {
  EDITING,
  STALE_MESSAGE,
  UNREADABLE_MESSAGE,
  initialComposerSend,
  UPDATE_SERVER_MESSAGE,
  isCanceledSeal,
  isDraftRevision,
  isReleasedSeal,
  isWaitingSeal,
  nextComposerSend,
  recheckedSeal,
  sealedRevision,
  type ComposerSend,
  type ComposerSendEvent,
  type SealedSave,
} from "@/policy/composerSend";

interface PerfSample {
  readonly action: string;
  readonly ms: number;
  readonly ts: number;
}

interface UndoableItem {
  readonly threadId: string;
  readonly token: TriageUndoToken;
}

interface TriageOptions {
  snooze_until?: string;
  reply_reminder_at?: string;
  split_category?: SplitCategory;
  via?: ActorVia;
}

interface ToastNotice {
  readonly id: string;
  readonly message: string;
  readonly tone: "neutral" | "success" | "amber" | "error";
  readonly undoable?: readonly UndoableItem[];
}

interface PerfTelemetryHost {
  mailclientPerf?: {
    samples: PerfSample[];
    summary: () => { count: number; p50: number; p95: number; p99: number; max: number };
    reset: () => void;
  };
}

type ThreadLoad = "fresh" | "cached" | "failed";

const UNDO_WINDOW_SECONDS = 5;
const RELEASE_RETRY_MS = 1000;

// Only a domain error proves the server refused and rolled back. A lost connection or a bare
// HTTP failure may hide a committed send, so those report "unconfirmed" instead of "not sent".
function serverRefused(err: unknown): err is MailApiError {
  return err instanceof MailApiError && !isNetworkError(err) && !err.code.startsWith("HTTP_");
}

const UNCONFIRMED_RELEASE = "Couldn't confirm the send. Check your connection, then choose Send now.";
const UNCONFIRMED_UNDO = "Couldn't confirm the undo. The message may still send.";
const UNSEALABLE_SAVE = "Not sent. The server didn't confirm which version of this message was saved.";
const USER_CHANGED = "You're signed in as someone else now. Close this message.";

// STALE_REVISION means the draft moved past the sealed revision, so this composer stops for good:
// retrying with that revision cannot succeed, and a newer revision is not the one the user sealed.
function sendRefusal(err: unknown, refused: string, unconfirmed: string): ComposerSendEvent {
  if (!serverRefused(err)) return { type: "failed", message: unconfirmed };
  if (err.code === "STALE_REVISION") return { type: "stale", message: STALE_MESSAGE };
  return { type: "failed", message: `${refused} ${err.message}` };
}

function toStateModel(row: ConversationRow): ThreadStateModel {
  return {
    thread_id: row.thread_id,
    email_account: row.email_account,
    folder_state: row.folder_state,
    split_category: row.split_category,
    snooze_until: row.snooze_until,
    reply_reminder_at: row.reply_reminder_at,
    reply_reminder_active: row.reply_reminder_active,
    thread_rev: row.thread_rev,
    inbound_rev: row.inbound_rev,
    last_triage_op_id: row.last_triage_op_id,
    seen: row.seen,
    starred: row.starred,
    pinned: row.pinned,
  };
}

function withTriage(row: ConversationRow, state: ThreadStateModel): ConversationRow {
  return {
    ...row,
    folder_state: state.folder_state,
    split_category: state.split_category,
    snooze_until: state.snooze_until,
    reply_reminder_at: state.reply_reminder_at,
    reply_reminder_active: state.reply_reminder_active,
    thread_rev: state.thread_rev,
    last_triage_op_id: state.last_triage_op_id,
  };
}

function cacheKeysForUser(user: string): { conversations: string; details: string } {
  const safeUser = user || "Guest";
  return {
    conversations: `mailclient:v1:${safeUser}:conversations`,
    details: `mailclient:v1:${safeUser}:details`,
  };
}

function clonePlain<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function computePercentile(sorted: readonly number[], p: number): number {
  if (sorted.length === 0) return 0;
  const idx = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return Number((sorted[idx] ?? 0).toFixed(2));
}

const DEFAULT_SETTINGS: AppSettings = {
  readerLayout: "bottom",
  compactListRows: true,
  showContextLens: true,
  showKeyboardHints: true,
  splitListPercent: 38,
  sidebarCollapsed: false,
  enableSplitInbox: true,
  customSplits: [],
};

function settingsStorageKey(user: string): string {
  return `mailclient:settings:${user || "anonymous"}`;
}

function sanitizeStringList(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of raw) {
    if (typeof item !== "string") continue;
    const trimmed = item.trim();
    if (!trimmed) continue;
    const key = trimmed.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(trimmed);
  }
  return out;
}

function sanitizeCustomSplits(raw: unknown): CustomSplitInbox[] {
  if (!Array.isArray(raw)) return [];
  const seenIds = new Set<string>();
  const out: CustomSplitInbox[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== "object") continue;
    const obj = entry as Record<string, unknown>;
    const id = typeof obj.id === "string" ? obj.id.trim() : "";
    const name = typeof obj.name === "string" ? obj.name.trim() : "";
    if (!id || !name || seenIds.has(id)) continue;
    seenIds.add(id);
    out.push({
      id,
      name: name.slice(0, 40),
      enabled: typeof obj.enabled === "boolean" ? obj.enabled : true,
      senders: sanitizeStringList(obj.senders),
      keywords: sanitizeStringList(obj.keywords),
      accounts: sanitizeStringList(obj.accounts),
      unreadOnly: typeof obj.unreadOnly === "boolean" ? obj.unreadOnly : false,
      imapFolder: typeof obj.imapFolder === "string" ? obj.imapFolder.trim().slice(0, 120) : "",
    });
  }
  return out;
}

function parseSettingsObject(parsed: Record<string, unknown>): AppSettings {
  const rawLayout = parsed.readerLayout;
  const readerLayout: ReaderLayoutMode =
    rawLayout === "bottom" || rawLayout === "modal" || rawLayout === "right"
      ? rawLayout
      : DEFAULT_SETTINGS.readerLayout;
  const rawSplit =
    typeof parsed.splitListPercent === "number" ? parsed.splitListPercent : DEFAULT_SETTINGS.splitListPercent;
  return {
    readerLayout,
    compactListRows:
      typeof parsed.compactListRows === "boolean" ? parsed.compactListRows : DEFAULT_SETTINGS.compactListRows,
    showContextLens:
      typeof parsed.showContextLens === "boolean" ? parsed.showContextLens : DEFAULT_SETTINGS.showContextLens,
    showKeyboardHints:
      typeof parsed.showKeyboardHints === "boolean"
        ? parsed.showKeyboardHints
        : DEFAULT_SETTINGS.showKeyboardHints,
    splitListPercent: Math.min(72, Math.max(22, Math.round(rawSplit))),
    sidebarCollapsed:
      typeof parsed.sidebarCollapsed === "boolean"
        ? parsed.sidebarCollapsed
        : DEFAULT_SETTINGS.sidebarCollapsed,
    enableSplitInbox:
      typeof parsed.enableSplitInbox === "boolean"
        ? parsed.enableSplitInbox
        : DEFAULT_SETTINGS.enableSplitInbox,
    customSplits: sanitizeCustomSplits(parsed.customSplits),
  };
}

function loadUserSettings(user: string, serverSettings: Record<string, unknown>): AppSettings {
  let localObj: Record<string, unknown> = {};
  try {
    const raw = window.localStorage.getItem(settingsStorageKey(user));
    if (raw) {
      const parsed = JSON.parse(raw) as unknown;
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        localObj = parsed as Record<string, unknown>;
      }
    }
  } catch {
    localObj = {};
  }
  const merged: Record<string, unknown> = {
    ...localObj,
    ...serverSettings,
  };
  return parseSettingsObject(merged);
}

export function matchesCustomSplit(row: ConversationRow, split: CustomSplitInbox): boolean {
  if (split.unreadOnly && row.seen) return false;
  if (split.accounts.length > 0 && !split.accounts.includes(row.email_account)) return false;

  if (
    split.imapFolder &&
    row.imap_folder &&
    row.imap_folder.trim().toLowerCase() === split.imapFolder.trim().toLowerCase()
  ) {
    return true;
  }

  if (split.senders.length > 0) {
    const participantHay = `${row.participants.join(" ")} ${row.email_account}`.toLowerCase();
    const senderHit = split.senders.some((pattern) =>
      participantHay.includes(pattern.toLowerCase()),
    );
    if (!senderHit) return false;
  }

  if (split.keywords.length > 0) {
    const textHay = `${row.subject} ${row.snippet}`.toLowerCase();
    const keywordHit = split.keywords.some((kw) => textHay.includes(kw.toLowerCase()));
    if (!keywordHit) return false;
  }

  // An account limit narrows a folder-only split. It cannot match another folder on its own.
  return !split.imapFolder || split.senders.length > 0 || split.keywords.length > 0 || split.unreadOnly;
}

function makeOpId(): string {
  const rand = Math.random().toString(16).slice(2, 10);
  return `op_${Date.now().toString(16)}_${rand}`;
}

function extractPlainBodyText(detail: ConversationDetail): string {
  const chunks: string[] = [];
  for (const msg of detail.messages) {
    let text = "";
    let inTag = false;
    for (const ch of msg.body_html) {
      if (ch === "<") {
        inTag = true;
        text += " ";
      } else if (ch === ">") {
        inTag = false;
      } else if (!inTag) {
        text += ch;
      }
    }
    const clean = text.split(/\s+/).join(" ").trim();
    if (clean) chunks.push(clean);
  }
  for (const comment of detail.comments) {
    if (comment.content) chunks.push(comment.content);
  }
  return chunks.join("\n").slice(0, 32_768);
}

function isProposalOutcome(value: unknown): value is { status: "proposed" } {
  return (
    typeof value === "object" &&
    value !== null &&
    "status" in value &&
    (value as { status?: unknown }).status === "proposed"
  );
}

const SQLITE_SNAPSHOT_ROWS = 500;
const OLDER_PAGE_ROWS = 200;
const OPEN_EDGE = { before: null, done: false } as const;

type ViewFilter = Omit<OfflineConversationQuery, "before" | "limit">;

/** Native SQLite paging state for one view; `before` is the cursor the native query returned. */
interface NativePaging {
  readonly key: string;
  readonly filter: ViewFilter;
  readonly before: OfflinePageCursor | null;
  readonly done: boolean;
  readonly failed: boolean;
}

function cursorOf(row: ConversationRow): OfflinePageCursor {
  return { last_message_at: row.last_message_at, thread_id: row.thread_id };
}

function isBefore(a: OfflinePageCursor, b: OfflinePageCursor): boolean {
  return a.last_message_at < b.last_message_at || (a.last_message_at === b.last_message_at && a.thread_id < b.thread_id);
}

function newestFirst(a: ConversationRow, b: ConversationRow): number {
  if (a.pinned !== b.pinned) return a.pinned ? -1 : 1;
  const ka = cursorOf(a);
  const kb = cursorOf(b);
  return isBefore(ka, kb) ? 1 : isBefore(kb, ka) ? -1 : 0;
}

function upsertConversations(current: readonly ConversationRow[], incoming: readonly ConversationRow[]): ConversationRow[] {
  const byId = new Map(current.map((r) => [r.thread_id, r]));
  for (const row of incoming) {
    const known = byId.get(row.thread_id);
    if (!known || row.thread_rev >= known.thread_rev) byId.set(row.thread_id, row);
  }
  return [...byId.values()].toSorted(newestFirst);
}

export const useMailStore = defineStore("mail", () => {
  const platform = getPlatform();
  const boot = getBootPayload();
  const isDesktop = computed<boolean>(() => platform.kind === "desktop");
  const isNativeMac = computed<boolean>(() => platform.isNativeMac);
  const serverUrl = ref<string>(platform.getBaseUrl());
  const recentServerUrls = ref<readonly string[]>([]);
  const authState = ref<"checking" | "authenticated" | "login_required">(
    isDesktopPlatform() ? "checking" : "authenticated",
  );
  const isAuthenticated = computed<boolean>(() => authState.value === "authenticated");
  const isOffline = ref<boolean>(false);
  const pendingSyncCount = ref<number>(0);
  const conflictSyncCount = ref<number>(0);
  // Outbox changes emit status independently of the mailbox cursor.
  let syncStatusRevision = 0;
  const syncingOutbox = ref<boolean>(false);
  const offlineHits = ref<{ readonly query: string; readonly ids: ReadonlySet<string> } | null>(null);
  /** Where the last SQLite snapshot ended in native order; paging for any view starts here. */
  const snapshotEdge = ref<{ readonly before: OfflinePageCursor | null; readonly done: boolean }>(OPEN_EDGE);
  const olderPaging = ref<NativePaging | null>(null);
  /** Identity token of the page in flight; a reset or reload replaces it so a late reply is dropped. */
  const olderLoad = shallowRef<{ readonly key: string } | null>(null);
  let profileEpoch = 0;
  /** True once a snapshot or the server has confirmed the account list, even when it is empty. */
  let accountsConfirmed = false;
  let reloadSeq = 0;
  let lastBootForSnapshot: BootPayload | null = boot.user !== "Guest" ? boot : null;
  let pendingOfflineDraft: { session: ComposeSession; opId: string } | null = null;
  let threadLoadSeq = 0;
  let lastResetLoadSeq = 0;
  const appliedThreadLoad = new Map<string, number>();
  const pendingThreadLoad = new Map<string, Promise<ThreadLoad>>();
  const sqliteDetailWrites = new Map<string, Set<Promise<unknown>>>();

  function trackDetailWrite<T>(threadId: string, write: Promise<T>): Promise<T> {
    const writes = sqliteDetailWrites.get(threadId) ?? new Set<Promise<unknown>>();
    sqliteDetailWrites.set(threadId, writes.add(write));
    return write.finally(() => {
      writes.delete(write);
      if (!writes.size && sqliteDetailWrites.get(threadId) === writes) sqliteDetailWrites.delete(threadId);
    });
  }

  // Taken before a SQLite read. A thread whose detail was written in memory after `since`, or whose
  // SQLite write was still in flight, may hold newer state than the read returns, so it keeps its own.
  function sqliteDetailGuard(since = threadLoadSeq): (threadId: string) => boolean {
    const writing = new Set(sqliteDetailWrites.keys());
    return (threadId) => !writing.has(threadId) && (appliedThreadLoad.get(threadId) ?? 0) <= since;
  }

  // A SQLite copy may still hold an older revision of a draft this session saw confirmed, for
  // instance a seal whose Undo never reached SQLite. Draft revisions only grow, so the newer one
  // stays; a draft SQLite no longer holds stays removed.
  function fromSqlite(threadId: string, detail: ConversationDetail): ConversationDetail {
    const mine = detailCache.value[threadId]?.drafts ?? [];
    const drafts = detail.drafts.map((d) => {
      const known = mine.find((m) => m.name === d.name);
      return known && known.draft_revision > d.draft_revision ? known : d;
    });
    return { ...detail, drafts };
  }
  let refreshingBootPromise: Promise<boolean> | null = null;

  const currentUser = ref<string>(boot.user);
  const currentUserFullName = ref<string>(boot.user_full_name);
  const brandName = ref<string>(boot.brand_name);
  const brandLogo = ref<string>(boot.brand_logo);
  const installedApps = ref<readonly FrappeAppEntry[]>(boot.apps);
  const teammates = ref<readonly TeammateSummary[]>(boot.teammates);
  const savedAccounts = ref<EmailAccountSummary[]>([]);
  const accountChanges = ref<{ name: string; enabled: boolean }[]>([]);
  let accountWrite: Promise<boolean> | undefined;
  let accountRevision = 0;
  const accounts = computed({
    get() {
      if (!accountChanges.value.length) return savedAccounts.value;
      const pending = new Map(accountChanges.value.map(({ name, enabled }) => [name, enabled]));
      return savedAccounts.value.map((acct) => ({
        ...acct, enabled_in_mailclient: pending.get(acct.name) ?? acct.enabled_in_mailclient,
      }));
    },
    set(rows: EmailAccountSummary[]) { savedAccounts.value = rows; },
  });
  const imapSyncConfigs = ref<Record<string, ImapSyncConfig>>({});
  const selectedAccount = ref<string | null>(null);
  const activeFolder = ref<ViewFolder>("inbox");
  const activeSplit = ref<ActiveSplitSelection>("all");
  const searchQuery = ref<string>("");

  const conversations = ref<ConversationRow[]>([]);
  const selectedThreadId = ref<string | null>(null);
  const selectedThreadIds = ref<string[]>([]);
  const selectionAnchorThreadId = ref<string | null>(null);
  const detailCache = ref<Record<string, ConversationDetail>>({});
  const proposals = ref<ProposalItem[]>([]);
  const decidedProposals = new Set<string>();
  const todos = ref<TodoItem[]>([]);
  const presenceByThread = ref<Record<string, string[]>>({});
  const typingByThread = ref<Record<string, string[]>>({});
  const commentDrafts = ref(new Map<string, { text: string; sending: boolean }>());
  const activeVerbs = ref<DocTypeVerb[]>([]);

  const latestSeq = ref<number>(0);
  let listRequest = 0;
  let publishedList = 0;
  let publishedProposals = 0;
  let publishedTodos = 0;
  const loading = ref<boolean>(false);
  let bootstrapRequest = 0;
  const toast = ref<ToastNotice | null>(null);
  const lastUndoable = ref<readonly UndoableItem[] | null>(null);
  let triageCommand = 0;
  const perfSamples = ref<PerfSample[]>([]);
  const pendingTriage = new Map<string, { before: ConversationRow; result: Promise<boolean> }>();
  const pendingFlags = new Map<string, { before: boolean }[]>();
  let toastTimer: ReturnType<typeof setTimeout> | null = null;
  let toastRemainingMs = 0;
  let toastStartedAt = 0;

  const showCommandPalette = ref<boolean>(false);
  const showSettingsDialog = ref<boolean>(false);
  const settingsTab = ref<SettingsTab>("general");
  const showSnoozeDialog = ref<boolean>(false);
  const snoozeMode = ref<"snooze" | "reply_reminder">("snooze");
  const showLinkDialog = ref<boolean>(false);
  const showTodoDialog = ref<boolean>(false);
  const showComposer = ref<boolean>(false);
  const activeDraft = ref<DraftItem | null>(null);
  const composeSession = ref<ComposeSession | null>(null);
  const composerMinimized = ref<boolean>(false);
  const composerSaving = ref<boolean>(false);
  // Shallow so each state keeps its identity: an async step applies its result only while
  // the state it started from is still current, which also scopes it to its session.
  const composerSend = shallowRef<ComposerSend>(EDITING);
  let composerSendTimer: ReturnType<typeof setTimeout> | null = null;
  // Threads whose composer closed mid-send: their cached drafts may predate the server's answer,
  // so the next reply composer opens only from a live load.
  const composeNeedsLiveLoad = new Set<string>();
  let composeSessionSeq = 0;
  const settings = ref<AppSettings>(loadUserSettings(boot.user, boot.user_settings));
  const modalReaderOpen = ref<boolean>(false);
  const isMobileViewport = ref<boolean>(
    typeof window !== "undefined" ? window.innerWidth < 768 : false,
  );
  const mobileNavOpen = ref<boolean>(false);
  const mobileReaderOpen = ref<boolean>(false);
  const mobileContextOpen = ref<boolean>(false);
  let settingsSyncTimer: ReturnType<typeof setTimeout> | null = null;
  let settingsQueue = { tail: Promise.resolve() };
  let imapRevision = 0;

  function setMobileViewport(mobile: boolean): void {
    isMobileViewport.value = mobile;
    if (!mobile) {
      mobileNavOpen.value = false;
      mobileReaderOpen.value = false;
      mobileContextOpen.value = false;
    }
  }

  function applyBootPayload(nextBoot: BootPayload, activateRustProfile = true): void {
    lastBootForSnapshot = nextBoot;
    setRuntimeBootPayload(nextBoot);
    currentUser.value = nextBoot.user;
    currentUserFullName.value = nextBoot.user_full_name;
    brandName.value = nextBoot.brand_name;
    brandLogo.value = nextBoot.brand_logo;
    installedApps.value = nextBoot.apps;
    teammates.value = nextBoot.teammates;
    settings.value = loadUserSettings(nextBoot.user, nextBoot.user_settings);
    authState.value = "authenticated";
    if (
      activateRustProfile &&
      isDesktop.value &&
      serverUrl.value &&
      nextBoot.user &&
      nextBoot.user !== "Guest"
    ) {
      void platform.setActiveProfile(serverUrl.value, nextBoot.user, nextBoot.csrf_token);
    }
  }

  function mailboxGuard(): () => boolean {
    const reset = lastResetLoadSeq;
    const server = serverUrl.value;
    const user = currentUser.value;
    return () => reset === lastResetLoadSeq && server === serverUrl.value && user === currentUser.value;
  }

  function resetMailboxState(): void {
    if (settingsSyncTimer !== null) clearTimeout(settingsSyncTimer);
    settingsSyncTimer = null;
    settingsQueue = { tail: Promise.resolve() };
    pendingFlags.clear();
    pendingTriage.clear();
    lastUndoable.value = null;
    accountChanges.value = [];
    accountWrite = undefined;
    accounts.value = [];
    imapSyncConfigs.value = {};
    selectedAccount.value = null;
    conversations.value = [];
    selectedThreadId.value = null;
    selectedThreadIds.value = [];
    selectionAnchorThreadId.value = null;
    detailCache.value = {};
    proposals.value = [];
    decidedProposals.clear();
    todos.value = [];
    presenceByThread.value = {};
    typingByThread.value = {};
    commentDrafts.value = new Map();
    activeVerbs.value = [];
    latestSeq.value = 0;
    loading.value = false;
    publishedList = ++listRequest;
    lastResetLoadSeq = ++threadLoadSeq;
    pendingThreadLoad.clear();
    composeSessionSeq += 1;
    showComposer.value = false;
    activeDraft.value = null;
    composeSession.value = null;
    modalReaderOpen.value = false;
    mobileNavOpen.value = false;
    mobileReaderOpen.value = false;
    mobileContextOpen.value = false;
    pendingSyncCount.value = 0;
    conflictSyncCount.value = 0;
    syncingOutbox.value = false;
    refreshingBootPromise = null;
    isOffline.value = false;
    searchQuery.value = "";
    offlineHits.value = null;
    snapshotEdge.value = OPEN_EDGE;
    olderPaging.value = null;
    olderLoad.value = null;
    profileEpoch += 1;
    accountsConfirmed = false;
    pendingOfflineDraft = null;
    composerSaving.value = false;
    setComposerSend(EDITING);
  }

  function grantedRows(rows: readonly unknown[]): ConversationRow[] {
    const typed = rows as ConversationRow[];
    if (!accountsConfirmed) return typed;
    const granted = new Set(accounts.value.map((a) => a.name));
    return typed.filter((r) => granted.has(r.email_account));
  }

  /** Drops rows and details of accounts the latest confirmed account list no longer grants, even when it is empty. */
  function dropRevokedAccounts(): void {
    accountsConfirmed = true;
    const granted = new Set(accounts.value.map((a) => a.name));
    const revoked = (account: string): boolean => !granted.has(account);
    const selected = selectedThreadId.value;
    const selectedRow = conversations.value.find((r) => r.thread_id === selected);
    const selectedDetail = selected ? detailCache.value[selected] : undefined;
    conversations.value = conversations.value.filter((r) => !revoked(r.email_account));
    detailCache.value = Object.fromEntries(
      Object.entries(detailCache.value).filter(([, d]) => !revoked(d.thread.email_account)),
    );
    if (selectedAccount.value && revoked(selectedAccount.value)) selectedAccount.value = null;
    selectedThreadIds.value = selectedThreadIds.value.filter((id) => conversations.value.some((r) => r.thread_id === id));
    const selectedAccountName = selectedRow?.email_account ?? selectedDetail?.thread.email_account;
    if (selectedAccountName && revoked(selectedAccountName)) {
      selectedThreadId.value = null;
      modalReaderOpen.value = false;
      mobileReaderOpen.value = false;
      mobileContextOpen.value = false;
    }
  }

  function applyOfflineSnapshot(
    snap: OfflineSnapshotData,
    current: (threadId: string) => boolean,
    older: readonly ConversationRow[] = [],
    reload?: { request: number; revision: number; imapAtStart: number; statusAtStart: number },
  ): boolean {
    const request = reload?.request ?? ++listRequest;
    if (!publishList(request, snap, older)) return false;
    const rows = snap.conversations as ConversationRow[];
    const last = rows.at(-1);
    snapshotEdge.value = { before: last ? cursorOf(last) : null, done: rows.length < SQLITE_SNAPSHOT_ROWS };
    if (!reload || reload.revision === accountRevision) accounts.value = snap.accounts as EmailAccountSummary[];
    const details = Object.entries(snap.details as Record<string, ConversationDetail>)
      .filter(([tid]) => current(tid))
      .map(([tid, detail]) => [tid, fromSqlite(tid, detail)]);
    detailCache.value = { ...detailCache.value, ...Object.fromEntries(details) };
    dropRevokedAccounts();
    publishProposals(request, snap.proposals as ProposalItem[]);
    publishTodos(request, snap.todos as TodoItem[]);
    if (!reload || reload.imapAtStart === imapRevision) imapSyncConfigs.value = snap.imap_configs as Record<string, ImapSyncConfig>;
    if (!reload || reload.statusAtStart === syncStatusRevision) {
      pendingSyncCount.value = snap.pending_outbox_count;
      conflictSyncCount.value = snap.conflict_outbox_count ?? 0;
    }
    if (!reload && !selectedThreadId.value && visibleConversations.value[0]) {
      selectedThreadId.value = visibleConversations.value[0].thread_id;
    }
    return true;
  }

  async function refreshLiveBootIfNeeded(force = false): Promise<boolean> {
    if (!isDesktop.value || !isAuthenticated.value) return false;
    if (refreshingBootPromise) return refreshingBootPromise;
    if (!force && getBootPayload().csrf_token) return true;
    const current = mailboxGuard();
    const pending = (async () => {
      try {
        const freshBoot = await fetchBootContext();
        if (!current() || !isAuthenticated.value) return false;
        if (freshBoot.user === "Guest" || freshBoot.user !== currentUser.value) {
          handleSessionExpired();
          return false;
        }
        applyBootPayload(freshBoot, true);
        return true;
      } catch (err) {
        if (current() && isAuthenticated.value && err instanceof MailApiError && err.code === "UNAUTHENTICATED") {
          handleSessionExpired();
        }
        return false;
      }
    })();
    refreshingBootPromise = pending;
    try {
      return await pending;
    } finally {
      if (refreshingBootPromise === pending) refreshingBootPromise = null;
    }
  }

  function applySyncStatus(evt: SyncStatusEvent): void {
    if (!isAuthenticated.value || !evt.authenticated ||
        evt.server_url !== serverUrl.value || evt.user !== currentUser.value) return;
    syncStatusRevision++;
    isOffline.value = evt.is_offline;
    syncingOutbox.value = evt.syncing;
    pendingSyncCount.value = evt.pending_outbox_count;
    conflictSyncCount.value = evt.conflict_outbox_count;
    if (evt.latest_seq > latestSeq.value) {
      latestSeq.value = evt.latest_seq;
    }
    if (!evt.is_offline && isAuthenticated.value && !getBootPayload().csrf_token) {
      void refreshLiveBootIfNeeded();
    }
  }

  /** Re-reads `paging`'s view from `from` down to the depth it had reached, so deleted rows below the snapshot drop out. */
  async function requeryPaging(
    sqlite: NonNullable<typeof platform.offlineStore>,
    server: string,
    user: string,
    paging: NativePaging,
    from: OfflinePageCursor | null,
  ): Promise<{ readonly rows: ConversationRow[]; readonly paging: NativePaging }> {
    const rows: ConversationRow[] = [];
    let before = from;
    try {
      do {
        const page = await sqlite.queryConversations(server, user, {
          ...paging.filter,
          before,
          limit: SQLITE_SNAPSHOT_ROWS,
        });
        rows.push(...(page.rows as ConversationRow[]));
        before = page.next_before;
      } while (before && (paging.done || !paging.before || isBefore(paging.before, before)));
      return { rows, paging: { ...paging, before, done: before === null, failed: false } };
    } catch {
      return { rows: [], paging: { ...paging, before: from, done: false, failed: true } };
    }
  }

  async function reloadFromSqlite(): Promise<void> {
    const sqlite = platform.offlineStore;
    const reqServer = serverUrl.value;
    const reqUser = currentUser.value;
    if (!sqlite || !reqServer || !reqUser || reqUser === "Guest") {
      return;
    }
    const sameMailbox = mailboxGuard();
    const since = threadLoadSeq;
    const writing = new Map([...sqliteDetailWrites].map(([tid, writes]) => [tid, [...writes]]));
    const current = sqliteDetailGuard(since);
    const reload = {
      request: ++listRequest, revision: accountRevision, imapAtStart: imapRevision, statusAtStart: syncStatusRevision,
    };
    const seq = ++reloadSeq;
    const key = olderPagingKey.value;
    const stale = () => !sameMailbox() || seq !== reloadSeq || key !== olderPagingKey.value;
    const paging = olderPaging.value?.key === olderPagingKey.value ? olderPaging.value : null;
    const query = viewFilter.value.query;
    let snap: OfflineSnapshotData | null;
    try {
      snap = await sqlite.loadSnapshot(reqServer, reqUser);
    } catch {
      return;
    }
    if (!snap || stale()) return;
    const last = snap.conversations.at(-1) as ConversationRow | undefined;
    const done = snap.conversations.length < SQLITE_SNAPSHOT_ROWS;
    const [older, hits] = await Promise.all([
      paging?.filter.query
        ? requeryPaging(sqlite, reqServer, reqUser, paging, null)
        : paging && !done
          ? requeryPaging(sqlite, reqServer, reqUser, paging, last ? cursorOf(last) : null)
          : null,
      query && query.length >= 2 ? sqlite.searchRows(reqServer, reqUser, query, 100) : null,
    ]);
    if (stale()) return;
    if (!applyOfflineSnapshot(snap, current, [...(older?.rows ?? []), ...((hits?.rows ?? []) as ConversationRow[])], reload)) return;
    olderLoad.value = null;
    olderPaging.value = older?.paging ?? null;
    offlineHits.value = query
      ? { query, ids: new Set([...(hits?.thread_ids ?? []), ...(older?.rows ?? []).map((r) => r.thread_id)]) }
      : null;
    const currentSnapshot = () => sameMailbox() && publishedList === reload.request;
    const selected = selectedThreadId.value;
    if (selected) {
      const currentDetail = sqliteDetailGuard();
      const freshDetail = await sqlite.getDetail(reqServer, reqUser, selected);
      if (freshDetail && currentSnapshot() && currentDetail(selected)) {
        detailCache.value = { ...detailCache.value, [selected]: fromSqlite(selected, freshDetail as unknown as ConversationDetail) };
      } else if (!freshDetail && currentSnapshot() && currentDetail(selected) &&
          selectedThreadId.value === selected && !conversations.value.some((row) => row.thread_id === selected)) {
        const rest = { ...detailCache.value };
        delete rest[selected];
        detailCache.value = rest;
        selectedThreadId.value = null;
        reconcileSelectionAfterAccountChange();
      }
    }
    // A detail skipped only because its own SQLite write was in flight is read once more after that
    // write settles: SQLite then holds the newer of the two, and a load or save claimed since still wins.
    const skipped = [...writing].filter(([tid]) => tid === selected || tid in snap.details);
    await Promise.all(
      skipped.map(async ([tid, writes]) => {
        await Promise.allSettled(writes);
        if (!currentSnapshot()) return;
        const afterWrites = sqliteDetailGuard(since);
        const detail = await sqlite.getDetail(reqServer, reqUser, tid);
        if (detail && currentSnapshot() && afterWrites(tid)) {
          detailCache.value = { ...detailCache.value, [tid]: fromSqlite(tid, detail as unknown as ConversationDetail) };
        }
      }),
    );
  }

  function handleSessionExpired(): void {
    if (!isDesktop.value) return;
    switchServer();
    showToast({ message: "Session expired — please sign in again.", tone: "amber" });
  }

  async function enqueueOfflineMutation(
    opName: MailOperationName,
    params: Record<string, unknown>,
    via: ActorVia,
    opId: string = makeOpId(),
    server: string = serverUrl.value,
    user: string = currentUser.value,
  ): Promise<boolean> {
    const sqlite = platform.offlineStore;
    if (!sqlite || !server || !user || user === "Guest") {
      return false;
    }
    try {
      const nextCount = await sqlite.enqueueOp(server, user, {
        op_id: opId,
        op_name: opName,
        method: "POST",
        params,
        via,
      });
      if (serverUrl.value !== server || currentUser.value !== user) return true;
      pendingSyncCount.value = nextCount;
      isOffline.value = true;
      void persistCache();
      return true;
    } catch {
      return false;
    }
  }

  async function flushOutbox(): Promise<{ synced: number; remaining: number }> {
    if (
      !platform.offlineStore ||
      syncingOutbox.value ||
      !isAuthenticated.value ||
      !serverUrl.value ||
      !currentUser.value ||
      currentUser.value === "Guest"
    ) {
      return { synced: 0, remaining: pendingSyncCount.value };
    }

    const current = mailboxGuard();
    const statusAtStart = syncStatusRevision;
    syncingOutbox.value = true;
    try {
      const res = await platform.triggerSyncOutbox(true);
      if (!current()) return { synced: 0, remaining: pendingSyncCount.value };
      if (statusAtStart === syncStatusRevision) {
        isOffline.value = res.is_offline;
        pendingSyncCount.value = res.pending;
        conflictSyncCount.value = res.conflicts;
      }
      const conflicts = conflictSyncCount.value;
      if (res.synced > 0) {
        if (statusAtStart === syncStatusRevision) isOffline.value = false;
        pendingOfflineDraft = null;
        await refreshLiveBootIfNeeded();
        if (!current()) return { synced: 0, remaining: pendingSyncCount.value };
        await reloadFromSqlite();
        if (!current()) return { synced: 0, remaining: pendingSyncCount.value };
        showToast({
          message:
            res.synced === 1 ? "Synced 1 offline change." : `Synced ${res.synced} offline changes.`,
          tone: "success",
        });
      } else if (conflicts > 0) {
        showToast({
          message: `${conflicts} offline change${conflicts === 1 ? "" : "s"} hit a conflict and were preserved locally.`,
          tone: "amber",
        });
      } else if (isOffline.value && pendingSyncCount.value === 0 && await refreshLiveBootIfNeeded(true) && current()) {
        isOffline.value = false;
        await bootstrap();
      }
      return { synced: res.synced, remaining: pendingSyncCount.value };
    } finally {
      if (current()) syncingOutbox.value = false;
    }
  }

  async function retrySyncConflicts(): Promise<void> {
    const sqlite = platform.offlineStore;
    if (!sqlite || !serverUrl.value || !currentUser.value || currentUser.value === "Guest") return;
    const current = mailboxGuard();
    const statusAtStart = syncStatusRevision;
    const count = await sqlite.retryConflicts(serverUrl.value, currentUser.value);
    if (current() && count > 0) {
      if (statusAtStart === syncStatusRevision) conflictSyncCount.value = 0;
      await flushOutbox();
    }
  }

  async function discardSyncConflicts(): Promise<void> {
    const sqlite = platform.offlineStore;
    if (!sqlite || !serverUrl.value || !currentUser.value || currentUser.value === "Guest") return;
    const current = mailboxGuard();
    const statusAtStart = syncStatusRevision;
    const count = await sqlite.discardConflicts(serverUrl.value, currentUser.value);
    if (current() && count > 0) {
      if (statusAtStart === syncStatusRevision) conflictSyncCount.value = 0;
      showToast({
        message: `Discarded ${count} conflicted offline change${count === 1 ? "" : "s"}.`,
        tone: "neutral",
      });
    }
  }

  function addOfflineHits(query: string, ids: readonly string[]): void {
    const prev = offlineHits.value?.query === query ? offlineHits.value.ids : [];
    offlineHits.value = { query, ids: new Set([...prev, ...ids]) };
  }

  watch(
    [() => searchQuery.value.trim(), serverUrl, currentUser],
    async ([query], _previous, onCleanup) => {
      offlineHits.value = null;
      const sqlite = platform.offlineStore;
      const server = serverUrl.value;
      const user = currentUser.value;
      if (!sqlite || !server || user === "Guest" || query.length < 2) return;
      const seq = reloadSeq;
      const current = mailboxGuard();
      let active = true;
      onCleanup(() => { active = false; });
      const hits = await sqlite.searchRows(server, user, query, 100).catch(() => null);
      if (!hits || !active || !current() || seq !== reloadSeq) return;
      addOfflineHits(query, hits.thread_ids);
      if (hits.rows.length) conversations.value = upsertConversations(conversations.value, grantedRows(hits.rows));
    },
    { flush: "sync" },
  );

  async function initializeDesktopSession(): Promise<void> {
    if (!isDesktop.value) return;
    authState.value = "checking";
    const epoch = profileEpoch;
    const saved = await platform.getSavedServerUrl();
    const recent = await platform.getRecentServerUrls();
    if (epoch !== profileEpoch || authState.value !== "checking") return;
    serverUrl.value = saved;
    recentServerUrls.value = recent;
    if (!saved) {
      switchServer();
      return;
    }

    const sqlite = platform.offlineStore;
    const current = sqliteDetailGuard();
    const cachedSnap = sqlite ? await sqlite.loadSnapshot(saved) : null;
    if (epoch !== profileEpoch || authState.value !== "checking") return;
    const cachedBoot =
      cachedSnap?.boot && typeof cachedSnap.boot === "object"
        ? (cachedSnap.boot as unknown as BootPayload)
        : null;
    // A boot saved under another profile's scope must never unlock this one.
    const cachedUser =
      cachedBoot?.user && cachedBoot.user !== "Guest" && cachedBoot.user.toLowerCase() === cachedSnap?.user.toLowerCase()
        ? cachedBoot.user
        : null;

    let remoteBoot: BootPayload;
    try {
      remoteBoot = await fetchBootContext();
    } catch (err) {
      if (epoch !== profileEpoch || authState.value !== "checking") return;
      if (cachedSnap && cachedBoot && cachedUser && isNetworkError(err)) {
        applyOfflineSnapshot(cachedSnap, current);
        applyBootPayload(cachedBoot, true);
        isOffline.value = true;
        showToast({
          message: "Offline mode — using local SQLite mailbox cache.",
          tone: "neutral",
        });
        return;
      }
      switchServer();
      return;
    }

    if (epoch !== profileEpoch || authState.value !== "checking") return;
    isOffline.value = false;
    if (cachedSnap && cachedUser && cachedUser === remoteBoot.user) {
      applyOfflineSnapshot(cachedSnap, current);
    } else {
      resetMailboxState();
    }
    applyBootPayload(remoteBoot, true);
    const sameMailbox = mailboxGuard();
    if (pendingSyncCount.value > 0) await flushOutbox();
    if (sameMailbox()) await bootstrap();
  }

  async function connectAndLogin(
    url: string,
    credentials: { usr?: string; pwd?: string; tmpId?: string; otp?: string },
  ): Promise<FrappeLoginOutcome> {
    const normalized = await platform.setServerUrl(url);
    serverUrl.value = normalized;
    recentServerUrls.value = await platform.getRecentServerUrls();
    const outcome = await loginWithFrappeCredentials(credentials);
    if (outcome.status === "authenticated") {
      resetMailboxState();
      applyBootPayload(outcome.boot, true);
      await bootstrap();
    }
    return outcome;
  }

  function switchServer(): void {
    if (!isDesktop.value) return;
    void platform.clearActiveProfile();
    clearDesktopSession();
  }

  function clearDesktopSession(): void {
    dismissToast();
    resetMailboxState();
    lastBootForSnapshot = null;
    setRuntimeBootPayload(null);
    currentUser.value = "Guest";
    currentUserFullName.value = "Guest";
    teammates.value = [];
    authState.value = "login_required";
    void platform.setUnreadBadge(0);
  }

  async function logout(): Promise<void> {
    const prevServer = serverUrl.value;
    const prevUser = currentUser.value;
    try {
      await logoutFrappe();
    } catch {
      // Allow logout even if offline.
    }
    if (isDesktop.value) {
      await platform.clearActiveProfile();
      if (prevServer) {
        await platform.clearServerSession(prevServer);
      }
      if (platform.offlineStore && prevServer && prevUser && prevUser !== "Guest") {
        // Always preserve pending/conflicted outbox rows atomically in SQLite on sign-out.
        await platform.offlineStore.clearScope(prevServer, prevUser, true);
      }
      clearDesktopSession();
    }
  }

  function openSettings(tab: SettingsTab = "general"): void {
    settingsTab.value = tab;
    showSettingsDialog.value = true;
  }

  // Custom splits, IMAP mode and folder discovery all write the same account config.
  function postSetting<T>(
    op: "save_user_settings" | "save_imap_sync_config" | "discover_imap_folders",
    params: Record<string, unknown>,
  ): Promise<T | null> {
    const queue = settingsQueue;
    const user = currentUser.value;
    const server = serverUrl.value;
    const current = () => queue === settingsQueue && user === currentUser.value && server === serverUrl.value;
    const result = queue.tail.then(async () => {
      if (!current()) return null;
      try {
        const saved = await callMailApi<T>(op, params);
        return current() ? saved : null;
      } catch (err) {
        if (current()) throw err;
        return null;
      }
    });
    queue.tail = result.then(() => undefined, () => undefined);
    return result;
  }

  function scheduleServerSettingsSync(next: AppSettings): void {
    if (currentUser.value === "Guest") return;
    const user = currentUser.value;
    const server = serverUrl.value;
    if (settingsSyncTimer !== null) {
      clearTimeout(settingsSyncTimer);
    }
    settingsSyncTimer = setTimeout(() => {
      settingsSyncTimer = null;
      if (user !== currentUser.value || server !== serverUrl.value) return;
      void postSetting("save_user_settings", { settings: next }).catch(() => {
        // Best-effort server sync; localStorage remains immediate source.
      });
    }, 180);
  }

  function updateSettings(patch: Partial<AppSettings>, syncToServer = true): void {
    const next: AppSettings = {
      ...settings.value,
      ...patch,
      splitListPercent: Math.min(
        72,
        Math.max(22, Math.round(patch.splitListPercent ?? settings.value.splitListPercent)),
      ),
      customSplits:
        patch.customSplits !== undefined
          ? sanitizeCustomSplits(patch.customSplits)
          : settings.value.customSplits,
    };
    settings.value = next;
    if (next.readerLayout !== "modal") {
      modalReaderOpen.value = false;
    }
    if (!next.enableSplitInbox && activeSplit.value !== "all") {
      activeSplit.value = "all";
    } else if (activeSplit.value.startsWith("custom:")) {
      const targetId = activeSplit.value.slice("custom:".length);
      const stillEnabled = next.customSplits.some((s) => s.id === targetId && s.enabled);
      if (!stillEnabled) {
        activeSplit.value = "all";
      }
    }
    try {
      window.localStorage.setItem(settingsStorageKey(currentUser.value), JSON.stringify(next));
    } catch {
      // Ignore storage quota errors in restricted browsing contexts.
    }
    if (syncToServer) {
      scheduleServerSettingsSync(next);
    }
  }

  function addCustomSplit(input: Omit<CustomSplitInbox, "id">): CustomSplitInbox {
    const id = `sp_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
    const created: CustomSplitInbox = {
      id,
      name: input.name.trim().slice(0, 40),
      enabled: input.enabled,
      senders: sanitizeStringList(input.senders),
      keywords: sanitizeStringList(input.keywords),
      accounts: sanitizeStringList(input.accounts),
      unreadOnly: input.unreadOnly,
      imapFolder: input.imapFolder.trim().slice(0, 120),
    };
    updateSettings({
      enableSplitInbox: true,
      customSplits: [...settings.value.customSplits, created],
    });
    return created;
  }

  function updateCustomSplit(id: string, patch: Partial<Omit<CustomSplitInbox, "id">>): void {
    const nextSplits = settings.value.customSplits.map((split) =>
      split.id === id
        ? {
            ...split,
            ...patch,
            name: patch.name !== undefined ? patch.name.trim().slice(0, 40) : split.name,
            senders: patch.senders !== undefined ? sanitizeStringList(patch.senders) : split.senders,
            keywords:
              patch.keywords !== undefined ? sanitizeStringList(patch.keywords) : split.keywords,
            accounts:
              patch.accounts !== undefined ? sanitizeStringList(patch.accounts) : split.accounts,
            imapFolder:
              patch.imapFolder !== undefined ? patch.imapFolder.trim().slice(0, 120) : split.imapFolder,
          }
        : split,
    );
    updateSettings({ customSplits: nextSplits });
  }

  function deleteCustomSplit(id: string): void {
    const nextSplits = settings.value.customSplits.filter((split) => split.id !== id);
    if (activeSplit.value === `custom:${id}`) {
      activeSplit.value = "all";
    }
    updateSettings({ customSplits: nextSplits });
  }

  function countForCustomSplit(split: CustomSplitInbox): number {
    return conversations.value.filter(
      (row) =>
        row.folder_state === "inbox" &&
        !disabledAccountSet.value.has(row.email_account) &&
        (!selectedAccount.value || row.email_account === selectedAccount.value) &&
        matchesCustomSplit(row, split),
    ).length;
  }

  function resetSettings(): void {
    activeSplit.value = "all";
    updateSettings(DEFAULT_SETTINGS);
  }

  async function openThread(threadId: string, startMs?: number): Promise<void> {
    if (isMobileViewport.value) {
      mobileReaderOpen.value = true;
      mobileContextOpen.value = false;
    } else if (settings.value.readerLayout === "modal") {
      modalReaderOpen.value = true;
    }
    await selectThread(threadId, startMs);
  }

  const host = window as unknown as PerfTelemetryHost;
  host.mailclientPerf = {
    samples: perfSamples.value,
    summary: () => {
      const sorted = perfSamples.value.map((s) => s.ms).toSorted((a, b) => a - b);
      return {
        count: sorted.length,
        p50: computePercentile(sorted, 50),
        p95: computePercentile(sorted, 95),
        p99: computePercentile(sorted, 99),
        max: sorted.length > 0 ? Number((sorted[sorted.length - 1] ?? 0).toFixed(2)) : 0,
      };
    },
    reset: () => {
      perfSamples.value.splice(0, perfSamples.value.length);
    },
  };

  function recordLocalLatency(action: string, startMs: number): void {
    requestAnimationFrame(() => {
      const elapsed = Number((performance.now() - startMs).toFixed(2));
      perfSamples.value.push({ action, ms: elapsed, ts: Date.now() });
      if (perfSamples.value.length > 500) {
        perfSamples.value.shift();
      }
    });
  }

  function clearToastTimer(): void {
    if (toastTimer !== null) {
      clearTimeout(toastTimer);
      toastTimer = null;
    }
  }

  function dismissToast(): void {
    clearToastTimer();
    toastRemainingMs = 0;
    toast.value = null;
  }

  function scheduleToastDismiss(delayMs: number): void {
    clearToastTimer();
    toastRemainingMs = delayMs;
    toastStartedAt = Date.now();
    toastTimer = setTimeout(() => {
      toastTimer = null;
      toastRemainingMs = 0;
      toast.value = null;
    }, delayMs);
  }

  function pauseToastTimer(): void {
    if (toastTimer === null) return;
    clearToastTimer();
    const elapsed = Date.now() - toastStartedAt;
    toastRemainingMs = Math.max(1000, toastRemainingMs - elapsed);
  }

  function resumeToastTimer(): void {
    if (!toast.value || toastTimer !== null || toastRemainingMs <= 0) return;
    scheduleToastDismiss(toastRemainingMs);
  }

  function showToast(notice: Omit<ToastNotice, "id"> & { durationMs?: number }): void {
    const { durationMs, ...rest } = notice;
    toast.value = { ...rest, id: makeOpId() };
    if (rest.undoable && rest.undoable.length > 0) {
      lastUndoable.value = rest.undoable;
    }
    const defaultMs =
      rest.undoable && rest.undoable.length > 0
        ? 5000
        : rest.tone === "error" || rest.tone === "amber"
          ? 5500
          : 3200;
    scheduleToastDismiss(durationMs ?? defaultMs);
  }

  const enabledAccounts = computed<EmailAccountSummary[]>(() =>
    accounts.value.filter((acct) => acct.enabled_in_mailclient),
  );

  const disabledAccounts = computed<EmailAccountSummary[]>(() =>
    accounts.value.filter((acct) => !acct.enabled_in_mailclient),
  );

  const disabledAccountSet = computed<Set<string>>(
    () => new Set(disabledAccounts.value.map((acct) => acct.name)),
  );

  function isAccountEnabled(accountName: string): boolean {
    return !disabledAccountSet.value.has(accountName);
  }

  const imapFolder = computed(() =>
    activeFolder.value === "sent" || activeFolder.value === "junk" ? activeFolder.value : null,
  );

  const visibleConversations = computed<ConversationRow[]>(() => {
    if (imapFolder.value || activeFolder.value === "proposals" || activeFolder.value === "todos") return [];
    const rawQuery = searchQuery.value.trim();
    const query = rawQuery.toLowerCase();
    const hitIds = offlineHits.value?.query === rawQuery ? offlineHits.value.ids : null;
    return conversations.value.filter((row) => {
      if (disabledAccountSet.value.has(row.email_account)) return false;
      if (selectedAccount.value && row.email_account !== selectedAccount.value) return false;
      if (activeFolder.value === "starred" && !row.starred) return false;
      if (activeFolder.value === "pinned" && !row.pinned) return false;
      if (
        activeFolder.value === "inbox" ||
        activeFolder.value === "archived" ||
        activeFolder.value === "snoozed" ||
        activeFolder.value === "trashed"
      ) {
        if (row.folder_state !== activeFolder.value) return false;
      }
      if (activeFolder.value === "inbox" && settings.value.enableSplitInbox && activeSplit.value !== "all") {
        if (activeSplit.value.startsWith("custom:")) {
          const customId = activeSplit.value.slice("custom:".length);
          const customSplit = settings.value.customSplits.find(
            (s) => s.id === customId && s.enabled,
          );
          if (customSplit && !matchesCustomSplit(row, customSplit)) return false;
        } else if (row.split_category !== activeSplit.value) {
          return false;
        }
      }
      if (query) {
        const hay = `${row.subject} ${row.snippet} ${row.participants.join(" ")}`.toLowerCase();
        const ftsHit = hitIds?.has(row.thread_id) ?? false;
        if (!hay.includes(query) && !ftsHit) return false;
      }
      return true;
    });
  });

  const viewFilter = computed<ViewFilter>(() => ({
    folder: activeFolder.value,
    emailAccount: selectedAccount.value,
    query: searchQuery.value.trim() || null,
  }));
  const olderPagingKey = computed<string>(() => JSON.stringify(viewFilter.value));
  const activePaging = computed<NativePaging | null>(() =>
    olderPaging.value?.key === olderPagingKey.value ? olderPaging.value : null,
  );
  const loadingOlder = computed<boolean>(() => olderLoad.value?.key === olderPagingKey.value);
  const olderLoadFailed = computed<boolean>(() => activePaging.value?.failed ?? false);

  const canLoadOlder = computed<boolean>(() => {
    if (!platform.offlineStore || imapFolder.value || activeFolder.value === "proposals" || activeFolder.value === "todos") return false;
    const paging = activePaging.value;
    return paging ? !paging.done && !paging.failed : Boolean(viewFilter.value.query) || !snapshotEdge.value.done;
  });

  async function loadOlderConversations(): Promise<void> {
    const sqlite = platform.offlineStore;
    const reqServer = serverUrl.value;
    const reqUser = currentUser.value;
    if (!sqlite || loadingOlder.value || !canLoadOlder.value || !reqServer || reqUser === "Guest") return;
    const key = olderPagingKey.value;
    const filter = viewFilter.value;
    // A search scans from the top: FTS hits are capped, so body hits inside the snapshot window need the scoped query too.
    const before = activePaging.value ? activePaging.value.before : filter.query ? null : snapshotEdge.value.before;
    const token = { key };
    olderLoad.value = token;
    try {
      const page = await sqlite.queryConversations(reqServer, reqUser, { ...filter, before, limit: OLDER_PAGE_ROWS });
      if (olderLoad.value !== token || key !== olderPagingKey.value) return;
      const rows = grantedRows(page.rows);
      if (filter.query) addOfflineHits(filter.query, rows.map((r) => r.thread_id));
      conversations.value = upsertConversations(conversations.value, rows);
      olderPaging.value = { key, filter, before: page.next_before, done: page.next_before === null, failed: false };
    } catch {
      if (olderLoad.value !== token || key !== olderPagingKey.value) return;
      olderPaging.value = { key, filter, before, done: false, failed: true };
    } finally {
      if (olderLoad.value === token) olderLoad.value = null;
    }
  }

  function retryOlderConversations(): void {
    const paging = activePaging.value;
    if (paging?.failed) olderPaging.value = { ...paging, failed: false };
    void loadOlderConversations();
  }

  const activeConversation = computed<ConversationDetail | null>(() => {
    if (!selectedThreadId.value) return null;
    const detail = detailCache.value[selectedThreadId.value] ?? null;
    if (detail && disabledAccountSet.value.has(detail.thread.email_account)) return null;
    return detail;
  });

  // A checkbox or cache refresh can change the target. Replacing a snapshot of the
  // same document revision must keep the menu, since SQLite does not reload actions.
  const activeEntity = computed(() => activeConversation.value?.context_lens?.linked_entities[0]);
  let verbRequest = 0;
  watch(
    [selectedThreadId, () => activeEntity.value?.doctype, () => activeEntity.value?.name, () => activeEntity.value?.modified],
    () => {
      verbRequest += 1;
      activeVerbs.value = [];
    },
    { flush: "sync" },
  );

  const visibleProposals = computed<ProposalItem[]>(() =>
    proposals.value.filter(
      (p) => !p.email_account || !disabledAccountSet.value.has(p.email_account),
    ),
  );

  const pendingProposalCount = computed<number>(
    () => visibleProposals.value.filter((p) => p.status === "proposed").length,
  );

  const visibleTodos = computed<TodoItem[]>(() =>
    todos.value.filter(
      (t) => !t.email_account || !disabledAccountSet.value.has(t.email_account),
    ),
  );

  const visibleThreadIds = computed(() => new Set(visibleConversations.value.map((row) => row.thread_id)));
  const workbenchThreadIds = computed(() => {
    if (activeFolder.value === "proposals") return new Set(visibleProposals.value.map((p) => p.thread_id));
    if (activeFolder.value === "todos") return new Set(visibleTodos.value.map((t) => t.thread_id));
    return null;
  });

  watch(visibleThreadIds, (visible) => {
    if (!selectedThreadIds.value.length) return;
    selectedThreadIds.value = selectedThreadIds.value.filter((id) => visible.has(id));
    if (!selectedThreadIds.value.length || !selectionAnchorThreadId.value || !visible.has(selectionAnchorThreadId.value)) {
      selectionAnchorThreadId.value = selectedThreadIds.value[0] ?? null;
    }
  });

  function closeReader(): void {
    modalReaderOpen.value = false;
    mobileReaderOpen.value = false;
    mobileContextOpen.value = false;
  }

  watch(
    [activeFolder, selectedAccount, activeSplit, searchQuery, () => settings.value.customSplits, workbenchThreadIds],
    () => {
      const targets = workbenchThreadIds.value ?? visibleThreadIds.value;
      if (selectedThreadId.value && !targets.has(selectedThreadId.value)) {
        selectedThreadId.value = null;
        closeReader();
      }
    },
  );

  const openTodoCount = computed<number>(
    () => visibleTodos.value.filter((t) => t.status === "Open").length,
  );

  const totalInboxUnread = computed<number>(
    () =>
      conversations.value.filter(
        (c) =>
          c.folder_state === "inbox" &&
          !c.seen &&
          !disabledAccountSet.value.has(c.email_account),
      ).length,
  );

  async function hydrateFromCache(): Promise<void> {
    if (!currentUser.value || currentUser.value === "Guest") return;
    // Desktop/mobile use profile-scoped SQLite exclusively to avoid dual-cache writes and cross-server collisions.
    if (platform.offlineStore) return;
    const keys = cacheKeysForUser(currentUser.value);
    try {
      const cachedRows = await idbGet<ConversationRow[]>(keys.conversations);
      if (Array.isArray(cachedRows) && cachedRows.length > 0 && conversations.value.length === 0) {
        conversations.value = cachedRows;
      }
      const cachedDetails = await idbGet<Record<string, ConversationDetail>>(keys.details);
      if (cachedDetails && typeof cachedDetails === "object") {
        detailCache.value = { ...cachedDetails, ...detailCache.value };
      }
    } catch {
      // IndexedDB unavailable in restricted environments; continue with network data.
    }
  }

  async function persistCache(): Promise<void> {
    if (!currentUser.value || currentUser.value === "Guest") return;
    if (platform.offlineStore) {
      if (serverUrl.value) {
        void platform.offlineStore.saveSnapshot(serverUrl.value, currentUser.value, {
          boot: lastBootForSnapshot
            ? (clonePlain(lastBootForSnapshot) as unknown as Record<string, unknown>)
            : null,
          accounts: clonePlain(savedAccounts.value),
          // Rows past the window were read from SQLite; writing them back only costs IPC.
          conversations: clonePlain(conversations.value.slice(0, SQLITE_SNAPSHOT_ROWS)),
          proposals: clonePlain(proposals.value),
          todos: clonePlain(todos.value),
          imap_configs: clonePlain(imapSyncConfigs.value) as unknown as Record<string, unknown>,
          latest_seq: latestSeq.value,
        });
      }
      return;
    }
    const keys = cacheKeysForUser(currentUser.value);
    try {
      const plainRows = clonePlain(conversations.value.slice(0, 200));
      await idbSet(keys.conversations, plainRows);
      const trimmed: Record<string, ConversationDetail> = {};
      const detailKeys = Object.keys(detailCache.value).slice(-25);
      for (const k of detailKeys) {
        const entry = detailCache.value[k];
        if (entry) trimmed[k] = clonePlain(entry);
      }
      await idbSet(keys.details, trimmed);
    } catch {
      // Best-effort cache write.
    }
  }

  function publishList(request: number, page: { conversations: ConversationRow[]; latest_seq: number } | OfflineSnapshotData, older?: readonly ConversationRow[]): boolean {
    // Realtime can advance the cursor during a fetch. Two overlapping responses can
    // also share a cursor, so keep the newer request once its rows have arrived.
    if (page.latest_seq < latestSeq.value || request < publishedList) return false;
    publishedList = request;
    const rows = page.conversations as ConversationRow[];
    conversations.value = older
      ? upsertConversations([], [...rows, ...older])
      : platform.offlineStore ? upsertConversations(conversations.value, rows) : rows;
    latestSeq.value = page.latest_seq;
    return true;
  }

  async function bootstrap({ selectFirst = true } = {}): Promise<void> {
    const current = mailboxGuard();
    const request = ++listRequest;
    const revision = accountRevision;
    const imapAtStart = imapRevision;
    bootstrapRequest = request;
    loading.value = true;
    try {
      await hydrateFromCache();
      if (!current()) return;
      const [acctList, convRes, propList, todoList, imapConfigs] = await Promise.all([
        callMailApi<EmailAccountSummary[]>("list_accounts", {}, "GET"),
        callMailApi<{ conversations: ConversationRow[]; total: number; latest_seq: number }>(
          "list_conversations",
          { folder: "all", limit: 200 },
          "GET",
        ),
        callMailApi<ProposalItem[]>("list_proposals", { status: "proposed" }, "GET"),
        callMailApi<TodoItem[]>("list_todos", { scope: "team", include_closed: true }, "GET"),
        callMailApi<Record<string, ImapSyncConfig>>("list_imap_sync_configs", {}, "GET").catch(() => null),
      ]);
      if (!current() || !publishList(request, convRes)) return;
      isOffline.value = false;
      if (revision === accountRevision) accounts.value = acctList;
      if (imapConfigs && imapAtStart === imapRevision) imapSyncConfigs.value = imapConfigs;
      publishProposals(request, propList);
      publishTodos(request, todoList);
      dropRevokedAccounts();

      if (selectedAccount.value && disabledAccountSet.value.has(selectedAccount.value)) {
        selectedAccount.value = null;
      }
      const selectedRow = conversations.value.find((c) => c.thread_id === selectedThreadId.value);
      if (selectedRow && disabledAccountSet.value.has(selectedRow.email_account)) {
        selectedThreadId.value = null;
        modalReaderOpen.value = false;
        mobileReaderOpen.value = false;
        mobileContextOpen.value = false;
      }
      if (selectFirst && !selectedThreadId.value && visibleConversations.value.length > 0) {
        const first = visibleConversations.value[0];
        if (first) {
          await selectThread(first.thread_id);
        }
      }
      if (current()) void persistCache();
    } catch (err) {
      if (!current() || request < publishedList) return;
      if (isDesktop.value && err instanceof MailApiError && err.code === "UNAUTHENTICATED") {
        handleSessionExpired();
        return;
      }
      if (isDesktop.value && isNetworkError(err)) {
        isOffline.value = true;
        if (conversations.value.length === 0) {
          showToast({ message: "Offline — server unreachable.", tone: "amber" });
        }
        return;
      }
      const msg = err instanceof MailApiError ? err.message : "Failed to load mailbox.";
      showToast({ message: msg, tone: "error" });
    } finally {
      if (bootstrapRequest === request) loading.value = false;
    }
  }

  function reconcileSelectionAfterAccountChange(): void {
    if (selectedAccount.value && disabledAccountSet.value.has(selectedAccount.value)) {
      selectedAccount.value = null;
    }
    const currentRow = conversations.value.find((c) => c.thread_id === selectedThreadId.value);
    const currentDetail = selectedThreadId.value ? detailCache.value[selectedThreadId.value] : null;
    const activeAcct = currentRow?.email_account ?? currentDetail?.thread.email_account ?? null;
    if (!selectedThreadId.value || (activeAcct && disabledAccountSet.value.has(activeAcct))) {
      const next = visibleConversations.value[0];
      if (next) {
        void selectThread(next.thread_id, undefined, false);
      } else {
        selectedThreadId.value = null;
        activeVerbs.value = [];
        modalReaderOpen.value = false;
        mobileReaderOpen.value = false;
        mobileContextOpen.value = false;
      }
    }
  }

  async function setAccountEnabled(accountName: string, enabled: boolean): Promise<void> {
    const changes = accountChanges.value;
    const user = currentUser.value;
    const server = serverUrl.value;
    const current = () => changes === accountChanges.value && user === currentUser.value && server === serverUrl.value;
    changes.push({ name: accountName, enabled });
    reconcileSelectionAfterAccountChange();

    // The server rewrites one disabled-account list per user. Keep clicks visible
    // immediately, but submit the writes in order and cache only confirmed settings.
    async function save(): Promise<boolean> {
      try {
        if (!current()) return false;
        const updated = await callMailApi<EmailAccountSummary[]>(
          "set_account_enabled",
          { email_account: accountName, enabled },
          "POST",
          "human_ui",
        );
        if (!current()) return false;
        accountRevision++;
        accounts.value = updated;
        void persistCache();
        return true;
      } catch (err) {
        if (current()) {
          const message = err instanceof MailApiError ? err.message : "Failed to update account setting.";
          showToast({ message, tone: "error" });
        }
        return false;
      } finally {
        changes.shift();
        if (current()) reconcileSelectionAfterAccountChange();
      }
    }

    accountWrite = accountWrite ? accountWrite.then(save) : save();
    if (!(await accountWrite) || !current()) return;
    try {
      const request = ++listRequest;
      const [convRes, propList, todoList] = await Promise.all([
        callMailApi<{ conversations: ConversationRow[]; total: number; latest_seq: number }>(
          "list_conversations",
          { folder: "all", limit: 200 },
          "GET",
        ),
        callMailApi<ProposalItem[]>("list_proposals", { status: "proposed" }, "GET"),
        callMailApi<TodoItem[]>("list_todos", { scope: "team", include_closed: true }, "GET"),
      ]);
      if (!current() || !publishList(request, convRes)) return;
      publishProposals(request, propList);
      publishTodos(request, todoList);
      reconcileSelectionAfterAccountChange();
      void persistCache();
    } catch {
      if (current()) showToast({ message: "Account setting saved. Could not refresh the mailbox.", tone: "amber" });
    }
  }

  async function toggleAccountEnabled(accountName: string): Promise<void> {
    await setAccountEnabled(accountName, !isAccountEnabled(accountName));
  }

  async function saveImapSyncConfig(
    emailAccount: string,
    config: ImapSyncConfig,
  ): Promise<ImapSyncConfig | null> {
    try {
      const saved = await postSetting<ImapSyncConfig>("save_imap_sync_config", { email_account: emailAccount, config });
      if (!saved) return null;
      imapRevision++;
      imapSyncConfigs.value = { ...imapSyncConfigs.value, [emailAccount]: saved };
      void persistCache();
      showToast({ message: `Saved IMAP sync settings for ${emailAccount}.`, tone: "success" });
      return saved;
    } catch (err) {
      const msg = err instanceof MailApiError ? err.message : "Failed to save IMAP sync config.";
      showToast({ message: msg, tone: "error" });
      return null;
    }
  }

  async function discoverImapFolders(emailAccount: string): Promise<{
    folders: string[];
    delimiter: string;
    supports_move: boolean;
    supports_special_use: boolean;
    suggested: {
      inbox_folder: string;
      archive_folder: string;
      trash_folder: string;
      snoozed_folder: string;
    };
  } | null> {
    try {
      const res = await postSetting<{
        folders: string[];
        delimiter: string;
        supports_move: boolean;
        supports_special_use: boolean;
        suggested: {
          inbox_folder: string;
          archive_folder: string;
          trash_folder: string;
          snoozed_folder: string;
        };
      }>("discover_imap_folders", { email_account: emailAccount });
      if (!res) return null;
      imapRevision++;
      const existing = imapSyncConfigs.value[emailAccount];
      imapSyncConfigs.value = {
        ...imapSyncConfigs.value,
        [emailAccount]: {
          mode: existing?.mode ?? "flags_and_triage",
          inbox_folder: res.suggested.inbox_folder,
          archive_folder: res.suggested.archive_folder,
          trash_folder: res.suggested.trash_folder,
          snoozed_folder: res.suggested.snoozed_folder,
          split_folders: existing?.split_folders ?? { updates: "", forums: "", promotions: "" },
          delimiter: res.delimiter,
          last_synced_folders: res.folders,
        },
      };
      void persistCache();
      showToast({
        message: `Detected ${res.folders.length} IMAP folders on ${emailAccount}${res.supports_move ? " (RFC 6851 MOVE)" : ""}.`,
        tone: "success",
      });
      return res;
    } catch (err) {
      const msg = err instanceof MailApiError ? err.message : "IMAP folder discovery failed.";
      showToast({ message: msg, tone: "amber" });
      return null;
    }
  }

  async function enableAllAccounts(): Promise<void> {
    await Promise.all(disabledAccounts.value.map((acct) => setAccountEnabled(acct.name, true)));
  }

  // A response may only replace a thread's detail when no later-started load already did.
  function claimThreadWrite(threadId: string, seq: number): boolean {
    if ((appliedThreadLoad.get(threadId) ?? 0) > seq) return false;
    appliedThreadLoad.set(threadId, seq);
    return true;
  }

  function selectThread(
    threadId: string,
    startMs?: number,
    markRead = true,
    via: ActorVia = "human_ui",
  ): Promise<ThreadLoad> {
    selectedThreadId.value = threadId;
    return refreshThread(threadId, via, startMs, markRead);
  }

  function refreshThread(
    threadId: string,
    via: ActorVia,
    startMs?: number,
    markRead = false,
  ): Promise<ThreadLoad> {
    const load = loadThread(threadId, ++threadLoadSeq, startMs, markRead, via);
    pendingThreadLoad.set(threadId, load);
    const settle = (): void => {
      if (pendingThreadLoad.get(threadId) !== load) return;
      pendingThreadLoad.delete(threadId);
      // On a cold failure the list remains visible and needs its mobile navigation bar.
      if (selectedThreadId.value === threadId && !activeConversation.value) closeReader();
    };
    load.then(settle, settle);
    return load;
  }

  async function loadThread(
    threadId: string,
    seq: number,
    startMs: number | undefined,
    markRead: boolean,
    via: ActorVia,
  ): Promise<ThreadLoad> {
    const t0 = startMs ?? performance.now();
    const reqServer = serverUrl.value;
    const reqUser = currentUser.value;
    // A user can sign back in to the same server before an old reply load returns.
    const obsolete = () => seq <= lastResetLoadSeq || serverUrl.value !== reqServer || currentUser.value !== reqUser;
    let cached = detailCache.value[threadId];
    if (!cached && platform.offlineStore && reqServer && reqUser !== "Guest") {
      const current = sqliteDetailGuard(seq);
      const sqliteDetail = await platform.offlineStore.getDetail(reqServer, reqUser, threadId);
      if (obsolete()) return "failed";
      // SQLite is a fallback: never replace detail a newer load wrote or invalidated meanwhile.
      if (sqliteDetail && !detailCache.value[threadId] && current(threadId)) {
        detailCache.value = { ...detailCache.value, [threadId]: sqliteDetail as unknown as ConversationDetail };
      }
      cached = detailCache.value[threadId];
    }
    if (cached) {
      recordLocalLatency("select_cached_thread", t0);
    }

    const row = conversations.value.find((c) => c.thread_id === threadId);
    if (markRead && row && !row.seen) {
      void toggleFlag(threadId, "mark_read", via);
    }

    try {
      const detail = await callMailApi<ConversationDetail>(
        "get_conversation",
        { thread_id: threadId, include_linked_context: true },
        "GET",
      );
      if (obsolete()) return "failed";
      isOffline.value = false;
      if (!claimThreadWrite(threadId, seq)) return "fresh";
      detailCache.value = { ...detailCache.value, [threadId]: detail };
      if (platform.offlineStore && reqServer && reqUser !== "Guest") {
        void trackDetailWrite(
          threadId,
          platform.offlineStore.saveDetail(reqServer, reqUser, threadId, clonePlain(detail), extractPlainBodyText(detail)),
        );
      }
      if (!cached) {
        recordLocalLatency("select_cold_thread", t0);
      }
      if (selectedThreadId.value === threadId && activeEntity.value) {
        void loadVerbsForEntity(activeEntity.value);
      }
      void prefetchNeighbors(threadId);
      if (!platform.offlineStore) {
        void persistCache();
      }
      return "fresh";
    } catch (err) {
      if (obsolete()) return "failed";
      // A later load already replaced the detail, so this failure is stale.
      if ((appliedThreadLoad.get(threadId) ?? 0) > seq && detailCache.value[threadId]) return "fresh";
      if (isDesktop.value && isNetworkError(err)) {
        isOffline.value = true;
        if (cached) return "cached";
      }
      const msg = err instanceof MailApiError ? err.message : "Failed to load conversation.";
      showToast({ message: msg, tone: "error" });
      return "failed";
    }
  }

  async function prefetchNeighbors(currentId: string): Promise<void> {
    const list = visibleConversations.value;
    const idx = list.findIndex((c) => c.thread_id === currentId);
    if (idx < 0) return;
    const targets = list.slice(idx + 1, idx + 4);
    const current = mailboxGuard();
    const reqServer = serverUrl.value;
    const reqUser = currentUser.value;
    for (const row of targets) {
      if (detailCache.value[row.thread_id]) continue;
      if (!current()) break;
      const since = appliedThreadLoad.get(row.thread_id);
      try {
        const detail = await callMailApi<ConversationDetail>(
          "get_conversation",
          { thread_id: row.thread_id, include_linked_context: true },
          "GET",
        );
        if (!current()) break;
        // A prefetch never supersedes: an explicit load in flight or applied since owns the detail.
        if (pendingThreadLoad.has(row.thread_id) || appliedThreadLoad.get(row.thread_id) !== since) continue;
        claimThreadWrite(row.thread_id, ++threadLoadSeq);
        detailCache.value = { ...detailCache.value, [row.thread_id]: detail };
        if (platform.offlineStore && reqServer && reqUser !== "Guest") {
          void trackDetailWrite(
            row.thread_id,
            platform.offlineStore.saveDetail(reqServer, reqUser, row.thread_id, clonePlain(detail), extractPlainBodyText(detail)),
          );
        }
      } catch {
        // Prefetch failures are non-fatal.
      }
    }
  }

  function isThreadMultiSelected(threadId: string): boolean {
    return selectedThreadIds.value.includes(threadId);
  }

  function clearMultiSelection(): void {
    selectedThreadIds.value = [];
    selectionAnchorThreadId.value = null;
  }

  function toggleThreadMultiSelect(threadId: string): void {
    const exists = selectedThreadIds.value.includes(threadId);
    if (exists) {
      selectedThreadIds.value = selectedThreadIds.value.filter((id) => id !== threadId);
      if (selectedThreadIds.value.length === 0) {
        selectionAnchorThreadId.value = null;
      }
    } else {
      selectedThreadIds.value = [...selectedThreadIds.value, threadId];
      if (!selectionAnchorThreadId.value) {
        selectionAnchorThreadId.value = threadId;
      }
    }
    selectedThreadId.value = threadId;
  }

  function selectRangeTo(targetThreadId: string): void {
    const list = visibleConversations.value;
    if (list.length === 0) return;
    const targetIdx = list.findIndex((c) => c.thread_id === targetThreadId);
    if (targetIdx < 0) return;
    const anchorId = selectionAnchorThreadId.value ?? selectedThreadId.value ?? targetThreadId;
    const anchorIdx = list.findIndex((c) => c.thread_id === anchorId);
    const resolvedAnchorIdx = anchorIdx >= 0 ? anchorIdx : targetIdx;
    const anchorRow = list[resolvedAnchorIdx];
    if (anchorRow) {
      selectionAnchorThreadId.value = anchorRow.thread_id;
    }
    const start = Math.min(resolvedAnchorIdx, targetIdx);
    const end = Math.max(resolvedAnchorIdx, targetIdx);
    selectedThreadIds.value = list.slice(start, end + 1).map((c) => c.thread_id);
    void selectThread(targetThreadId, performance.now(), false);
  }

  function extendSelectionBy(delta: 1 | -1): void {
    const t0 = performance.now();
    const list = visibleConversations.value;
    if (list.length === 0) return;
    const currentIdx = list.findIndex((c) => c.thread_id === selectedThreadId.value);
    const baseIdx = currentIdx < 0 ? 0 : currentIdx;
    const baseRow = list[baseIdx];
    if (!baseRow) return;

    if (
      !selectionAnchorThreadId.value ||
      !list.some((c) => c.thread_id === selectionAnchorThreadId.value)
    ) {
      selectionAnchorThreadId.value = baseRow.thread_id;
    }
    const anchorIdx = list.findIndex((c) => c.thread_id === selectionAnchorThreadId.value);
    const resolvedAnchorIdx = anchorIdx >= 0 ? anchorIdx : baseIdx;

    const nextIdx =
      selectedThreadIds.value.length === 0 && currentIdx < 0
        ? 0
        : Math.min(list.length - 1, Math.max(0, baseIdx + delta));
    const nextRow = list[nextIdx];
    if (!nextRow) return;

    const start = Math.min(resolvedAnchorIdx, nextIdx);
    const end = Math.max(resolvedAnchorIdx, nextIdx);
    selectedThreadIds.value = list.slice(start, end + 1).map((c) => c.thread_id);
    void selectThread(nextRow.thread_id, t0, false);
  }

  function selectAllVisible(): void {
    const list = visibleConversations.value;
    if (list.length === 0) return;
    selectedThreadIds.value = list.map((c) => c.thread_id);
    selectionAnchorThreadId.value = list[0]?.thread_id ?? null;
  }

  function moveSelection(delta: number): void {
    const t0 = performance.now();
    clearMultiSelection();
    const list = visibleConversations.value;
    if (list.length === 0) return;
    const currentIdx = list.findIndex((c) => c.thread_id === selectedThreadId.value);
    const nextIdx =
      currentIdx < 0
        ? 0
        : Math.min(list.length - 1, Math.max(0, currentIdx + delta));
    const nextRow = list[nextIdx];
    if (nextRow) {
      void selectThread(nextRow.thread_id, t0);
    }
  }

  // Commands can run in the same tick as a filter change, before Vue reconciles selection.
  function bulkTargets(): string[] {
    const id = selectedThreadId.value;
    if (workbenchThreadIds.value) return id && workbenchThreadIds.value.has(id) ? [id] : [];
    const selection = selectedThreadIds.value.length ? selectedThreadIds.value : id ? [id] : [];
    return selection.filter((threadId) => visibleThreadIds.value.has(threadId));
  }

  async function runBulkTriage(
    action: TriageActionKind,
    options: TriageOptions = {},
  ): Promise<void> {
    const targets = bulkTargets();
    if (targets.length === 0) return;
    clearMultiSelection();
    if (targets.length === 1 && targets[0]) {
      await runTriage(targets[0], action, options);
      return;
    }
    const command = ++triageCommand;
    const current = mailboxGuard();
    const batch = targets.map((id) => startTriage(id, action, options, true)).filter((item) => item !== null);
    if (!batch.length) return;
    // Keyboard Undo can arrive before any write completes. Each inverse already waits for its own target.
    if (toast.value?.undoable) dismissToast();
    lastUndoable.value = batch.map(({ item }) => item);
    const outcomes = await Promise.all(batch.map(({ accepted }) => accepted));
    const undoItems = batch.filter((_, index) => outcomes[index]).map(({ item }) => item);
    if (!current() || command !== triageCommand || !undoItems.length) return;
    if (undoItems.length < targets.length) {
      showToast({
        message: `Updated ${undoItems.length} of ${targets.length} conversations.`,
        tone: "amber",
        undoable: undoItems,
      });
      return;
    }
    const label =
      action === "archive"
        ? `Archived ${targets.length} conversations.`
        : action === "trash"
          ? `Moved ${targets.length} conversations to Trash.`
          : action === "snooze"
            ? `Snoozed ${targets.length} conversations.`
            : action === "set_reply_reminder"
              ? `Set reply reminders on ${targets.length} conversations.`
              : `Updated ${targets.length} conversations.`;
    showToast({
      message: label,
      tone: "neutral",
      undoable: undoItems,
    });
  }

  async function runBulkFlag(action: FlagActionKind, via: ActorVia = "human_ui"): Promise<void> {
    const targets = bulkTargets();
    if (targets.length === 0) return;
    const results = await Promise.all(targets.map((id) => toggleFlag(id, action, via)));
    if (targets.length < 2 || results.includes(undefined)) return;
    const updated = results.filter((result) => result !== "failed").length;
    if (!updated) return; // Keep the server error.
    const queued = results.filter((result) => result === "queued").length;
    const partial = updated < targets.length;
    const count = partial ? `${updated} of ${targets.length}` : String(updated);
    showToast({
      message: `Updated ${count} conversations.${queued ? ` ${queued} pending sync.` : ""}`,
      tone: partial ? "amber" : "neutral",
    });
  }

  // Pending writes form a chain through last_triage_op_id. When a predecessor fails,
  // skip it in the next rollback so two refusals cannot resurrect the first action.
  function settleTriage(opId: string, accepted: boolean): boolean {
    const pending = pendingTriage.get(opId);
    if (!pending) return false;
    pendingTriage.delete(opId);
    if (accepted) return true;
    const { before } = pending;
    if (lastUndoable.value) {
      lastUndoable.value = lastUndoable.value.filter((item) => item.token.op_id !== opId);
    }
    for (const later of pendingTriage.values()) {
      if (later.before.last_triage_op_id === opId) later.before = before;
    }
    const idx = conversations.value.findIndex((c) => c.thread_id === before.thread_id);
    const row = conversations.value[idx];
    if (row?.last_triage_op_id === opId && row.inbound_rev === before.inbound_rev) {
      conversations.value.splice(idx, 1, withTriage(row, before));
      void persistCache();
    }
    return false;
  }

  function persistTriage(
    before: ConversationRow,
    params: { op_id: string; thread_id: string; target_op_id?: string; [key: string]: unknown },
    via: ActorVia,
    suppressToast = false,
  ): Promise<boolean> {
    const op = params.target_op_id ? "undo_triage" : "triage";
    const original = params.target_op_id ? pendingTriage.get(params.target_op_id) : undefined;
    const reqServer = serverUrl.value;
    const reqUser = currentUser.value;
    const current = () => pendingTriage.has(params.op_id) && reqServer === serverUrl.value && reqUser === currentUser.value;
    // Older writes must still settle, but their feedback cannot replace a newer Undo button.
    const command = triageCommand;
    function notify(message: string, tone: ToastNotice["tone"]): void {
      if (current() && command === triageCommand) showToast({ message, tone });
    }

    async function send(): Promise<boolean> {
      // Undo is visible immediately but can only reach the server after its target succeeded.
      if (original && (!(await original.result) || !current())) return false;
      let response;
      try {
        response = await callMailApi<{ status: string }>(op, params, "POST", via);
      } catch (err) {
        if (!current()) return false;
        const queued = isDesktop.value && isNetworkError(err) && await enqueueOfflineMutation(op, params, via, params.op_id);
        if (!current()) return false;
        if (queued) {
          if (!suppressToast) notify("Saved offline — will sync when connected.", "neutral");
          return true;
        }
        const msg = err instanceof MailApiError ? err.message : op === "triage" ? "Triage failed." : "Cannot undo.";
        notify(msg, op === "triage" ? "error" : "amber");
        return false;
      }
      if (!current()) return false;
      if (response.status === "proposed") {
        await refreshProposals(current);
        notify("Added to Agent Proposal Lane for human review.", "amber");
        return false;
      }
      void persistCache();
      return true;
    }

    const result = send().catch((err: unknown) => {
      notify(err instanceof Error ? err.message : "Triage failed.", "error");
      return false;
    }).then((accepted) => {
      if (current()) return settleTriage(params.op_id, accepted);
      pendingTriage.delete(params.op_id);
      return false;
    });
    pendingTriage.set(params.op_id, { before, result });
    return result;
  }

  async function runTriage(
    threadId: string,
    action: TriageActionKind,
    options: TriageOptions & { suppressToast?: boolean } = {},
  ): Promise<UndoableItem | null> {
    const pending = startTriage(threadId, action, options, options.suppressToast);
    return pending && await pending.accepted ? pending.item : null;
  }

  function startTriage(
    threadId: string,
    action: TriageActionKind,
    options: TriageOptions,
    suppressToast = false,
  ): { item: UndoableItem; accepted: Promise<boolean> } | null {
    const t0 = performance.now();
    const visibleIdxBefore = visibleConversations.value.findIndex((c) => c.thread_id === threadId);
    const idx = conversations.value.findIndex((c) => c.thread_id === threadId);
    const current = conversations.value[idx];
    if (!current) return null;

    const opId = makeOpId();
    const localResult = applyTriageOp(toStateModel(current), {
      op_id: opId,
      action,
      snooze_until: options.snooze_until ?? null,
      reply_reminder_at: options.reply_reminder_at ?? null,
      split_category: options.split_category ?? null,
      expected_thread_rev: current.thread_rev,
    });

    if (!localResult.ok) {
      showToast({ message: localResult.message, tone: "amber" });
      return null;
    }

    conversations.value.splice(idx, 1, withTriage(current, localResult.state));
    recordLocalLatency(`triage:${action}`, t0);

    const undoItem: UndoableItem = { threadId, token: localResult.undo };
    if (!suppressToast) {
      triageCommand++;
      showToast({
        message:
          action === "archive"
            ? "Archived conversation."
            : action === "snooze"
              ? "Snoozed conversation."
              : action === "trash"
                ? "Moved to Trash."
                : `Updated (${action}).`,
        tone: "neutral",
        undoable: [undoItem],
      });
    }

    if (selectedThreadId.value === threadId) {
      if (
        isMobileViewport.value &&
        (action === "archive" || action === "trash" || action === "snooze")
      ) {
        mobileReaderOpen.value = false;
        mobileContextOpen.value = false;
      }
      const remaining = visibleConversations.value;
      const nextIdx =
        visibleIdxBefore >= 0 ? Math.min(visibleIdxBefore, remaining.length - 1) : 0;
      const nextVisible = remaining[nextIdx];
      if (nextVisible && nextVisible.thread_id !== threadId) {
        void selectThread(nextVisible.thread_id, undefined, false, options.via ?? "human_ui");
      }
    }

    const accepted = persistTriage(current, {
      thread_id: threadId,
      action,
      op_id: opId,
      snooze_until: options.snooze_until,
      reply_reminder_at: options.reply_reminder_at,
      split_category: options.split_category,
      expected_thread_rev: current.thread_rev,
    }, options.via ?? "human_ui", suppressToast);
    return { item: undoItem, accepted };
  }

  async function undoSingleItem(item: UndoableItem, via: ActorVia): Promise<boolean> {
    const { threadId, token } = item;
    const t0 = performance.now();
    const idx = conversations.value.findIndex((c) => c.thread_id === threadId);
    const row = conversations.value[idx];
    if (!row) return false;

    const undoOpId = makeOpId();
    const localUndo = applyRevisionAwareUndo(toStateModel(row), token, undoOpId);
    if (!localUndo.ok) {
      showToast({ message: localUndo.message, tone: "amber" });
      return false;
    }

    conversations.value.splice(idx, 1, withTriage(row, localUndo.state));
    recordLocalLatency("undo_triage", t0);
    return persistTriage(row, { thread_id: threadId, target_op_id: token.op_id, op_id: undoOpId }, via);
  }

  async function undoLastTriage(via: ActorVia = "human_ui"): Promise<void> {
    const undoItems = lastUndoable.value;
    if (!undoItems || undoItems.length === 0) return;
    const command = ++triageCommand;
    const current = mailboxGuard();
    const selected = selectedThreadId.value;
    const items = [...undoItems];
    lastUndoable.value = null;
    if (toast.value?.undoable) dismissToast();
    const outcomes = await Promise.all(items.map((item) => undoSingleItem(item, via)));
    if (!current() || command !== triageCommand) return;
    const succeeded = outcomes.filter(Boolean).length;
    if (succeeded > 0) {
      const partial = succeeded < items.length;
      showToast({
        message: partial
          ? `Undid triage on ${succeeded} of ${items.length} conversations.`
          : succeeded === 1
            ? "Undid last triage action."
            : `Undid triage on ${succeeded} conversations.`,
        tone: partial ? "amber" : "success",
      });
      const first = items.find((item, index) => outcomes[index] && visibleThreadIds.value.has(item.threadId));
      if (first && selectedThreadId.value === selected) {
        void selectThread(first.threadId, undefined, false, via);
      }
    }
  }

  async function toggleFlag(
    threadId: string,
    action: FlagActionKind,
    via: ActorVia = "human_ui",
  ): Promise<"applied" | "queued" | "failed" | undefined> {
    const t0 = performance.now();
    const idx = conversations.value.findIndex((c) => c.thread_id === threadId);
    const row = conversations.value[idx];
    if (!row) return;

    const field = action === "star" || action === "unstar" ? "starred"
      : action === "pin" || action === "unpin" ? "pinned" : "seen";
    const value = applyFlagOp(toStateModel(row), action)[field];
    const key = `${field}:${threadId}`;
    const writes = pendingFlags.get(key) ?? [];
    const write = { before: row[field] };
    writes.push(write);
    pendingFlags.set(key, writes);
    conversations.value.splice(idx, 1, { ...row, [field]: value });
    recordLocalLatency(`flag:${action}`, t0);

    const params = { thread_id: threadId, action };
    let queued = false;
    let failure: string | null = null;
    try {
      await callMailApi("toggle_flag", params, "POST", via);
    } catch (err) {
      if (pendingFlags.get(key) !== writes || !writes.includes(write)) return;
      queued = isDesktop.value && isNetworkError(err) && await enqueueOfflineMutation("toggle_flag", params, via);
      if (!queued) failure = err instanceof MailApiError ? err.message : "Failed to update flag.";
    }
    // A confirmed write supersedes earlier writes to this flag. A rejected one
    // passes its rollback value to the next pending write, if there is one.
    const index = writes.indexOf(write);
    if (pendingFlags.get(key) !== writes || index < 0) return;
    if (failure === null) writes.splice(0, index + 1);
    else writes.splice(index, 1);
    if (!writes.length) pendingFlags.delete(key);
    if (failure === null) return queued ? "queued" : "applied";
    showToast({ message: failure, tone: "error" });

    const later = writes[index];
    if (later) {
      later.before = write.before;
      return "failed";
    }
    const pos = conversations.value.findIndex((c) => c.thread_id === threadId);
    const current = conversations.value[pos];
    if (current?.[field] === value) {
      conversations.value.splice(pos, 1, { ...current, [field]: write.before });
    }
    return "failed";
  }

  function publishProposals(request: number, rows: ProposalItem[]): void {
    if (request < publishedProposals) return;
    publishedProposals = request;
    // Applied and rejected IDs are terminal. An older list may still contain
    // unrelated new proposals if the decision's own refresh failed.
    proposals.value = rows.filter((item) => !decidedProposals.has(item.name));
  }

  async function refreshProposals(current = mailboxGuard()): Promise<void> {
    const request = ++listRequest;
    const rows = await callMailApi<ProposalItem[]>("list_proposals", { status: "proposed" }, "GET");
    if (current()) publishProposals(request, rows);
  }

  // The write is already confirmed. A failed read must never queue the write again.
  async function finishThreadAction(
    current: () => boolean,
    threadId: string,
    via: ActorVia,
    result: unknown,
    messages: { applied: string; proposed: string },
  ): Promise<boolean> {
    if (!current()) return false;
    const proposed = isProposalOutcome(result);
    const refreshed = proposed
      ? await refreshProposals(current).then(() => true, () => false)
      : await refreshThread(threadId, via).then((load) => load === "fresh", () => false);
    if (!current()) return false;
    const message = proposed ? messages.proposed : messages.applied;
    showToast({
      message: refreshed ? message : `${message} Could not refresh the mailbox.`,
      tone: proposed || !refreshed ? "amber" : "success",
    });
    return true;
  }

  async function decideProposal(
    proposalId: string,
    decision: "accept" | "reject",
    note = "",
  ): Promise<void> {
    const t0 = performance.now();
    const current = mailboxGuard();
    try {
      const { proposal } = await callMailApi<{ proposal: ProposalItem }>(
        "decide_proposal", { proposal_id: proposalId, decision, note }, "POST",
      );
      if (!current()) return;
      recordLocalLatency(`proposal:${decision}`, t0);
      decidedProposals.add(proposalId);
      proposals.value = proposals.value.filter((item) => item.name !== proposalId);
      await bootstrap({ selectFirst: false });
      if (!current()) return;
      const load = await refreshThread(proposal.thread_id, "human_ui").catch(() => "failed");
      if (!current()) return;
      const message = decision === "accept" ? "Proposal applied." : "Proposal rejected.";
      showToast({
        message: load === "fresh" ? message : `${message} Could not refresh the conversation.`,
        tone: load !== "fresh" ? "amber" : decision === "accept" ? "success" : "neutral",
      });
    } catch (err) {
      if (!current()) return;
      const msg = err instanceof MailApiError ? err.message : "Proposal action failed.";
      showToast({ message: msg, tone: "amber" });
    }
  }

  async function linkDocType(
    threadId: string,
    linkDoctype: string,
    linkName: string,
    via: ActorVia = "human_ui",
  ): Promise<void> {
    const current = mailboxGuard();
    const params = { thread_id: threadId, link_doctype: linkDoctype, link_name: linkName };
    let result: unknown;
    try {
      result = await callMailApi("link_doctype", params, "POST", via);
    } catch (err) {
      if (!current()) return;
      if (isDesktop.value && isNetworkError(err)) {
        const queued = await enqueueOfflineMutation("link_doctype", params, via);
        if (!current()) return;
        if (queued) {
          showToast({ message: "DocType link queued offline.", tone: "neutral" });
          return;
        }
      }
      const msg = err instanceof MailApiError ? err.message : "Failed to link DocType.";
      showToast({ message: msg, tone: "error" });
      return;
    }
    await finishThreadAction(current, threadId, via, result, {
      applied: `Linked ${linkDoctype} ${linkName} to Activity Log.`,
      proposed: "DocType link proposed for review.",
    });
  }

  async function loadVerbsForEntity(entity: ContextEntity): Promise<void> {
    const request = ++verbRequest;
    const verbs = await callMailApi<DocTypeVerb[]>(
      "list_doctype_verbs",
      { doctype: entity.doctype, docname: entity.name },
      "GET",
    ).catch(() => []);
    if (request === verbRequest) activeVerbs.value = verbs;
  }

  async function executeVerb(
    threadId: string,
    verb: DocTypeVerb,
    params: Record<string, unknown> = {},
    via: ActorVia = "human_ui",
  ): Promise<void> {
    const current = mailboxGuard();
    try {
      const result = await callMailApi<unknown>(
        "execute_doctype_verb",
        {
          thread_id: threadId,
          doctype: verb.doctype,
          docname: verb.docname,
          verb: verb.verb,
          expected_modified: verb.expected_modified,
          params,
        },
        "POST",
        via,
      );
      await finishThreadAction(current, threadId, via, result, {
        proposed: `Proposed action: ${verb.label}`,
        applied: `Executed: ${verb.label}`,
      });
    } catch (err) {
      if (!current()) return;
      const msg = err instanceof MailApiError ? err.message : "DocType action failed.";
      showToast({ message: msg, tone: "error" });
    }
  }

  function publishTodos(request: number, rows: TodoItem[]): void {
    if (request < publishedTodos) return;
    publishedTodos = request;
    todos.value = rows;
  }

  type TodoResult = { thread_id: string } | { status: "proposed" };

  // A failed refresh must never enqueue the already accepted write again.
  async function refreshAfterTodo(
    result: TodoResult,
    via: ActorVia,
    current: () => boolean,
    confirmation: string,
  ): Promise<void> {
    if (!current()) return;
    const request = ++listRequest;
    const proposed = isProposalOutcome(result);
    try {
      if (proposed) {
        await refreshProposals(current);
        if (current()) showToast({ message: "ToDo proposed for human approval.", tone: "amber" });
        return;
      }
      const rows = await callMailApi<TodoItem[]>("list_todos", { scope: "team", include_closed: true }, "GET");
      if (!current()) return;
      publishTodos(request, rows);
      const load = await refreshThread(result.thread_id, via);
      if (!current() || request < publishedTodos) return;
      if (load === "fresh") showToast({ message: confirmation, tone: "success" });
      else showToast({ message: confirmation + " Could not refresh the conversation.", tone: "amber" });
    } catch {
      if (!current() || request < publishedTodos) return;
      const message = proposed ? "ToDo proposed. Could not refresh proposals." : confirmation + " Could not refresh ToDos.";
      showToast({ message, tone: "amber" });
    }
  }

  async function createTodo(
    payload: {
      thread_id: string;
      allocated_to: string;
      description: string;
      priority: "High" | "Medium" | "Low";
      due_date?: string;
    },
    via: ActorVia = "human_ui",
  ): Promise<void> {
    const current = mailboxGuard();
    let result: TodoResult;
    try {
      result = await callMailApi<TodoResult>("create_todo", payload, "POST", via);
    } catch (err) {
      if (!current()) return;
      if (isDesktop.value && isNetworkError(err)) {
        const opId = makeOpId();
        const queued = await enqueueOfflineMutation("create_todo", payload, via, opId);
        if (!current()) return;
        if (queued) {
          const pendingTodo: TodoItem = {
            name: `pending:${opId}`,
            status: "Open",
            priority: payload.priority,
            allocated_to: payload.allocated_to,
            assigned_by: currentUser.value,
            description: `${payload.description} (pending sync)`,
            date: payload.due_date ?? null,
            thread_id: payload.thread_id,
            handoff_status: "pending_sync",
            lease_generation: 0,
            lease_holder: null,
          };
          publishTodos(++listRequest, [pendingTodo, ...todos.value]);
          const existingDetail = detailCache.value[payload.thread_id];
          if (existingDetail) {
            detailCache.value = {
              ...detailCache.value,
              [payload.thread_id]: {
                ...existingDetail,
                todos: [pendingTodo, ...existingDetail.todos],
              },
            };
          }
          showToast({ message: "ToDo queued offline — will sync when connected.", tone: "neutral" });
          return;
        }
      }
      const msg = err instanceof MailApiError ? err.message : "Failed to assign ToDo.";
      showToast({ message: msg, tone: "error" });
      return;
    }
    await refreshAfterTodo(result, via, current, `Assigned ToDo to ${payload.allocated_to}.`);
  }

  async function updateTodoStatus(
    todoName: string,
    status: "Open" | "Closed" | "Cancelled",
    via: ActorVia = "human_ui",
  ): Promise<void> {
    const current = mailboxGuard();
    let result: TodoResult;
    try {
      result = await callMailApi<TodoResult>("update_todo", { todo_name: todoName, status }, "POST", via);
    } catch (err) {
      if (!current()) return;
      if (isDesktop.value && isNetworkError(err)) {
        const queued = await enqueueOfflineMutation(
          "update_todo",
          { todo_name: todoName, status },
          via,
        );
        if (!current()) return;
        if (queued) {
          showToast({ message: "ToDo update queued offline.", tone: "neutral" });
          return;
        }
      }
      const msg = err instanceof MailApiError ? err.message : "Failed to update ToDo.";
      showToast({ message: msg, tone: "error" });
      return;
    }
    await refreshAfterTodo(result, via, current, `ToDo marked ${status}.`);
  }

  async function addComment(
    threadId: string,
    content: string,
    mentions: readonly string[] = [],
    via: ActorVia = "human_ui",
  ): Promise<boolean> {
    const current = mailboxGuard();
    const params = { thread_id: threadId, content, ...(mentions.length > 0 ? { mentions: [...mentions] } : {}) };
    let result: unknown;
    try {
      result = await callMailApi("add_comment", params, "POST", via);
    } catch (err) {
      if (!current()) return false;
      if (isDesktop.value && isNetworkError(err)) {
        const opId = makeOpId();
        const queued = await enqueueOfflineMutation("add_comment", params, via, opId);
        if (!current()) return false;
        if (queued) {
          const existingDetail = detailCache.value[threadId];
          if (existingDetail) {
            detailCache.value = {
              ...detailCache.value,
              [threadId]: {
                ...existingDetail,
                comments: [
                  ...existingDetail.comments,
                  {
                    name: `pending:${opId}`,
                    author: currentUser.value,
                    author_name: `${currentUserFullName.value} (pending sync)`,
                    content,
                    creation: new Date().toISOString(),
                  },
                ],
              },
            };
          }
          showToast({ message: "Internal note queued offline.", tone: "neutral" });
          return true;
        }
      }
      const msg = err instanceof MailApiError ? err.message : "Failed to post note.";
      showToast({ message: msg, tone: "error" });
      return false;
    }
    return finishThreadAction(current, threadId, via, result, {
      proposed: "Internal note proposed for review.",
      applied: "Posted internal team note.",
    });
  }

  function composerBusy(): boolean {
    if (!showComposer.value) return false;
    composerMinimized.value = false;
    showToast({ message: "Send or close the open message first.", tone: "neutral" });
    return true;
  }

  function startComposeSession(threadId: string | null, prefill: ComposePrefill | null, draft: DraftItem | null): void {
    activeDraft.value = draft;
    composeSessionSeq += 1;
    composeSession.value = { threadId, prefill, clientDraftId: crypto.randomUUID(), clientDraftRevision: 0 };
    const send = initialComposerSend(draft, threadId, currentUser.value);
    setComposerSend(send);
    composerMinimized.value = false;
    showComposer.value = true;
    if (send.phase === "checking") void verifySeal(send);
  }

  function openNewComposer(prefill: ComposePrefill | null = null): boolean {
    if (composerBusy()) return false;
    startComposeSession(null, prefill ?? { to: "", subject: "", body: "" }, null);
    return true;
  }

  // A sealed send must end in Send now or Undo send, so Close waits for that. Once the outcome is
  // refused, unknown or stale the user may close; the server still owns the draft and its deadline.
  const composerCanClose = computed(
    () => !composerSaving.value && ["editing", "failed", "unconfirmed", "checking", "stopped"].includes(composerSend.value.phase),
  );

  function closeComposer(): void {
    if (!composerCanClose.value) return;
    const threadId = composeSession.value?.threadId;
    if (threadId && composerSend.value.phase !== "editing") composeNeedsLiveLoad.add(threadId);
    setComposerSend(EDITING);
    showComposer.value = false;
  }

  function openReplyComposer(threadId?: string, via: ActorVia = "human_ui"): Promise<boolean> {
    return openThreadComposer("reply", threadId, via);
  }

  async function openForwardComposer(threadId?: string): Promise<void> {
    await openThreadComposer("forward", threadId, "human_ui");
  }

  async function openThreadComposer(mode: "reply" | "forward", threadId: string | undefined, via: ActorVia): Promise<boolean> {
    if (composerBusy()) return false;
    const targetId = threadId ?? selectedThreadId.value;
    if (!targetId && mode === "forward") return false;
    const requestSeq = ++composeSessionSeq;
    // Agents need a fresh draft. A human can use a cached one, including offline.
    if (targetId) {
      const current = mailboxGuard();
      const liveOnly = mode === "reply" && (via !== "human_ui" || composeNeedsLiveLoad.has(targetId));
      const mustLoad = liveOnly || (mode === "reply" && selectedThreadId.value !== targetId);
      let pending = pendingThreadLoad.get(targetId);
      if (mustLoad || (!pending && !detailCache.value[targetId])) {
        pending = selectThread(targetId, undefined, false, via);
      }
      // A newer refresh can change the draft or the attachments to forward.
      // Wait for the last load before copying any content into the editor.
      let load: ThreadLoad = "fresh";
      while (pending) {
        load = await pending;
        if (requestSeq !== composeSessionSeq || !current() || selectedThreadId.value !== targetId) return false;
        pending = pendingThreadLoad.get(targetId);
      }
      if (load === "failed" || !detailCache.value[targetId]) return false;
      if (load === "cached" && liveOnly) {
        if (via === "human_ui") showToast({ message: "Reconnect to open this message. Its saved copy may be out of date.", tone: "amber" });
        return false;
      }
      if (mustLoad) composeNeedsLiveLoad.delete(targetId);
    }
    if (requestSeq !== composeSessionSeq || showComposer.value) return false;
    const detail = targetId ? detailCache.value[targetId] : null;
    if (mode === "forward") {
      const source = detail?.messages.at(-1);
      if (!detail || !source) return false;
      startComposeSession(null, {
        to: "",
        subject: forwardSubject(source.subject || detail.thread.subject),
        body: buildForwardBody(source),
        account: detail.thread.email_account,
        attachments: source.attachments ?? [],
        forward: true,
      }, null);
      return true;
    }
    startComposeSession(targetId, null, detail?.drafts[0] ?? null);
    if (targetId && via === "human_ui") {
      try {
        await callMailApi("acquire_claim", { thread_id: targetId, kind: "drafting" }, "POST", "human_ui");
      } catch (err) {
        if (err instanceof MailApiError) {
          showToast({ message: err.message, tone: "amber" });
        }
      }
    }
    return true;
  }

  // A confirmed save goes into memory and SQLite so a later offline reopen edits this revision,
  // not an older cached one. A newer load wins, and so does a cached copy of the draft at the same or
  // a higher revision. A draft missing from a snapshot taken after its base_thread_rev stays removed.
  // SQLite's verdict (OfflineDb::merge_saved_draft) wins when it ran, including a seal or removal at the
  // saved revision; memory overrides it only with a strictly higher revision. Revisions cannot order two
  // states at the same revision, so there the cached snapshot wins over the save's echo.
  async function rememberSavedDraft(
    threadId: string,
    draft: DraftItem,
    reqServer: string,
    reqUser: string,
  ): Promise<void> {
    const seq = ++threadLoadSeq;
    claimThreadWrite(threadId, seq);
    const profileChanged = (): boolean => serverUrl.value !== reqServer || currentUser.value !== reqUser;
    const sqlite = reqServer && reqUser !== "Guest" ? platform.offlineStore : null;
    let stored: ConversationDetail | null = null;
    try {
      stored = (sqlite ? await trackDetailWrite(threadId, sqlite.mergeSavedDraft(reqServer, reqUser, threadId, draft)) : null) as ConversationDetail | null;
    } catch {
      if (!profileChanged()) {
        showToast({ message: "Draft saved, but the offline copy on this device is out of date.", tone: "amber" });
      }
    }
    if (profileChanged() || (appliedThreadLoad.get(threadId) ?? 0) > seq) return;
    const base = detailCache.value[threadId];
    const known = base?.drafts.find((d) => d.name === draft.name);
    const others = base?.drafts.filter((d) => d.name !== draft.name) ?? [];
    if (stored) {
      const kept = stored.drafts.find((d) => d.name === draft.name);
      const winner = kept && kept.draft_revision < draft.draft_revision ? draft : kept;
      if (known && known.draft_revision > (winner ?? draft).draft_revision) return;
      const active = activeDraft.value;
      if (winner && active?.name === winner.name && active.draft_revision <= winner.draft_revision) {
        activeDraft.value = winner;
      }
      detailCache.value = {
        ...detailCache.value,
        [threadId]: base ? { ...base, drafts: winner ? [winner, ...others] : others } : stored,
      };
      return;
    }
    if (!base) return;
    if (known ? known.draft_revision >= draft.draft_revision : base.thread.thread_rev > draft.base_thread_rev) return;
    detailCache.value = { ...detailCache.value, [threadId]: { ...base, drafts: [draft, ...others] } };
  }

  async function saveDraft(
    payload: {
      email_account: string;
      thread_id?: string | null;
      draft_id?: string | null;
      recipients: string[];
      subject: string;
      body_html: string;
      rationale?: string;
      attachment_files?: string[] | undefined;
    },
    via: ActorVia = "human_ui",
  ): Promise<DraftItem | null> {
    const session = via === "human_ui" ? composeSession.value : null;
    if (session) {
      // One save at a time per composer: a second save or a close before the first returns
      // would create a second draft, since neither knows the first one's draft_id yet.
      if (composerSaving.value) return null;
      composerSaving.value = true;
    }
    const reqServer = serverUrl.value;
    const reqUser = currentUser.value;
    const profileChanged = (): boolean => serverUrl.value !== reqServer || currentUser.value !== reqUser;
    // Captured now: a profile switch during the request resets the pending op, and a retry of the
    // same composer must reuse it so the original profile's queue keeps a single draft.
    const offlineOpId = session && pendingOfflineDraft?.session === session ? pendingOfflineDraft.opId : makeOpId();
    // The server may have committed a create whose response was lost. Keep its identity for
    // retries, and order edits so an older queued save cannot replace a newer online one.
    const params = session && !payload.draft_id
      ? { ...payload, client_draft_id: session.clientDraftId, client_draft_revision: ++session.clientDraftRevision }
      : payload;
    try {
      const result = await callMailApi<DraftItem | { status: "proposed" }>(
        "upsert_draft",
        params,
        "POST",
        via,
      );
      if (profileChanged()) return null;
      if (isProposalOutcome(result)) {
        await refreshProposals();
        showToast({ message: "Draft proposed for human review.", tone: "amber" });
        return null;
      }
      if (session && session === composeSession.value) {
        pendingOfflineDraft = null;
        activeDraft.value = result;
      }
      if (payload.thread_id) await rememberSavedDraft(payload.thread_id, result, reqServer, reqUser);
      if (payload.thread_id && payload.thread_id === selectedThreadId.value) {
        await selectThread(payload.thread_id, undefined, false);
      }
      return result;
    } catch (err) {
      if (profileChanged()) {
        if (isDesktop.value && isNetworkError(err)) {
          await enqueueOfflineMutation(
            "upsert_draft",
            params,
            via,
            offlineOpId,
            reqServer,
            reqUser,
          );
        }
        return null;
      }
      if (isDesktop.value && isNetworkError(err)) {
        if (session) pendingOfflineDraft = { session, opId: offlineOpId };
        const queued = await enqueueOfflineMutation(
          "upsert_draft",
          params,
          via,
          offlineOpId,
          reqServer,
          reqUser,
        );
        if (profileChanged()) return null;
        if (queued) {
          showToast({
            message: "Draft saved offline — connect to seal and send.",
            tone: "neutral",
          });
          return null;
        }
      }
      const msg = err instanceof MailApiError ? err.message : "Failed to save draft.";
      showToast({ message: msg, tone: "error" });
      return null;
    } finally {
      if (session && session === composeSession.value) composerSaving.value = false;
    }
  }

  function setComposerSend(next: ComposerSend): void {
    if (composerSendTimer !== null) clearTimeout(composerSendTimer);
    composerSendTimer = null;
    composerSend.value = next;
    if (next.phase === "queued") {
      composerSendTimer = setTimeout(
        () => void releaseComposerSend(next, { type: "due" }),
        Math.max(0, next.deadline - Date.now()),
      );
    }
  }

  function stepComposerSend(from: ComposerSend, event: ComposerSendEvent): ComposerSend | null {
    const next = composerSend.value === from ? nextComposerSend(from, event) : null;
    if (next) setComposerSend(next);
    return next;
  }

  // Only its sealer may act on a seal. Sync, so no timer or click lands between the switch and the stop.
  watch(
    currentUser,
    () => {
      if (composerSend.value.phase !== "editing" && composerSend.value.phase !== "stopped") {
        setComposerSend({ phase: "stopped", message: USER_CHANGED });
      }
    },
    { flush: "sync" },
  );

  async function sealAndSend(payload: Parameters<typeof saveDraft>[0]): Promise<void> {
    if (composerSaving.value) return;
    const sealing = stepComposerSend(composerSend.value, { type: "seal" });
    if (!sealing) return;
    const saved = await saveDraft(payload);
    if (!saved) {
      stepComposerSend(sealing, { type: "sealFailed" });
      return;
    }
    if (composerSend.value !== sealing) return;
    // Without the saved revision and hash no seal answer can be matched to this save, so none is asked for.
    if (!isDraftRevision(saved.draft_revision) || !saved.payload_sha256) {
      if (stepComposerSend(sealing, { type: "sealFailed" })) showToast({ message: UNSEALABLE_SAVE, tone: "error" });
      return;
    }
    // An older server ignores expected_draft_revision, so Undo send and Send now could act on a
    // later revision. Nothing is sealed there; the saved draft stays open for editing.
    if (saved.supports_send_revision !== true) {
      if (stepComposerSend(sealing, { type: "sealFailed" })) showToast({ message: UPDATE_SERVER_MESSAGE, tone: "error" });
      return;
    }
    const save: SealedSave = {
      draftId: saved.name,
      threadId: saved.thread_id ?? payload.thread_id ?? null,
      revision: saved.draft_revision + 1,
      savedRevision: saved.draft_revision,
      payloadSha256: saved.payload_sha256,
      sealedBy: currentUser.value,
    };
    let sealed: DraftItem;
    try {
      sealed = await callMailApi<DraftItem>(
        "seal_and_send",
        // The revision fence refuses a seal of any later save, even one with an identical payload.
        {
          draft_id: save.draftId,
          undo_window_seconds: UNDO_WINDOW_SECONDS,
          expected_payload_sha256: save.payloadSha256,
          expected_draft_revision: save.savedRevision,
        },
        "POST",
        "human_ui",
      );
    } catch (err) {
      if (!serverRefused(err)) {
        stepComposerSend(sealing, { type: "sealUnknown", save });
        return;
      }
      // Another save landed after this one, so the open composer no longer shows the stored draft.
      if (err.code === "STALE_REVISION") {
        stepComposerSend(sealing, { type: "stale", message: STALE_MESSAGE });
        return;
      }
      if (stepComposerSend(sealing, { type: "sealFailed" })) showToast({ message: err.message, tone: "error" });
      return;
    }
    // An answer without this seal's revision cannot back Undo or release, so it counts as lost.
    const revision = sealedRevision(sealed, save);
    if (revision === null) {
      stepComposerSend(sealing, { type: "sealUnknown", save });
      return;
    }
    // The local deadline starts after the response, so it never precedes the server's.
    const deadline = Date.now() + UNDO_WINDOW_SECONDS * 1000;
    if (!stepComposerSend(sealing, { type: "sealed", draftId: save.draftId, revision, deadline })) return;
    activeDraft.value = sealed;
    showToast({
      message: `Sealed (${sealed.sealed_sha256?.slice(0, 10) ?? ""}). Sending in ${UNDO_WINDOW_SECONDS}s.`,
      tone: "success",
    });
  }

  // Reads the thread to learn whether a seal whose answer was lost committed. It never seals.
  async function checkSeal(): Promise<void> {
    const from = composerSend.value;
    if (from.phase !== "unconfirmed" || !from.save.threadId) return;
    const checking = stepComposerSend(from, { type: "check" });
    if (checking?.phase === "checking") await verifySeal(checking);
  }

  // Always a live read: a cached thread cannot prove the seal still stands or the server's version.
  async function verifySeal(checking: Extract<ComposerSend, { readonly phase: "checking" }>): Promise<void> {
    const { save } = checking;
    let drafts: unknown = null;
    try {
      const detail = await callMailApi<Partial<ConversationDetail> | null>(
        "get_conversation",
        { thread_id: save.threadId },
        "GET",
      );
      drafts = detail?.drafts;
    } catch {
      // Handled below: no drafts list means the seal's state is unknown.
    }
    // A failed read or a reply without a drafts list says nothing about the seal, so the user may check again.
    if (!Array.isArray(drafts)) {
      stepComposerSend(checking, { type: "sealUnknown", save });
      return;
    }
    const draft = (drafts as readonly (DraftItem | null)[]).find((d) => d?.name === save.draftId) ?? undefined;
    const event = recheckedSeal(draft, save, Date.now());
    if (stepComposerSend(checking, event) && event.type === "sealed" && draft) activeDraft.value = draft;
  }

  // The timer releases unforced, so the server keeps its undo deadline; only Send now forces.
  async function releaseComposerSend(
    from: ComposerSend,
    event: { readonly type: "due" } | { readonly type: "sendNow" },
  ): Promise<void> {
    const releasing = stepComposerSend(from, event);
    if (releasing?.phase !== "releasing") return;
    let status: unknown;
    let draft: DraftItem | null | undefined;
    try {
      const outcome = await callMailApi<{ readonly status?: unknown; readonly draft?: DraftItem | null } | null>(
        "release_send",
        {
          draft_id: releasing.draftId,
          force_immediate: releasing.forced,
          expected_draft_revision: releasing.revision,
        },
        "POST",
        "human_ui",
      );
      status = outcome?.status;
      draft = outcome?.draft;
    } catch (err) {
      stepComposerSend(releasing, sendRefusal(err, "Not sent.", UNCONFIRMED_RELEASE));
      return;
    }
    if (status === "waiting_undo_window") {
      // Only this seal, still queued under this user, may wait; a forced release never should.
      const waiting = !releasing.forced && isWaitingSeal(draft, releasing.draftId, releasing.revision, currentUser.value);
      stepComposerSend(
        releasing,
        waiting
          ? { type: "waiting", deadline: Date.now() + RELEASE_RETRY_MS }
          : { type: "stale", message: UNREADABLE_MESSAGE },
      );
      return;
    }
    // "already_sent" also answers a release of some later seal, so only this seal's own send counts.
    const sent = status === "sent" || status === "already_sent";
    if (!sent || !isReleasedSeal(draft, releasing.draftId, releasing.revision)) {
      stepComposerSend(releasing, { type: "failed", message: UNCONFIRMED_RELEASE });
      return;
    }
    if (!stepComposerSend(releasing, { type: "sent" })) return;
    // The cached thread still lists this draft as unsent until the refresh below lands.
    const sentThreadId = composeSession.value?.threadId;
    if (sentThreadId) composeNeedsLiveLoad.add(sentThreadId);
    showComposer.value = false;
    activeDraft.value = null;
    // Completing a send in the background must not open or mark incoming mail as read.
    const current = mailboxGuard();
    await bootstrap({ selectFirst: false });
    if (!current() || authState.value === "login_required") return;
    if (sentThreadId && selectedThreadId.value === sentThreadId) {
      await refreshThread(sentThreadId, "human_ui");
      if (!current()) return;
    }
    showToast({ message: "Message sent and recorded in Frappe Communication.", tone: "success" });
  }

  function sendNow(): Promise<void> {
    return releaseComposerSend(composerSend.value, { type: "sendNow" });
  }

  async function undoSend(): Promise<void> {
    const canceling = stepComposerSend(composerSend.value, { type: "undo" });
    if (canceling?.phase !== "canceling") return;
    let restored: DraftItem | null;
    try {
      restored = await callMailApi<DraftItem | null>(
        "cancel_send",
        { draft_id: canceling.draftId, expected_draft_revision: canceling.revision },
        "POST",
        "human_ui",
      );
    } catch (err) {
      stepComposerSend(canceling, sendRefusal(err, "Undo failed.", UNCONFIRMED_UNDO));
      return;
    }
    if (!isCanceledSeal(restored, canceling.draftId, canceling.revision)) {
      stepComposerSend(canceling, { type: "failed", message: UNCONFIRMED_UNDO });
      return;
    }
    // Cached copies and loads still in flight hold the seal, so a Reply from them would reopen it.
    const threadId = composeSession.value?.threadId;
    if (threadId && composerSend.value === canceling) {
      await rememberSavedDraft(threadId, restored, serverUrl.value, currentUser.value);
    }
    if (!stepComposerSend(canceling, { type: "canceled" })) return;
    activeDraft.value = restored;
    showToast({ message: "Send canceled. Draft returned to editing.", tone: "neutral" });
  }

  return {
    isDesktop,
    isNativeMac,
    serverUrl,
    recentServerUrls,
    authState,
    isAuthenticated,
    isOffline,
    pendingSyncCount,
    conflictSyncCount,
    syncingOutbox,
    applySyncStatus,
    reloadFromSqlite,
    handleSessionExpired,
    flushOutbox,
    retrySyncConflicts,
    discardSyncConflicts,
    canLoadOlder,
    loadingOlder,
    olderLoadFailed,
    loadOlderConversations,
    retryOlderConversations,
    initializeDesktopSession,
    connectAndLogin,
    switchServer,
    currentUser,
    currentUserFullName,
    brandName,
    brandLogo,
    installedApps,
    teammates,
    logout,
    totalInboxUnread,
    accounts,
    imapSyncConfigs,
    saveImapSyncConfig,
    discoverImapFolders,
    enabledAccounts,
    disabledAccounts,
    isAccountEnabled,
    setAccountEnabled,
    toggleAccountEnabled,
    enableAllAccounts,
    selectedAccount,
    activeFolder,
    imapFolder,
    activeSplit,
    searchQuery,
    conversations,
    visibleConversations,
    selectedThreadId,
    selectedThreadIds,
    selectionAnchorThreadId,
    activeConversation,
    detailCache,
    proposals,
    visibleProposals,
    pendingProposalCount,
    todos,
    visibleTodos,
    openTodoCount,
    presenceByThread,
    typingByThread,
    commentDrafts,
    activeVerbs,
    latestSeq,
    loading,
    toast,
    perfSamples,
    showCommandPalette,
    showSettingsDialog,
    settingsTab,
    openSettings,
    showSnoozeDialog,
    snoozeMode,
    showLinkDialog,
    showTodoDialog,
    showComposer,
    activeDraft,
    composeSession,
    composerMinimized,
    composerSaving,
    composerSend,
    composerCanClose,
    closeComposer,
    openNewComposer,
    openForwardComposer,
    settings,
    modalReaderOpen,
    isMobileViewport,
    mobileNavOpen,
    mobileReaderOpen,
    mobileContextOpen,
    setMobileViewport,
    updateSettings,
    addCustomSplit,
    updateCustomSplit,
    deleteCustomSplit,
    countForCustomSplit,
    resetSettings,
    openThread,
    bootstrap,
    selectThread,
    isThreadMultiSelected,
    clearMultiSelection,
    toggleThreadMultiSelect,
    selectRangeTo,
    extendSelectionBy,
    selectAllVisible,
    moveSelection,
    runTriage,
    runBulkTriage,
    undoLastTriage,
    toggleFlag,
    runBulkFlag,
    refreshProposals,
    decideProposal,
    linkDocType,
    executeVerb,
    createTodo,
    updateTodoStatus,
    addComment,
    openReplyComposer,
    saveDraft,
    sealAndSend,
    sendNow,
    undoSend,
    checkSeal,
    showToast,
    dismissToast,
    pauseToastTimer,
    resumeToastTimer,
  };
});
