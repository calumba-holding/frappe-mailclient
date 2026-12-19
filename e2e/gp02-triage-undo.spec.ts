import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { BASE_URL, loginFrappe, openMailclient } from "./support";

test("GP-02: keyboard triage, natural-language snooze, undo, and <50ms warm latency budget", async ({
  browser,
}) => {
  const ctx = await browser.newContext();
  const page = await openMailclient(ctx, "alice@acme.example", "AlicePass123!");

  // Verify default Bottom reading pane geometry (reader pane strictly below conversation list)
  const listBox = await page.getByTestId("conversation-list").boundingBox();
  const readerBox = await page.getByTestId("bottom-reader-pane").boundingBox();
  expect(listBox).not.toBeNull();
  expect(readerBox).not.toBeNull();
  if (!listBox || !readerBox) {
    throw new Error("Expected conversation-list and bottom-reader-pane bounding boxes.");
  }
  expect(readerBox.y).toBeGreaterThanOrEqual(listBox.y + listBox.height - 2);
  fs.mkdirSync(path.resolve("proof/ui-audit"), { recursive: true });
  await page.screenshot({ path: "proof/ui-audit/07-bottom-layout.png" });

  // Open standard Frappe App Switcher dropdown + Apps flyout
  await page.getByTestId("app-switcher-trigger").click();
  await expect(page.getByTestId("app-switcher-menu")).toBeVisible();
  await page.getByTestId("app-switcher-apps-trigger").hover();
  await expect(page.getByTestId("app-switcher-apps-list")).toBeVisible();
  await expect(page.getByTestId("app-switch-mailclient")).toBeVisible();
  await expect(page.getByTestId("app-switch-frappe")).toHaveAttribute("href", "/app");
  await page.screenshot({ path: "proof/ui-audit/12-app-switcher-menu.png" });
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("app-switcher-menu")).toHaveCount(0);

  // Collapse and expand left sidebar
  await page.getByTestId("sidebar-collapse-toggle").click();
  const collapsedNav = await page.getByTestId("nav-rail").boundingBox();
  expect(collapsedNav?.width ?? 999).toBeLessThan(80);
  await page.screenshot({ path: "proof/ui-audit/13-sidebar-collapsed.png" });
  await page.getByTestId("sidebar-collapse-toggle").click();
  const expandedNav = await page.getByTestId("nav-rail").boundingBox();
  expect(expandedNav?.width ?? 0).toBeGreaterThan(180);

  // Open App Settings & Feature Flags -> verify spacious desktop width & switch reading pane to Modal mode
  await page.getByTestId("app-switcher-trigger").click();
  await page.getByTestId("app-switcher-settings").click();
  await expect(page.getByTestId("settings-dialog")).toBeVisible();
  const settingsCard = page.getByTestId("settings-dialog").locator("> div");
  const settingsBox = await settingsCard.boundingBox();
  expect(settingsBox?.width ?? 0).toBeGreaterThanOrEqual(760);
  await page.screenshot({ path: "proof/ui-audit/08-settings-feature-flags.png" });

  // Create a Custom Split Inbox in Settings -> Split Inboxes tab (with optional IMAP folder)
  await page.getByTestId("settings-tab-splits").click();
  await expect(page.getByTestId("settings-splits-section")).toBeVisible();
  await page.getByTestId("new-custom-split-button").click();
  await page.getByTestId("custom-split-name").fill("Nordwerk VIP");
  await page.getByTestId("custom-split-senders").fill("@nordwerk.example");
  await page.getByTestId("custom-split-imap-folder").fill("Nordwerk");
  await expect(page.getByTestId("custom-split-preview-count")).toContainText("Matches 1 in Inbox");
  const savedSplit = page.waitForResponse((response) =>
    response.url().endsWith(".save_user_settings") &&
    response.request().postDataJSON().settings.customSplits.some(
      (split: { imapFolder: string }) => split.imapFolder === "Nordwerk",
    ),
  );
  await page.getByTestId("custom-split-save").click();
  expect((await (await savedSplit).json()).message.ok).toBe(true);
  await page.screenshot({ path: "proof/ui-audit/14-settings-custom-splits.png" });

  // Configure IMAP writeback mode in Settings -> Email Accounts tab and verify persistence
  await page.getByTestId("settings-tab-accounts").click();
  await page.getByTestId("imap-mode-Support").selectOption("full_with_splits");
  await page.getByTestId("imap-save-Support").click();
  await expect(page.getByTestId("toast-notice")).toContainText("Saved IMAP sync settings for Support");
  const configs = await ctx.request.get(`${BASE_URL}/api/method/mailclient.mail.http.routes.list_imap_sync_configs`);
  expect((await configs.json()).message.data.Support).toMatchObject({
    mode: "full_with_splits",
    custom_split_rules: expect.arrayContaining([expect.objectContaining({ imap_folder: "Nordwerk" })]),
  });
  await page.screenshot({ path: "proof/ui-audit/15-settings-imap-sync.png" });
  await expect(page.getByTestId("imap-mode-Support").locator('option[value="off"]')).toHaveCount(0);
  await page.getByTestId("imap-mode-Support").selectOption("flags_and_triage");
  await page.getByTestId("imap-save-Support").click();

  await page.getByTestId("settings-tab-general").click();
  await page.getByTestId("setting-layout-modal").click();
  await page.getByTestId("settings-close").click();
  await expect(page.getByTestId("layout-modal")).toBeVisible();

  // Verify the newly created Custom Split Inbox tab filters Inbox threads
  const customSplitTab = page.locator('[data-testid^="split-custom-"]').first();
  await expect(customSplitTab).toContainText("Nordwerk VIP");
  await customSplitTab.click();
  await expect(page.getByTestId("thread-row-msg-so1042-root@nordwerk.example")).toBeVisible();
  await expect(page.getByTestId("thread-row-msg-updates-ci@noreply.github.example")).toHaveCount(0);
  await page.getByTestId("split-all").click();

  // Verify Split Inbox feature flag hides and restores the split bar
  await page.keyboard.press(",");
  await page.getByTestId("setting-flag-enableSplitInbox").click();
  await page.getByTestId("settings-close").click();
  await expect(page.getByTestId("split-inbox-bar")).toHaveCount(0);
  await page.keyboard.press(",");
  await page.getByTestId("setting-flag-enableSplitInbox").click();
  await page.getByTestId("settings-close").click();
  await expect(page.getByTestId("split-inbox-bar")).toBeVisible();

  // Clicking a conversation in Modal mode opens the centered reader modal; Esc closes it
  await page.getByTestId("thread-row-msg-so1042-root@nordwerk.example").click();
  await expect(page.getByTestId("reader-modal")).toBeVisible();
  await expect(page.getByTestId("reader-subject")).toContainText("SO-1042");
  await page.screenshot({ path: "proof/ui-audit/09-reader-modal.png" });
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("reader-modal")).toHaveCount(0);

  // Switch back to Bottom pane via App Settings
  await page.keyboard.press(",");
  await expect(page.getByTestId("settings-dialog")).toBeVisible();
  await page.getByTestId("setting-layout-bottom").click();
  await page.getByTestId("settings-close").click();
  await expect(page.getByTestId("bottom-reader-pane")).toBeVisible();

  // Multi-select with Shift+ArrowDown / Shift+ArrowUp from top row, then Superhuman bulk Archive (e) + bulk Undo (z)
  await page.getByTestId("thread-row-msg-exec-confidential@board.example").click();
  await page.keyboard.press("Shift+ArrowDown");
  await page.keyboard.press("Shift+ArrowDown");
  await expect(page.getByTestId("bulk-action-bar")).toBeVisible();
  await expect(page.getByTestId("bulk-selected-count")).toContainText("3 selected");
  await page.screenshot({ path: "proof/ui-audit/10-multiselect-shift-arrows.png" });

  await page.keyboard.press("Shift+ArrowUp");
  await expect(page.getByTestId("bulk-selected-count")).toContainText("2 selected");

  await page.keyboard.press("e");
  await expect(page.getByTestId("toast-notice")).toContainText("Archived 2 conversations");
  await expect(page.getByTestId("bulk-action-bar")).toHaveCount(0);

  await page.keyboard.press("z");
  await expect(page.getByTestId("toast-notice")).toContainText("Undid triage on 2 conversations");

  await page.getByTestId("split-updates").click();
  await expect(page.getByTestId("thread-row-msg-updates-ci@noreply.github.example")).toBeVisible();
  await page.getByTestId("split-all").click();

  // Warm cache by visiting rows once before resetting latency histogram
  await page.keyboard.press("j");
  await page.keyboard.press("j");
  await page.keyboard.press("k");
  await page.waitForTimeout(300);

  await page.evaluate(() => {
    const win = window as unknown as { mailclientPerf?: { reset: () => void } };
    win.mailclientPerf?.reset();
  });

  // Run 20 rapid warm keyboard interactions
  for (let i = 0; i < 6; i += 1) {
    await page.keyboard.press("j");
    await page.waitForTimeout(30);
    await page.keyboard.press("k");
    await page.waitForTimeout(30);
  }

  // Archive then Undo with keyboard
  const targetRow = page.getByTestId("thread-row-msg-updates-ci@noreply.github.example");
  await targetRow.click();
  await page.waitForTimeout(100);
  await page.keyboard.press("e");
  await expect(page.getByTestId("toast-notice")).toContainText("Archived");
  await page.keyboard.press("z");
  await expect(page.getByTestId("toast-notice")).toContainText("Undid");
  await expect(targetRow).toBeVisible();

  // Snooze with chrono-node natural language then undo so fixture stays clean
  await page.keyboard.press("h");
  await expect(page.getByTestId("snooze-dialog")).toBeVisible();
  await page.getByTestId("snooze-input").fill("tomorrow 9am");
  await expect(page.getByTestId("snooze-preview")).toContainText("Scheduled for");
  await page.getByTestId("snooze-confirm").click();
  await expect(page.getByTestId("toast-notice")).toContainText("Snoozed");
  await page.keyboard.press("z");
  await expect(page.getByTestId("toast-notice")).toContainText("Undid");

  // Verify toast auto-dismisses cleanly instead of sticking forever
  await expect(page.getByTestId("toast-notice")).toHaveCount(0, { timeout: 6000 });

  await page.waitForTimeout(200);
  const perf = await page.evaluate(() => {
    const win = window as unknown as {
      mailclientPerf?: {
        summary: () => { count: number; p50: number; p95: number; p99: number; max: number };
        samples: { action: string; ms: number }[];
      };
    };
    return {
      summary: win.mailclientPerf?.summary() ?? { count: 0, p50: 0, p95: 0, p99: 0, max: 0 },
      samples: win.mailclientPerf?.samples ?? [],
    };
  });

  expect(perf.summary.count).toBeGreaterThanOrEqual(10);
  expect(perf.summary.p95).toBeLessThan(50);

  fs.mkdirSync(path.resolve("proof/perf"), { recursive: true });
  fs.writeFileSync(
    "proof/perf/latency-budget.json",
    `${JSON.stringify({ gate_ms: 50, measured: perf.summary, sample_count: perf.samples.length }, null, 2)}\n`,
  );

  await ctx.close();
});

