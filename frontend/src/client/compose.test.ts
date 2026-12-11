import { describe, expect, it } from "vitest";
import { splitRecipients } from "@/client/compose";

describe("composer text", () => {
  it("splits recipients on comma and semicolon", () => {
    expect(splitRecipients("a@x.example; b@y.example, c@z.example;")).toEqual([
      "a@x.example",
      "b@y.example",
      "c@z.example",
    ]);
  });
});
