import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { authHeaders, BASE_URL, openMailclient } from "./support";

test("GP-04: multiplayer drafting claim collision and internal team comments across two users", async ({
  browser,
}) => {
  const aliceCtx = await browser.newContext();
  const bobCtx = await browser.newContext();

  const alicePage = await openMailclient(aliceCtx, "alice@acme.example", "AlicePass123!");
  const bobPage = await openMailclient(bobCtx, "bob@acme.example", "BobPass123!");
  const serverErrors: string[] = [];
  for (const p of [alicePage, bobPage]) {
    p.on("response", (resp) => {
      if (resp.status() >= 500) {
        serverErrors.push(`${resp.status()} ${resp.url()}`);
      }
    });
  }

  const threadId = "msg-renewal-root@acmegmbh.example";
  await alicePage.getByTestId(`thread-row-${threadId}`).click();
  await bobPage.getByTestId(`thread-row-${threadId}`).click();

  const aliceActivity = alicePage.getByTestId("thread-activity");
  const bobActivity = bobPage.getByTestId("thread-activity");
  await expect(aliceActivity).toHaveText("Bob Weber is viewing");
  await expect(bobActivity).toHaveText("Alice Meyer is viewing");

  const noteText = `Multiplayer sync note @bob ${Date.now()}`;
  await alicePage.getByTestId("comment-input").fill(noteText);
  await expect(bobActivity).toHaveText("Alice Meyer is typing…");
  await expect(bobPage.getByTestId("internal-comments")).not.toContainText(noteText);
  await alicePage.getByTestId("comment-submit").click();
  await expect(bobActivity).toHaveText("Alice Meyer is viewing");
  await expect(alicePage.getByTestId("internal-comments")).toContainText(noteText);

  // Alice starts replying -> acquires drafting lease
  await alicePage.keyboard.press("r");
  await expect(alicePage.getByTestId("composer-sheet")).toBeVisible();

  // Bob sees both changes over the account socket without reopening the conversation.
  await expect(bobPage.getByTestId("internal-comments")).toContainText(noteText);
  await expect(bobPage.getByTestId("presence-bar")).toContainText("alice@acme.example is drafting");
  await expect(alicePage.getByTestId("composer-sheet").getByTestId("thread-activity")).toHaveText("Bob Weber is viewing");
  const reply = alicePage.getByTestId("composer-body");
  await reply.fill("Unsent reply");
  await expect(bobActivity).toHaveText("Alice Meyer is typing…");
  await reply.blur();
  await expect(bobActivity).toHaveText("Alice Meyer is viewing");

  // Bob attempting to acquire drafting claim gets 409 COLLISION_BLOCKED
  const collisionRes = await bobCtx.request.post(
    `${BASE_URL}/api/method/mailclient.mail.http.routes.acquire_claim`,
    {
      headers: authHeaders(bobCtx.request),
      data: { thread_id: threadId, kind: "drafting" },
    },
  );
  expect(collisionRes.status()).toBe(409);
  const collisionJson = (await collisionRes.json()) as { message: { error: { code: string } } };
  expect(collisionJson.message.error.code).toBe("COLLISION_BLOCKED");

  expect(serverErrors).toEqual([]);
  fs.mkdirSync(path.resolve("proof/e2e"), { recursive: true });
  await bobPage.screenshot({ path: "proof/e2e/gp04-multiplayer-collision.png" });

  // The reader and the open reply both drop activity when a teammate leaves.
  await bobPage.getByTestId("comment-input").fill("Private note");
  await expect(aliceActivity).toHaveText("Bob Weber is typing…");
  await bobPage.getByTestId("thread-row-msg-so1042-root@nordwerk.example").click();
  await expect(bobPage.getByTestId("reader-subject")).toContainText("SO-1042");
  await expect(bobActivity).toBeHidden();
  await expect(aliceActivity).toBeHidden();

  // Release Alice's claim so other tests remain clean
  await aliceCtx.request.post(`${BASE_URL}/api/method/mailclient.mail.http.routes.release_claim`, {
    headers: authHeaders(aliceCtx.request),
    data: { thread_id: threadId },
  });

  await aliceCtx.close();
  await bobCtx.close();
});

test("GP-04: unsent notes stay on their thread and survive refusals", async ({ context }) => {
  const page = await openMailclient(context, "alice@acme.example", "AlicePass123!");
  const input = page.getByTestId("comment-input");
  const submit = page.getByTestId("comment-submit");
  const first = page.getByTestId("thread-row-msg-renewal-root@acmegmbh.example");
  const second = page.getByTestId("thread-row-msg-so1042-root@nordwerk.example");
  let attempts = 0;
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => { finish = resolve; });
  await page.route("**/*.add_comment", async (route) => {
    attempts++;
    if (attempts === 1) {
      await route.fulfill({ json: { message: { ok: false, error: { code: "VALIDATION_ERROR", message: "Note refused" } } } });
      return;
    }
    await pending;
    await route.fulfill({ json: { message: { ok: true, data: { status: "posted" } } } });
  });

  await first.click();
  await input.fill("Review the renewal.");
  await second.click();
  await expect(page.getByTestId("reader-subject")).toContainText("SO-1042");
  await expect.soft(input).toHaveValue("", { timeout: 1000 });
  await input.fill("Check availability.");
  await submit.click();
  await expect(page.getByTestId("toast-notice")).toContainText("Note refused");
  await expect.soft(input).toHaveValue("Check availability.", { timeout: 1000 });
  await first.click();
  await expect(input).toHaveValue("Review the renewal.", { timeout: 2000 });

  await submit.click();
  await expect(submit).toBeDisabled();
  await input.fill("Another note.");
  await input.press("Enter");
  finish();
  await expect(submit).toBeEnabled();
  expect(attempts).toBe(2);
  await expect(input).toHaveValue("Another note.");
  await second.click();
  await expect(input).toHaveValue("Check availability.");
});
