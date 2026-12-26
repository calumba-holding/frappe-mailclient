import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { authHeaders, BASE_URL, openMailclient } from "./support";

test("GP-05: DocType linking via Communication Link appears natively in Frappe Desk Activity Log", async ({
  browser,
}) => {
  const ctx = await browser.newContext();
  const page = await openMailclient(ctx, "alice@acme.example", "AlicePass123!");

  await page.getByTestId("thread-row-msg-renewal-root@acmegmbh.example").click();
  await expect(page.getByTestId("reader-subject")).toContainText("Q4 Enterprise Renewal");

  const denied = await ctx.request.post(`${BASE_URL}/api/method/mailclient.mail.http.routes.link_doctype`, {
    headers: authHeaders(ctx.request),
    data: {
      thread_id: "msg-renewal-root@acmegmbh.example",
      link_doctype: "User",
      link_name: "Administrator",
    },
  });
  expect(denied.status()).toBe(403);
  expect(await denied.json()).toMatchObject({
    message: { ok: false, error: { code: "DOCTYPE_PERMISSION_DENIED" } },
  });

  await page.keyboard.press("l");
  await expect(page.getByTestId("doctype-link-dialog")).toBeVisible();
  await page.getByTestId("link-search-input").fill("Q4 Enterprise Renewal");
  await page.waitForTimeout(300);

  const option = page.locator('[data-testid^="link-option-Note-"]').first();
  await expect(option).toBeVisible();
  await option.click();

  await expect(page.getByTestId("toast-notice")).toContainText("Activity Log");
  await expect(page.getByTestId("context-lens-rail")).toContainText("Acme GmbH Q4 Enterprise Renewal");

  // Execute keyboard-derived DocType verb from Context Lens
  const verbButton = page.getByTestId("verb-append_timeline_note");
  await expect(verbButton).toBeVisible();
  await verbButton.click();
  await expect(page.getByTestId("toast-notice")).toContainText("Executed:");

  // Follow the native Frappe Desk route to verify the email is in Frappe Desk's Activity Log
  const deskHref = await page
    .locator('[data-testid^="linked-entity-Note-"] a')
    .first()
    .getAttribute("href");
  expect(deskHref).toBeTruthy();

  await page.goto(`${BASE_URL}${deskHref ?? ""}`, { waitUntil: "domcontentloaded" });
  await page.waitForSelector(".form-footer, .timeline-items, .comment-box", { timeout: 20_000 });
  await page.waitForTimeout(800);
  await expect(page.locator("body")).toContainText("Q4 Enterprise Renewal");

  fs.mkdirSync(path.resolve("proof/e2e"), { recursive: true });
  await page.screenshot({ path: "proof/e2e/gp05-desk-activity-log.png", fullPage: true });
  await ctx.close();
});
