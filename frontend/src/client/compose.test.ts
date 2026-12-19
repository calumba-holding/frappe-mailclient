// @vitest-environment happy-dom
import { describe, expect, it, vi } from "vitest";
import {
  buildForwardBody,
  buildReplyBody,
  composerTitle,
  forwardSubject,
  htmlToText,
  splitRecipients,
  textToHtml,
} from "@/client/compose";
import type { MessageItem } from "@/client/types";

describe("composer text", () => {
  it("escapes typed angle brackets and round-trips through htmlToText", () => {
    const html = textToHtml("From: Ops <ops@x.example>\n\n second & last ");
    expect(html).toBe("<p>From: Ops &lt;ops@x.example&gt;</p><pre> second &amp; last</pre>");
    expect(htmlToText(html)).toBe("From: Ops <ops@x.example>\n second & last");
  });

  it("keeps quoted code indentation and tabs across a draft save and reopen", () => {
    const original = htmlToText("<p>Try:</p><pre>if ok:\n    send()\n\tdone</pre>");
    const body = `Thanks\n${original
      .split("\n")
      .map((line) => `> ${line}`)
      .join("\n")}\n\tsigned`;
    expect(body).toBe("Thanks\n> Try:\n> if ok:\n>     send()\n> \tdone\n\tsigned");
    const saved = textToHtml(body);
    expect(saved).toBe("<p>Thanks</p><p>&gt; Try:</p><p>&gt; if ok:</p><pre>&gt;     send()\n&gt; \tdone\n\tsigned</pre>");
    expect(htmlToText(saved)).toBe(body);
    expect(htmlToText(textToHtml(htmlToText(saved)))).toBe(body);
  });

  it("keeps prose with double spaces as wrapping paragraphs, quoted or not", () => {
    expect(textToHtml("Hello.  Here is the PO.\n> Thanks.  Ops")).toBe(
      "<p>Hello. &nbsp;Here is the PO.</p><p>&gt; Thanks. &nbsp;Ops</p>",
    );
  });

  it("reopens a saved paragraph with its space runs exactly", () => {
    const body = "Part    Qty\nPallet   4\n> Thanks.  Ops";
    const saved = textToHtml(body);
    expect(saved).toBe("<p>Part &nbsp;&nbsp;&nbsp;Qty</p><p>Pallet &nbsp;&nbsp;4</p><p>&gt; Thanks. &nbsp;Ops</p>");
    expect(htmlToText(saved)).toBe(body);
    expect(htmlToText(textToHtml(htmlToText(saved)))).toBe(body);
  });

  it("drops stray marker characters instead of turning them into breaks or spaces", () => {
    expect(htmlToText("<p>a\u0001b\u0000c</p><pre>x\u0001 y</pre>")).toBe("abc\nx y");
  });

  it("quotes links in macOS WebViews without URL.canParse", () => {
    const WebViewURL = class extends URL {};
    Object.defineProperty(WebViewURL, "canParse", { value: undefined });
    vi.stubGlobal("URL", WebViewURL);
    try {
      const html = '<a href="https://example.org">Site</a> <a href="http://[">broken</a>';
      expect(htmlToText(html)).toBe("Site <https://example.org> broken");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("keeps safe link targets and table cell boundaries in plain text", () => {
    const html =
      '<p>See <a href="https://portal.example/po/48000">the PO</a> or ' +
      '<a href="mailto:ops@x.example">ops@x.example</a>, not <a href="javascript:alert(1)">this</a>.</p>' +
      "<table><tr><th>Item</th><th></th><th>Qty</th></tr>" +
      "<tr><td><p>Pallet</p><p>EUR</p></td><td></td><td>4</td></tr><tr><td></td><td></td></tr></table>" +
      "<pre>if ok:\n    send()\n\tdone</pre>" +
      "<p>Thanks<br><br>Ops</p>";
    expect(htmlToText(html)).toBe(
      "See the PO <https://portal.example/po/48000> or ops@x.example, not this.\n" +
        "Item | | Qty\nPallet EUR | | 4\nif ok:\n    send()\n\tdone\nThanks\n\nOps",
    );
  });

  it("prefixes Fwd: once and keeps existing Fwd:/FW:/WG: prefixes", () => {
    expect(forwardSubject("Quarterly PO")).toBe("Fwd: Quarterly PO");
    expect(forwardSubject("Fwd: Quarterly PO")).toBe("Fwd: Quarterly PO");
    expect(forwardSubject("FW: Quarterly PO")).toBe("FW: Quarterly PO");
    expect(forwardSubject("WG: Angebot")).toBe("WG: Angebot");
    expect(forwardSubject("Re: Quarterly PO")).toBe("Fwd: Re: Quarterly PO");
  });

  it("builds the forwarded header and plain-text original body", () => {
    const msg: MessageItem = {
      name: "COMM-1",
      subject: "Quarterly PO",
      sender: "ops@nordwerk.example",
      sender_full_name: "Nordwerk Ops",
      recipients: "alice@acme.example",
      cc: "",
      sent_or_received: "Received",
      communication_date: "2026-12-01 10:00:00.153135",
      message_id: "m1",
      body_html: "<p>Hello &amp; welcome</p><p>Line<br>two</p>",
      has_attachment: false,
    };
    const body = buildForwardBody(msg);
    expect(body).toContain("---------- Forwarded message ---------");
    expect(body).toContain("From: Nordwerk Ops <ops@nordwerk.example>");
    expect(body).toContain("Date: 2026-12-01 10:00:00\n");
    expect(body).toContain("Subject: Quarterly PO");
    expect(body).toContain("To: alice@acme.example");
    expect(body).not.toContain("Cc:");
    expect(body).toContain("Hello & welcome\nLine\ntwo");
    expect(textToHtml(body)).toContain("<p>From: Nordwerk Ops &lt;ops@nordwerk.example&gt;</p>");
  });

  it("quotes the original under an attribution line and keeps it escaped", () => {
    const msg: MessageItem = {
      name: "COMM-2",
      subject: "Pickup",
      sender: "ops@nordwerk.example",
      sender_full_name: "Nordwerk Ops",
      recipients: "alice@acme.example",
      cc: "",
      sent_or_received: "Received",
      communication_date: "2026-12-01 10:00:00.153135",
      message_id: "m2",
      body_html: "<p>Dock B &lt;script&gt;alert(1)&lt;/script&gt;</p><p></p><p>Line<br>two</p>",
      has_attachment: false,
    };
    const body = buildReplyBody(msg);
    expect(body).toBe(
      "\n\nOn 2026-12-01 10:00:00, Nordwerk Ops <ops@nordwerk.example> wrote:\n" +
        "> Dock B <script>alert(1)</script>\n>\n> Line\n> two",
    );
    const html = textToHtml(`Thanks!${body}`);
    expect(html.startsWith("<p>Thanks!</p><p>On 2026-12-01 10:00:00, Nordwerk Ops &lt;ops@")).toBe(true);
    expect(html).toContain("<p>&gt; Dock B &lt;script&gt;alert(1)&lt;/script&gt;</p>");
    expect(html).not.toContain("<script>");
    expect(buildReplyBody({ ...msg, sender_full_name: "" })).toContain(
      "On 2026-12-01 10:00:00, ops@nordwerk.example wrote:",
    );
  });

  it("titles the composer by mode", () => {
    expect(composerTitle({ to: "", subject: "", body: "" }, false)).toBe("New message");
    expect(composerTitle({ to: "", subject: "", body: "", forward: true }, false)).toBe("Forward");
    expect(composerTitle(null, false)).toBe("Reply");
    expect(composerTitle(null, true)).toBe("Review agent draft");
  });

  it("splits recipients on comma and semicolon", () => {
    expect(splitRecipients("a@x.example; b@y.example, c@z.example;")).toEqual([
      "a@x.example",
      "b@y.example",
      "c@z.example",
    ]);
  });

  it("keeps quoted names, escaped quotes and mailbox comments together", () => {
    const addresses = [
      '"Meyer, Mia" <mia@example.org>',
      String.raw`"Service \"West\"; EU" <team@example.org>`,
      "info@example.org (Sales (East, West); Team)",
    ];
    expect(splitRecipients(addresses.join("; "))).toEqual(addresses);
    expect(splitRecipients(addresses.join(", "))).toEqual(addresses);
  });
});
