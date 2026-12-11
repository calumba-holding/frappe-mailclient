// @vitest-environment happy-dom
import { describe, expect, it } from "vitest";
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
    const html = textToHtml("From: Ops <ops@x.example>\n\n  second & last ");
    expect(html).toBe("<p>From: Ops &lt;ops@x.example&gt;</p><p>second &amp; last</p>");
    expect(htmlToText(html)).toBe("From: Ops <ops@x.example>\nsecond & last");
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
});