test("GP-02: bulk star reports one refusal out of two conversations", async ({ context }) => {
  const page = await openMailclient(context, "alice@acme.example", "AlicePass123!");
  const accepted = "msg-exec-confidential@board.example";
  const refused = "msg-updates-ci@noreply.github.example";
  await page.route("**/*.toggle_flag", async (route) => {
    const { action, thread_id } = route.request().postDataJSON();
    if (action !== "star") return route.continue();
    const message = thread_id === accepted
      ? { ok: true, data: { status: "applied", thread_id, starred: true } }
      : { ok: false, error: { code: "NOT_FOUND", message: "Conversation unavailable" } };
    await route.fulfill({ json: { message } });
  });
  await page.getByTestId(`thread-checkbox-${accepted}`).click();
  await page.getByTestId(`thread-checkbox-${refused}`).click();
  await page.getByTestId("bulk-star-button").click();
  await expect(page.getByTestId("toast-notice")).toContainText("Updated 1 of 2 conversations.");
});

test("GP-02 mobile: responsive inbox, drawer, full-screen reader, context sheet, settings, and composer", async ({
  browser,
}) => {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 } });
  await loginFrappe(ctx.request, "alice@acme.example", "AlicePass123!");
  const page = await ctx.newPage();
  await page.goto(`${BASE_URL}/mailclient`, { waitUntil: "domcontentloaded" });
  await page.waitForSelector('[data-testid="mobile-top-bar"]', { timeout: 15_000 });
  await page.waitForSelector('[data-testid="thread-row-msg-so1042-root@nordwerk.example"]', {
    timeout: 15_000,
  });

  // 1. Mobile Inbox: NavRail hidden, zero horizontal overflow
  await expect(page.getByTestId("mobile-nav-drawer")).toHaveCount(0);
  await expect(page.getByTestId("nav-rail")).toHaveCount(0);
  const inboxOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(inboxOverflow).toBeLessThanOrEqual(1);
  fs.mkdirSync(path.resolve("proof/ui-audit"), { recursive: true });
  await page.screenshot({ path: "proof/ui-audit/16-mobile-inbox.png" });

  // 2. Mobile Navigation Drawer + inline Apps switcher
  await page.getByTestId("mobile-menu-button").click();
  await expect(page.getByTestId("mobile-nav-drawer")).toBeVisible();
  await page.getByTestId("app-switcher-trigger").click();
  await page.getByTestId("app-switcher-apps-trigger").click();
  await expect(page.getByTestId("app-switcher-apps-list")).toBeVisible();
  const drawerOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(drawerOverflow).toBeLessThanOrEqual(1);
  await page.screenshot({ path: "proof/ui-audit/17-mobile-drawer.png" });
  await page.getByTestId("mobile-nav-close").click();
  await expect(page.getByTestId("mobile-nav-drawer")).toHaveCount(0);

  // 3. Full-screen Mobile Reader (reader spans full viewport width, zero crushed column)
  await page.getByTestId("thread-row-msg-so1042-root@nordwerk.example").click();
  await expect(page.getByTestId("conversation-reader")).toBeVisible();
  await expect(page.getByTestId("mobile-reader-back")).toBeVisible();
  await expect(page.getByTestId("reader-subject")).toContainText("SO-1042");
  const readerBox = await page.getByTestId("conversation-reader").boundingBox();
  expect(readerBox?.width ?? 0).toBeGreaterThanOrEqual(380);
  const readerOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(readerOverflow).toBeLessThanOrEqual(1);
  await page.screenshot({ path: "proof/ui-audit/18-mobile-reader.png" });

  // 4. Mobile Frappe Context Bottom Sheet
  await page.getByTestId("mobile-context-button").click();
  await expect(page.getByTestId("mobile-context-sheet")).toBeVisible();
  await expect(page.getByTestId("context-lens-rail")).toBeVisible();
  await page.screenshot({ path: "proof/ui-audit/19-mobile-context-sheet.png" });
  await page.getByTestId("mobile-context-close").click();
  await expect(page.getByTestId("mobile-context-sheet")).toHaveCount(0);

  // Return to Inbox list
  await page.getByTestId("mobile-reader-back").click();
  await expect(page.getByTestId("mobile-top-bar")).toBeVisible();

  // 5. Full-screen Mobile Settings Dialog
  await page.getByTestId("mobile-menu-button").click();
  await page.getByTestId("mobile-nav-settings").click();
  await expect(page.getByTestId("settings-dialog")).toBeVisible();
  const settingsOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(settingsOverflow).toBeLessThanOrEqual(1);
  await page.screenshot({ path: "proof/ui-audit/20-mobile-settings.png" });
  await page.getByTestId("settings-close").click();

  // 6. Full-screen Mobile Composer Sheet
  await page.getByTestId("mobile-compose-button").click();
  await expect(page.getByTestId("composer-sheet")).toBeVisible();
  const composerBox = await page.getByTestId("composer-sheet").boundingBox();
  expect(composerBox?.width ?? 0).toBeGreaterThanOrEqual(380);
  expect(composerBox?.width ?? 999).toBeLessThanOrEqual(392);
  await page.screenshot({ path: "proof/ui-audit/21-mobile-composer.png" });

  await ctx.close();
});
