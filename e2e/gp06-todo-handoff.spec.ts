import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { authHeaders, BASE_URL, callMcpRpc, loginFrappe, openMailclient } from "./support";

test("GP-06: collaborative ToDo assignment, MCP handoff lease, unauthorized assignee guard, and Desk sync", async ({
  browser,
}) => {
  const aliceCtx = await browser.newContext();
  const alicePage = await openMailclient(aliceCtx, "alice@acme.example", "AlicePass123!");

  await alicePage.getByTestId("thread-row-msg-so1042-root@nordwerk.example").click();
  await alicePage.keyboard.press("t");
  await expect(alicePage.getByTestId("todo-assign-dialog")).toBeVisible();

  const taskDesc = `Audit carrier SLA ${Date.now()}`;
  await alicePage.getByTestId("todo-description-input").fill(taskDesc);
  await alicePage.getByTestId("todo-assignee-input").fill("agent-triage@acme.example");
  await alicePage.getByTestId("todo-priority-select").selectOption("High");
  await alicePage.getByTestId("todo-submit-button").click();

  await expect(alicePage.getByTestId("toast-notice")).toContainText("Assigned ToDo");
  await expect(alicePage.getByTestId("context-lens-rail")).toContainText(taskDesc);

  // Agent claims the ToDo handoff over real Streamable HTTP MCP even with no browser open
  const agentCtx = await browser.newContext();
  await loginFrappe(agentCtx.request, "agent-triage@acme.example", "AgentPass123!");

  const listRes = await callMcpRpc(
    agentCtx.request,
    "tools/call",
    { name: "mail.list_todos", arguments: { scope: "assigned_to_me" } },
    10,
  );
  const todos = (listRes.result?.structuredContent ?? []) as { name: string; description: string }[];
  const created = todos.find((t) => t.description.includes(taskDesc));
  expect(created).toBeTruthy();

  const claimRes = await callMcpRpc(
    agentCtx.request,
    "tools/call",
    { name: "mail.claim_handoff", arguments: { todo_name: created?.name ?? "" } },
    11,
  );
  expect(claimRes.result?.isError).toBe(false);
  const claimed = claimRes.result?.structuredContent as { lease_generation: number };
  expect(claimed.lease_generation).toBeGreaterThanOrEqual(1);

  // Stale lease generation MUST fail
  const staleRes = await callMcpRpc(
    agentCtx.request,
    "tools/call",
    {
      name: "mail.hand_back_handoff",
      arguments: {
        todo_name: created?.name ?? "",
        lease_generation: claimed.lease_generation + 99,
        hand_back_to: "alice@acme.example",
      },
    },
    12,
  );
  expect(staleRes.result?.isError).toBe(true);

  // Valid lease hands back cleanly to Alice
  const handBackRes = await callMcpRpc(
    agentCtx.request,
    "tools/call",
    {
      name: "mail.hand_back_handoff",
      arguments: {
        todo_name: created?.name ?? "",
        lease_generation: claimed.lease_generation,
        hand_back_to: "alice@acme.example",
        summary_note: "Checked SLA: carrier confirmed 11:00 CET pickup.",
      },
    },
    13,
  );
  expect(handBackRes.result?.isError).toBe(false);

  // Assigning a thread from Executive account to Bob (who lacks Executive access) MUST fail
  const forbiddenAssign = await aliceCtx.request.post(
    `${BASE_URL}/api/method/mailclient.mail.http.routes.create_todo`,
    {
      headers: authHeaders(aliceCtx.request),
      data: {
        thread_id: "msg-exec-confidential@board.example",
        allocated_to: "bob@acme.example",
        description: "Must be rejected to prevent DocShare widening",
      },
    },
  );
  expect(forbiddenAssign.status()).toBe(403);

  // Verify the handed-back ToDo renders natively in Frappe Desk
  await alicePage.goto(`${BASE_URL}/app/todo/${created?.name ?? ""}`, { waitUntil: "domcontentloaded" });
  await alicePage.waitForSelector(".form-layout, .page-title", { timeout: 20_000 });
  await alicePage.waitForTimeout(600);
  await expect(alicePage.locator("body")).toContainText(taskDesc);

  fs.mkdirSync(path.resolve("proof/e2e"), { recursive: true });
  await alicePage.screenshot({ path: "proof/e2e/gp06-desk-todo.png" });

  await aliceCtx.close();
  await agentCtx.close();
});
