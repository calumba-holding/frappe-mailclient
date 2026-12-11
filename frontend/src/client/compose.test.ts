// @vitest-environment happy-dom
import { describe, expect, it } from "vitest";
import { htmlToText, splitRecipients, textToHtml } from "@/client/compose";

describe("composer text", () => {
  it("escapes typed angle brackets and round-trips through htmlToText", () => {
    const html = textToHtml("From: Ops <ops@x.example>\n\n  second & last ");
    expect(html).toBe("<p>From: Ops &lt;ops@x.example&gt;</p><p>second &amp; last</p>");
    expect(htmlToText(html)).toBe("From: Ops <ops@x.example>\nsecond & last");
  });

  it("splits recipients on comma and semicolon", () => {
    expect(splitRecipients("a@x.example; b@y.example, c@z.example;")).toEqual([
      "a@x.example",
      "b@y.example",
      "c@z.example",
    ]);
  });
});
