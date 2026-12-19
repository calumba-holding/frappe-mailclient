import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { parseMailtoUri } from "@/platform/types";
import { splitRecipients } from "./compose";

const recipients = {
  customer: '"Meyer, Mia" <mia@example.org>',
  team: '"Service; EU" <service@example.org>',
  assistant: "assistant@example.org",
  comment: "info@example.org (Sales (East, West); Team)",
  escaped: String.raw`"Tom \"Tommy\", Meyer" <tom@example.org>`,
};
type Action = keyof typeof recipients | "reopen";

const composer = host({
  open: () => ({ to: "" }),
  act(form, action: Action) {
    if (action === "reopen") form.to = splitRecipients(form.to).join(", ");
    else {
      const separator = action === "team" ? "; " : ", ";
      const address = recipients[action];
      if (form.to) form.to += separator + address;
      else form.to = parseMailtoUri("mailto:" + encodeURIComponent(address)).to;
    }
  },
  observe: (form) => splitRecipients(form.to),
});

export default test<Action, string[], { composer: typeof composer }>({
  id: "composer-addresses",
  maxSteps: 10,
  hosts: { composer },
  state: () => [],
  choices: () => [
    choice("customer"), choice("team"), choice("assistant"), choice("reopen"), choice("comment"), choice("escaped"),
  ],
  act(w, action) {
    if (action !== "reopen") w.state.push(recipients[action]);
    w.hosts.composer.send(action);
  },
  check(w) {
    expect(w.snapshots.composer, "intact-address-list").toEqual([...w.state]);
  },
});
