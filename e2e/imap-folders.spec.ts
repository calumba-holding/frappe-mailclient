import { expect, test } from "@playwright/test";
import { openMailclient } from "./support";

test("Sent and Spam show server messages without acting on the hidden inbox", async ({ browser }) => {
  const context = await browser.newContext();
  const page = await openMailclient(context, "alice@acme.example", "AlicePass123!");
  await page.getByTestId("account-Support").click();
  await page.getByTestId("nav-junk").click();
  await expect(page.getByTestId("imap-junk")).toContainText("Incoming IMAP is not enabled");
  let validity = "98";
  await page.route("**/mailclient.mail.http.routes.read_imap_folder", async (route) => {
    const { email_account, folder, uid, before } = route.request().postDataJSON();
    expect(email_account).toBe("Support");
    const data = uid
      ? { body: "Plain text <img src='/pixel'>", truncated: false }
      : {
          mailbox: folder === "sent" ? "Sent Messages" : "INBOX.Junk",
          uidvalidity: validity,
          before: folder === "junk" && !before ? 3 : 0,
          messages: [{
            uid: 42, subject: folder === "sent" ? "Re: Project" : "Offer",
            from: "sender@example.org", to: "team@example.org", date: "Thu, 17 Dec 2026 10:00:00 +0100",
          }, ...(before ? [{ uid: 41, subject: "Previous offer", from: "sender@example.org" }] : [])],
        };
    await route.fulfill({ json: { message: { ok: true, data } } });
  });
  await page.getByRole("button", { name: "Refresh Support" }).click();
  await page.getByRole("button", { name: /Offer/ }).click();
  const spam = page.getByTestId("imap-junk");
  const checkSent = page.getByRole("button", { name: "Check for missing mail" });
  await expect(checkSent).toHaveCount(0);
  await expect(spam).toContainText("Plain text <img");
  await expect(spam.locator("img")).toHaveCount(0);
  await spam.getByRole("button", { name: "Load older messages" }).click();
  await expect(spam.getByText("Previous offer")).toBeVisible();
  await expect(spam.locator("article")).toHaveCount(2);
  await page.keyboard.press("#");
  await expect(page.getByTestId("toast-undo-button")).toHaveCount(0);
  const actions: string[] = [];
  const digest = "a".repeat(64);
  await page.route("**/mailclient.mail.http.routes.restore_sent", async (route) => {
    const body = route.request().postDataJSON();
    actions.push(body.action);
    expect(body).toEqual({ email_account: "Support", action: body.action, ...(body.action === "restore" ? { digest } : {}) });
    const data = {
      missing: 2, present: 1, verified: body.action === "restore" ? 2 : 0,
      unconfirmed: 1, unavailable: 0, ambiguous: 0, digest,
    };
    await route.fulfill({ json: { message: { ok: true, data } } });
  });
  await page.getByTestId("nav-sent").click();
  await expect(page.getByTestId("imap-sent")).toContainText("team@example.org");
  await expect(page.getByTestId("imap-sent")).toContainText("Re: Project");
  expect(actions).toEqual([]);
  await checkSent.click();
  const sent = page.getByTestId("imap-sent");
  await expect(sent).toContainText("Found 2 missing copies");
  await expect(sent).toContainText("1 skipped");
  await sent.getByRole("button", { name: "Cancel" }).click();
  expect(actions).toEqual(["preview"]);
  await checkSent.click();
  await expect(sent).toContainText("Found 2 missing copies");
  validity = "99";
  await sent.getByRole("button", { name: "Refresh Support" }).click();
  await expect(sent.getByRole("button", { name: "Restore to Sent" })).toHaveCount(0);
  await checkSent.click();
  const refreshed = page.waitForRequest("**/mailclient.mail.http.routes.read_imap_folder");
  await sent.getByRole("button", { name: "Restore to Sent" }).click();
  await refreshed;
  await expect(sent).toContainText("Restored 2 to Sent");
  expect(actions).toEqual(["preview", "preview", "preview", "restore"]);
  await page.getByTestId("nav-inbox").click();
  await expect(page.getByTestId("reader-subject")).toBeVisible();
  await context.close();
});
