import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { parseMailtoUri } from "@/platform/types";
import { splitRecipients } from "./compose";

const headers = {
  tag: "to=ops+urgent@example.org",
  copy: "To=info%2Bcopy@example.org",
  subject: "Subject=C%2B%2B%20update",
  body: "body=1+2%3D3",
};
type Action = keyof typeof headers;

const link = host({
  open: () => ({ fields: new Set<Action>() }),
  act({ fields }, action: Action) { fields.add(action); },
  observe({ fields }) {
    const query = [...fields].map((key) => headers[key]).join("&");
    const { to, subject, body } = parseMailtoUri("mailto:sales@example.org?" + query);
    return { recipients: splitRecipients(to), subject, body, fields: [...fields] };
  },
});

export default test<Action, undefined, { link: typeof link }>({
  id: "composer-mailto",
  maxSteps: 10,
  hosts: { link },
  choices: () => [choice("tag"), choice("copy"), choice("subject"), choice("body")],
  act(w, action) { w.hosts.link.send(action); },
  check({ snapshots }) {
    const { recipients, subject, body, fields } = snapshots.link;
    expect(recipients[0], "keep-path-address").toEqual("sales@example.org");
    if (fields.includes("tag")) expect(recipients.includes("ops+urgent@example.org"), "literal-plus").toEqual(true);
    if (fields.includes("copy")) expect(recipients.includes("info+copy@example.org"), "additional-to").toEqual(true);
    if (fields.includes("subject")) expect(subject, "subject-header").toEqual("C++ update");
    if (fields.includes("body")) expect(body, "body-plus").toEqual("1+2=3");
  },
});
