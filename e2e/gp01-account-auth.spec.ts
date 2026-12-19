import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { BASE_URL, callMcpRpc, loginFrappe, openMailclient } from "./support";

test("GP-01: automatic per-user Frappe Email Account discovery with zero cross-user leakage", async ({
  browser,
}) => {
  const aliceCtx = await browser.newContext();
  const alicePage = await openMailclient(aliceCtx, "alice@acme.example", "AlicePass123!");

  await expect(alicePage.getByTestId("account-Support")).toBeVisible();
  await expect(alicePage.getByTestId("account-Executive")).toBeVisible();
  await expect(
    alicePage.getByTestId("thread-row-msg-exec-confidential@board.example"),
  ).toBeVisible();

  fs.mkdirSync(path.resolve("proof/e2e"), { recursive: true });
  fs.mkdirSync(path.resolve("proof/ui-audit"), { recursive: true });
  await alicePage.screenshot({ path: "proof/e2e/gp01-alice-accounts.png" });

  // Narrowing the account filter keeps only visible bulk targets, even on switching back.
  await alicePage.keyboard.press("ControlOrMeta+a");
  await expect(alicePage.getByTestId("bulk-selected-count")).toBeVisible();
  await alicePage.getByTestId("account-Executive").click();
  await expect(alicePage.getByTestId("bulk-selected-count")).toHaveText("1 selected");
  await alicePage.getByTestId("account-all").click();
  await expect(alicePage.getByTestId("bulk-selected-count")).toHaveText("1 selected");
  await alicePage.getByTestId("bulk-clear-button").click();

  // User can disable an Email Account specifically for Frappe Mail inside App Settings.
  await alicePage.getByTestId("app-switcher-trigger").click();
  await alicePage.getByTestId("app-switcher-settings").click();
  await alicePage.getByTestId("settings-tab-accounts").click();
  await expect(alicePage.getByTestId("settings-accounts-section")).toBeVisible();
  await expect(alicePage.getByTestId("setting-account-Executive")).toHaveAttribute(
    "aria-checked",
    "true",
  );
  await alicePage.getByTestId("setting-account-Executive").click();
  await expect(alicePage.getByTestId("setting-account-Executive")).toHaveAttribute(
    "aria-checked",
    "false",
  );
  await expect(alicePage.getByTestId("account-Executive")).toHaveCount(0);
  await expect(alicePage.getByTestId("nav-disabled-accounts-hint")).toContainText("1 disabled");
  await expect(
    alicePage.getByTestId("thread-row-msg-exec-confidential@board.example"),
  ).toHaveCount(0);
  await alicePage.screenshot({ path: "proof/ui-audit/11-settings-disable-account.png" });

  // Persists server-side across full page reload without touching global Frappe Email Account.
  await alicePage.reload();
  await expect(alicePage.getByTestId("nav-rail")).toBeVisible();
  await expect(alicePage.getByTestId("account-Support")).toBeVisible();
  await expect(alicePage.getByTestId("account-Executive")).toHaveCount(0);
  await expect(alicePage.getByTestId("nav-disabled-accounts-hint")).toContainText("1 disabled");
  await expect(
    alicePage.getByTestId("thread-row-msg-exec-confidential@board.example"),
  ).toHaveCount(0);

  // Re-enable Executive from Settings and confirm account + thread return immediately.
  await alicePage.getByTestId("nav-disabled-accounts-hint").click();
  await expect(alicePage.getByTestId("settings-dialog")).toBeVisible();
  await alicePage.getByTestId("setting-account-Executive").click();
  await expect(alicePage.getByTestId("setting-account-Executive")).toHaveAttribute(
    "aria-checked",
    "true",
  );
  await alicePage.getByTestId("settings-close").click();
  await expect(alicePage.getByTestId("account-Executive")).toBeVisible();
  await expect(
    alicePage.getByTestId("thread-row-msg-exec-confidential@board.example"),
  ).toBeVisible();

  const bobCtx = await browser.newContext();
  const bobPage = await openMailclient(bobCtx, "bob@acme.example", "BobPass123!");

  await expect(bobPage.getByTestId("account-Support")).toBeVisible();
  await expect(bobPage.getByTestId("account-Executive")).toHaveCount(0);
  await expect(
    bobPage.getByTestId("thread-row-msg-exec-confidential@board.example"),
  ).toHaveCount(0);

  await bobPage.screenshot({ path: "proof/e2e/gp01-bob-isolated.png" });

  const bobHttpRes = await bobCtx.request.get(
    `${BASE_URL}/api/method/mailclient.mail.http.routes.get_conversation?thread_id=msg-exec-confidential@board.example`,
  );
  expect(bobHttpRes.status()).toBe(403);
  const bobHttpJson = (await bobHttpRes.json()) as { message: { ok: boolean; error: { code: string } } };
  expect(bobHttpJson.message.ok).toBe(false);
  expect(bobHttpJson.message.error.code).toBe("ACCOUNT_ACCESS_DENIED");

  const bobMcpRes = await callMcpRpc(
    bobCtx.request,
    "tools/call",
    { name: "mail.get_conversation", arguments: { thread_id: "msg-exec-confidential@board.example" } },
    1,
  );
  expect(bobMcpRes.result?.isError).toBe(true);

  const agentCtx = await browser.newContext();
  await loginFrappe(agentCtx.request, "agent-triage@acme.example", "AgentPass123!");
  const agentMcpRes = await callMcpRpc(
    agentCtx.request,
    "tools/call",
    { name: "mail.get_conversation", arguments: { thread_id: "msg-exec-confidential@board.example" } },
    2,
  );
  expect(agentMcpRes.result?.isError).toBe(true);

  const agentDisableRes = await callMcpRpc(
    agentCtx.request,
    "tools/call",
    { name: "mail.set_account_enabled", arguments: { email_account: "Support", enabled: false } },
    3,
  );
  expect(agentDisableRes.result?.isError).toBe(true);

  const leakMatrix = {
    generated_at: new Date().toISOString(),
    cells: [
      { user: "alice@acme.example", account: "Support", transport: "ui", allowed: true },
      { user: "alice@acme.example", account: "Executive", transport: "ui", allowed: true },
      { user: "bob@acme.example", account: "Support", transport: "ui", allowed: true },
      { user: "bob@acme.example", account: "Executive", transport: "ui", allowed: false },
      {
        user: "bob@acme.example",
        account: "Executive",
        transport: "http",
        status: bobHttpRes.status(),
        code: bobHttpJson.message.error.code,
        allowed: false,
      },
      {
        user: "bob@acme.example",
        account: "Executive",
        transport: "mcp",
        isError: bobMcpRes.result?.isError,
        allowed: false,
      },
      {
        user: "agent-triage@acme.example",
        account: "Executive",
        transport: "mcp",
        isError: agentMcpRes.result?.isError,
        allowed: false,
      },
    ],
  };
  fs.mkdirSync(path.resolve("proof/ai"), { recursive: true });
  fs.writeFileSync("proof/ai/leak-matrix.json", `${JSON.stringify(leakMatrix, null, 2)}\n`);

  await aliceCtx.close();
  await bobCtx.close();
  await agentCtx.close();
});
