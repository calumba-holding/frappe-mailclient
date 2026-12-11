import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { BASE_URL, openMailclient } from "./support";

test("GP-03: collaborative draft, human Send Seal, Undo Send cancel, and clean outbound delivery", async ({
  browser,
}) => {
  const ctx = await browser.newContext();
  const page = await openMailclient(ctx, "alice@acme.example", "AlicePass123!");

  await page.getByTestId("thread-row-msg-so1042-root@nordwerk.example").click();
  await expect(page.getByTestId("reader-subject")).toContainText("SO-1042");

  // The command palette "Compose new message" opens a new message even with a thread selected.
  await page.keyboard.press("ControlOrMeta+k");
  await page.getByTestId("palette-cmd-compose").click();
  await expect(page.getByTestId("composer-title")).toHaveText("New message");
  await expect(page.getByTestId("composer-subject")).toHaveValue("");
  await page.getByLabel("Close composer").click();

  await page.keyboard.press("r");
  await expect(page.getByTestId("composer-title")).toHaveText("Reply");
  const body = page.getByTestId("composer-body");
  const quote = await body.inputValue();
  expect(quote).toMatch(/^\n\nOn \d{4}-\d{2}-\d{2} [\d:]+, .+ wrote:\n> /);
  const quotedLine = quote.split("\n").find((l) => l.startsWith("> ") && l.length > 6) ?? "";
  expect(quotedLine).not.toBe("");

  // Typed text lands above the quote (cursor starts at the top).
  const replyText = `Verified human-sealed confirmation ${Date.now()} for Dock B pickup.`;
  await page.keyboard.type(replyText);
  expect(await body.inputValue()).toBe(`${replyText}${quote}`);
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

  // The outgoing mail carries the quoted original below the new text.
  const commRes = await ctx.request.get(
    `${BASE_URL}/api/resource/Communication/${encodeURIComponent(releasePayload.message.data.communication)}`,
  );
  const sentHtml = ((await commRes.json()) as { data: { content: string } }).data.content;
  expect(sentHtml).toContain(replyText);
  expect(sentHtml).toContain(" wrote:</p>");
  const escapedQuote = quotedLine.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
  expect(sentHtml).toContain(`<p>${escapedQuote}</p>`);
  expect(sentHtml.indexOf(replyText)).toBeLessThan(sentHtml.indexOf(" wrote:"));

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

test("GP-03: forward uses the thread account and queues the original attachment", async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await openMailclient(ctx, "alice@acme.example", "AlicePass123!");

  await page.getByTestId("thread-row-msg-renewal-root@acmegmbh.example").click();
  await expect(page.getByTestId("reader-subject")).toContainText("Q4 Enterprise Renewal");

  await page.keyboard.press("f");
  await expect(page.getByTestId("composer-title")).toHaveText("Forward");
  await expect(page.getByTestId("composer-account")).toHaveValue("Support");
  await expect(page.getByTestId("composer-to")).toHaveValue("");
  await expect(page.getByTestId("composer-subject")).toHaveValue(
    "Fwd: Q4 Enterprise Renewal — Updated PO attached",
  );
  const body = await page.getByTestId("composer-body").inputValue();
  expect(body).toContain("---------- Forwarded message ---------");
  expect(body).toContain("From: Lukas Brandt <lukas.brandt@acmegmbh.example>");
  expect(body).toContain("Finance approved the Q4 renewal");
  await expect(page.getByTestId("composer-attachment")).toHaveCount(1);
  await expect(page.getByTestId("composer-attachment")).toContainText("PO-48000-Q4.txt");

  await page.getByTestId("composer-to").fill("finance@acme.example; controller@acme.example");
  fs.mkdirSync(path.resolve("proof/e2e"), { recursive: true });
  await page.screenshot({ path: "proof/e2e/gp03-forward-composer.png" });

  await page.getByTestId("seal-send-button").click();
  await expect(page.getByTestId("send-now-button")).toBeVisible();
  const releaseResponsePromise = page.waitForResponse(
    (resp) => resp.url().includes("mailclient.mail.http.routes.release_send") && resp.status() === 200,
  );
  await page.getByTestId("send-now-button").click();
  const releasePayload = (await (await releaseResponsePromise).json()) as {
    message: { ok: boolean; data: { status: string; email_queue: string } };
  };
  expect(releasePayload.message.data.status).toBe("sent");

  const queueRes = await ctx.request.get(
    `${BASE_URL}/api/resource/Email Queue/${encodeURIComponent(releasePayload.message.data.email_queue)}`,
  );
  expect(queueRes.ok()).toBe(true);
  const queue = ((await queueRes.json()) as { data: { attachments: string; message: string } }).data;
  const queued = JSON.parse(queue.attachments) as { fid: string }[];
  expect(queued).toHaveLength(1);
  expect(queue.message).toContain("multipart/mixed");
  expect(queue.message).not.toContain("In-Reply-To");
  expect(queue.message).toContain("To: finance@acme.example, controller@acme.example");

  await ctx.close();
});
