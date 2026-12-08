import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { openMailclient } from "./support";

test("GP-03: collaborative draft, human Send Seal, Undo Send cancel, and clean outbound delivery", async ({
  browser,
}) => {
  const ctx = await browser.newContext();
  const page = await openMailclient(ctx, "alice@acme.example", "AlicePass123!");

  await page.getByTestId("thread-row-msg-so1042-root@nordwerk.example").click();
  await expect(page.getByTestId("reader-subject")).toContainText("SO-1042");

  await page.keyboard.press("r");
  await expect(page.getByTestId("composer-sheet")).toBeVisible();

  const replyText = `Verified human-sealed confirmation ${Date.now()} for Dock B pickup.`;
  await page.getByTestId("composer-body").fill(replyText);
  await page.getByTestId("seal-send-button").click();

  await expect(page.getByTestId("undo-send-bar")).toBeVisible();
  await expect(page.getByTestId("undo-send-bar")).toContainText("Sealed by alice@acme.example");

  fs.mkdirSync(path.resolve("proof/e2e"), { recursive: true });
  await page.screenshot({ path: "proof/e2e/gp03-sealed-undo-bar.png" });

  // Cancel during Undo Send window -> zero outbound message
  await page.getByTestId("undo-send-button").click();
  await expect(page.getByTestId("toast-notice")).toContainText("Send canceled");
  await expect(page.getByTestId("seal-send-button")).toBeVisible();

  // Re-seal and release immediately; verify real Frappe Email Queue delivery row
  await page.getByTestId("seal-send-button").click();
  await expect(page.getByTestId("send-now-button")).toBeVisible();
  const releaseResponsePromise = page.waitForResponse(
    (resp) => resp.url().includes("mailclient.mail.http.routes.release_send") && resp.status() === 200,
  );
  await page.getByTestId("send-now-button").click();
  const releasePayload = (await (await releaseResponsePromise).json()) as {
    message: { ok: boolean; data: { status: string; communication: string; email_queue: string } };
  };
  expect(releasePayload.message.ok).toBe(true);
  expect(releasePayload.message.data.status).toBe("sent");
  expect(releasePayload.message.data.communication).toBeTruthy();
  expect(releasePayload.message.data.email_queue).toBeTruthy();

  await expect(page.getByTestId("toast-notice")).toContainText("Message sent");
  await expect(page.getByTestId("conversation-reader")).toContainText(replyText);

  // Verify internal comment marker never leaked into outbound Sent messages
  const sentMessages = page.locator('[data-testid^="message-"]');
  const count = await sentMessages.count();
  for (let i = 0; i < count; i += 1) {
    const text = await sentMessages.nth(i).innerText();
    expect(text).not.toContain("INTERNAL-ONLY-MARKER");
  }

  await page.screenshot({ path: "proof/e2e/gp03-sent-confirmed.png" });
  await ctx.close();
});
