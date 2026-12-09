import { describe, expect, it } from "vitest";
import { normalizeServerUrl, parseMailtoUri } from "@/platform/types";
import { createWebPlatformBridge } from "@/platform/web";

describe("platform URL normalization and mailto parsing", () => {
  it("normalizes production and local Frappe server URLs", () => {
    expect(normalizeServerUrl("erp.cyberheld.at")).toBe("https://erp.cyberheld.at");
    expect(normalizeServerUrl("https://erp.cyberheld.at/mailclient/")).toBe("https://erp.cyberheld.at");
    expect(normalizeServerUrl("mailclient.localhost:18000/mailclient")).toBe("http://mailclient.localhost:18000");
    expect(normalizeServerUrl("http://127.0.0.1:8000/app")).toBe("http://127.0.0.1:8000");
    expect(normalizeServerUrl("ftp://example.com")).toBe("");
    expect(normalizeServerUrl("   ")).toBe("");
  });

  it("parses mailto URIs with recipients, subject, and body", () => {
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
  });

  it("keeps web bridge base URL empty and resolves relative paths unchanged", () => {
    const web = createWebPlatformBridge();
    expect(web.kind).toBe("web");
    expect(web.isNativeMac).toBe(false);
    expect(web.getBaseUrl()).toBe("");
    expect(web.resolveUrl("/app/todo/TD-001")).toBe("/app/todo/TD-001");
  });
});
