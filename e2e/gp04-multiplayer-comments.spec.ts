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

  const noteText = `Multiplayer sync note @bob ${Date.now()}`;
  await alicePage.getByTestId("comment-input").fill(noteText);
  await alicePage.getByTestId("comment-submit").click();
  await expect(alicePage.getByTestId("internal-comments")).toContainText(noteText);

  // Alice starts replying -> acquires drafting lease
  await alicePage.keyboard.press("r");
  await expect(alicePage.getByTestId("composer-sheet")).toBeVisible();
  await alicePage.waitForTimeout(250);

  // Bob refreshes the conversation -> sees Alice's internal note AND drafting claim presence
  await bobPage.getByTestId(`thread-row-${threadId}`).click();
  await expect(bobPage.getByTestId("internal-comments")).toContainText(noteText);
  await expect(bobPage.getByTestId("presence-bar")).toContainText("alice@acme.example is drafting");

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

  // Release Alice's claim so other tests remain clean
  await aliceCtx.request.post(`${BASE_URL}/api/method/mailclient.mail.http.routes.release_claim`, {
    headers: authHeaders(aliceCtx.request),
    data: { thread_id: threadId },
  });

  await aliceCtx.close();
  await bobCtx.close();
});
