import { describe, expect, it } from "vitest";
import { normalizeServerUrl, parseMailtoUri } from "@/platform/types";
import { createWebPlatformBridge } from "@/platform/web";

describe("platform URL normalization and mailto parsing", () => {
  it("normalizes production and local Frappe server URLs and blocks remote cleartext HTTP", () => {
    expect(normalizeServerUrl("erp.example.com")).toBe("https://erp.example.com");
    expect(normalizeServerUrl("https://erp.example.com/mailclient/")).toBe("https://erp.example.com");
    expect(normalizeServerUrl("http://erp.example.com")).toBe("");
    expect(normalizeServerUrl("mailclient.localhost:18000/mailclient")).toBe("http://mailclient.localhost:18000");
    expect(normalizeServerUrl("http://127.0.0.1:8000/app")).toBe("http://127.0.0.1:8000");
    expect(normalizeServerUrl("ftp://example.com")).toBe("");
    expect(normalizeServerUrl("   ")).toBe("");
  });

  it("parses mailto URIs safely even when percent-encoding is malformed", () => {
    expect(parseMailtoUri("mailto:alice@acme.example?subject=Renewal&body=Hi%20Alice")).toEqual({
      to: "alice@acme.example",
      subject: "Renewal",
      body: "Hi Alice",
    });
    expect(parseMailtoUri("mailto:bob@acme.example")).toEqual({
      to: "bob@acme.example",
      subject: "",
      body: "",
    });
    expect(parseMailtoUri("mailto:%E0%A4%A@acme.example")).toEqual({
      to: "%E0%A4%A@acme.example",
      subject: "",
      body: "",
    });
  });

  it("keeps web bridge base URL empty and resolves relative paths unchanged", () => {
    const web = createWebPlatformBridge();
    expect(web.kind).toBe("web");
    expect(web.isNativeMac).toBe(false);
    expect(web.getBaseUrl()).toBe("");
    expect(web.resolveUrl("/app/todo/TD-001")).toBe("/app/todo/TD-001");
  });

  it("keeps plus tags and combines explicit To headers in mailto links", () => {
    expect(parseMailtoUri(
      "mailto:a+b@example.org?To=ops+urgent@example.org&to=c%2Bd@example.org&Subject=C%2B%2B%20update&BODY=1+2%3D3",
    )).toEqual({
      to: "a+b@example.org, ops+urgent@example.org, c+d@example.org",
      subject: "C++ update",
      body: "1+2=3",
    });
  });
});
