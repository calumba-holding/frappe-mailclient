import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { BASE_URL, authHeaders, loginFrappe, openMailclient } from "./support";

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
  const { content: sentHtml, message_id: messageId } =
    ((await commRes.json()) as { data: { content: string; message_id: string } }).data;
  expect(messageId).toMatch(/^mailclient-[a-f0-9]+@frappe[.]local$/);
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

test("GP-03: a docked reply keeps its thread, text and quote while the user reads other mail", async ({
  browser,
}) => {
  const ctx = await browser.newContext();
  const threadId = "msg-updates-ci@noreply.github.example";
  const openDraftsUrl = `${BASE_URL}/api/resource/Mail Draft?filters=${encodeURIComponent(
    JSON.stringify([
      ["thread_id", "=", threadId],
      ["draft_state", "in", ["editing", "proposed", "queued_undo", "stale"]],
    ]),
  )}`;
  await loginFrappe(ctx.request, "alice@acme.example", "AlicePass123!");
  const listed = (await (await ctx.request.get(openDraftsUrl)).json()) as { data: { name: string }[] };
  expect(listed.data, "an open draft on this thread would replace the fresh reply; this test never deletes it").toEqual([]);
  let createReserved = false;
  let createdDraftId: string | null = null;
  const blockedDraftWrites: string[] = [];
  const draftWriteOps = ["upsert_draft", "patch_draft_block", "seal_and_send", "cancel_send", "release_send"];
  const draftWriteUrl = (url: URL) =>
    draftWriteOps.some((op) => url.pathname === `/api/method/mailclient.mail.http.routes.${op}`);
  await ctx.route(draftWriteUrl, async (route) => {
    const request = route.request();
    const sent = request.postDataJSON() as { draft_id?: string | null; thread_id?: string | null } | null;
    const isIntendedCreate =
      request.url().endsWith(".upsert_draft") && !sent?.draft_id && sent?.thread_id === threadId && !createReserved;
    if (!isIntendedCreate) {
      blockedDraftWrites.push(`${request.url()} ${request.postData() ?? ""}`);
      await route.fulfill({ status: 409, json: { exc_type: "TestGuard" } });
      return;
    }
    createReserved = true;
    const response = await route.fetch();
    if (response.ok()) {
      createdDraftId = ((await response.json()) as { message: { data: { name: string } } }).message.data.name;
    }
    await route.fulfill({ response });
  });
  try {
    const page = await openMailclient(ctx, "alice@acme.example", "AlicePass123!");

    await page.getByTestId(`thread-row-${threadId}`).click();
    await expect(page.getByTestId("reader-subject")).toContainText("Nightly ERP backup completed in 42s");
    await page.keyboard.press("r");
    await expect(page.getByTestId("composer-title")).toHaveText("Reply");
    const body = page.getByTestId("composer-body");
    const quote = await body.inputValue();
    expect(quote.startsWith("\n\nOn ")).toBe(true);
    expect(quote.endsWith(" wrote:\n> All MariaDB snapshots verified cleanly.")).toBe(true);
    const replyText = `Docked reply ${Date.now()}`;
    await page.keyboard.type(replyText);

    await page.getByTestId("composer-size-toggle").click();
    await expect(page.getByTestId("composer-backdrop")).toHaveCount(0);
    await page.getByTestId("thread-row-msg-renewal-root@acmegmbh.example").click();
    await expect(page.getByTestId("reader-subject")).toContainText("Q4 Enterprise Renewal");
    await expect(page.getByTestId("composer-title")).toHaveText("Reply");
    await expect(body).toHaveValue(`${replyText}${quote}`);

    await page.keyboard.press("f");
    await expect(page.getByTestId("toast-notice")).toContainText("Send or close the open message first.");
    await expect(page.getByTestId("composer-backdrop")).toBeVisible();
    await expect(page.getByTestId("composer-title")).toHaveText("Reply");
    await expect(page.getByTestId("composer-subject")).toHaveValue("Re: Nightly ERP backup completed in 42s");
    await expect(body).toHaveValue(`${replyText}${quote}`);
    fs.mkdirSync(path.resolve("proof/e2e"), { recursive: true });
    await page.screenshot({ path: "proof/e2e/gp03-docked-reply-kept.png" });

    const saveResponse = page.waitForResponse((res) => res.url().includes("mailclient.mail.http.routes.upsert_draft"));
    await page.getByTestId("save-draft-button").click();
    const saved = await saveResponse;
    expect(JSON.stringify(saved.request().postDataJSON())).toContain(`"thread_id":"${threadId}"`);
    expect(createdDraftId).toBeTruthy();
    await expect(page.getByTestId("draft-sha")).toBeVisible();
    await expect(page.getByTestId("reader-subject")).toContainText("Q4 Enterprise Renewal");

    await page.getByLabel("Close composer").click();
    await page.getByTestId(`thread-row-${threadId}`).click();
    await expect(page.getByTestId("reader-subject")).toContainText("Nightly ERP backup completed in 42s");
    await page.keyboard.press("r");
    await expect(body).toHaveValue(`${replyText}\n${quote.trim()}`);

    await page.getByLabel("Close composer").click();
    expect(blockedDraftWrites, "the test may only create its own draft, never write to an existing one").toEqual([]);
  } finally {
    if (createdDraftId) {
      const res = await ctx.request.delete(`${BASE_URL}/api/resource/Mail Draft/${encodeURIComponent(createdDraftId)}`, {
        headers: authHeaders(ctx.request),
      });
      expect(res.ok()).toBe(true);
    }
    await ctx.close();
  }
});

test("GP-03: retrying a lost draft response preserves the draft and the latest edit", async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await openMailclient(ctx, "alice@acme.example", "AlicePass123!");
  const subject = `Draft retry ${Date.now()}`;
  const writes: { client_draft_id: string; client_draft_revision: number }[] = [];
  const drafts: { name: string; body_html: string }[] = [];
  await page.route("**/mailclient.mail.http.routes.upsert_draft", async (route) => {
    writes.push(route.request().postDataJSON());
    const response = await route.fetch();
    const draft = (await response.json()).message?.data;
    if (draft?.subject === subject) drafts.push(draft);
    if (writes.length === 1) await route.abort("failed");
    else await route.fulfill({ response });
  });

  try {
    await page.keyboard.press("c");
    await page.getByTestId("composer-to").fill("receiver@acme.example");
    await page.getByTestId("composer-subject").fill(subject);
    await page.getByTestId("composer-body").fill("First version");
    await page.getByTestId("save-draft-button").click();
    await expect(page.getByTestId("toast-notice")).toBeVisible();
    expect(drafts[0]?.name).toBeTruthy();
    await expect(page.getByTestId("draft-sha")).toHaveCount(0);

    await page.getByTestId("composer-body").fill("Second version");
    await page.getByTestId("save-draft-button").click();
    await expect(page.getByTestId("draft-sha")).toBeVisible();
    expect(writes[0]?.client_draft_id).toBeTruthy();
    expect(writes[1]).toMatchObject({ client_draft_id: writes[0]?.client_draft_id, client_draft_revision: 2 });
    expect(drafts[1]?.name).toBe(drafts[0]?.name);
    expect(drafts[1]?.body_html).toContain("Second version");
  } finally {
    for (const id of new Set(drafts.map((draft) => draft.name))) {
      const res = await ctx.request.delete(`${BASE_URL}/api/resource/Mail Draft/${encodeURIComponent(id)}`, {
        headers: authHeaders(ctx.request),
      });
      expect(res.ok()).toBe(true);
    }
    await ctx.close();
  }
});
