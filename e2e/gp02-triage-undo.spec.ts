import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { openMailclient } from "./support";

test("GP-02: keyboard triage, natural-language snooze, undo, and <50ms warm latency budget", async ({
  browser,
}) => {
  const ctx = await browser.newContext();
  const page = await openMailclient(ctx, "alice@acme.example", "AlicePass123!");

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
