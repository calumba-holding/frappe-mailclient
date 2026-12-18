import { expect, test } from "@playwright/test";
import { openMailclient } from "./support";

test("Sent and Spam show server messages without acting on the hidden inbox", async ({ browser }) => {
  const context = await browser.newContext();
  const page = await openMailclient(context, "alice@acme.example", "AlicePass123!");
  await page.getByTestId("account-Support").click();
  await page.getByTestId("nav-junk").click();
  await expect(page.getByTestId("imap-junk")).toContainText("Incoming IMAP is not enabled");
  await page.route("**/mailclient.mail.http.routes.read_imap_folder", async (route) => {
    const { email_account, folder, uid } = route.request().postDataJSON();
    expect(email_account).toBe("Support");
    const data = uid
      ? { body: "Plain text <img src='/pixel'>", truncated: false }
      : {
          mailbox: folder === "sent" ? "Sent Messages" : "INBOX.Junk",
          uidvalidity: "98",
          before: 0,
          messages: [{
            uid: 42, subject: folder === "sent" ? "Re: Project" : "Offer",
            from: "sender@example.org", to: "team@example.org", date: "Thu, 17 Dec 2026 10:00:00 +0100",
          }],
        };
    await route.fulfill({ json: { message: { ok: true, data } } });
  });
  await page.getByRole("button", { name: "Refresh Support" }).click();
  await page.getByRole("button", { name: /Offer/ }).click();
  const spam = page.getByTestId("imap-junk");
  await expect(spam).toContainText("Plain text <img");
  await expect(spam.locator("img")).toHaveCount(0);
  await page.keyboard.press("#");
  await expect(page.getByTestId("toast-undo-button")).toHaveCount(0);
  await page.getByTestId("nav-sent").click();
  await expect(page.getByTestId("imap-sent")).toContainText("team@example.org");
  await expect(page.getByTestId("imap-sent")).toContainText("Re: Project");
  await page.getByTestId("nav-inbox").click();
  await expect(page.getByTestId("reader-subject")).toBeVisible();
  await context.close();
});
