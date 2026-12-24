import { describe, expect, it } from "vitest";

import { listingScopeFromHash, publicViewFromHash } from "./routes";

describe("Listing deep link scope", () => {
  it("accepts only the exact mine scope on the Listings route", () => {
    expect(listingScopeFromHash("#/listings?scope=mine")).toBe("mine");
    expect(listingScopeFromHash("#/listings?scope=marketplace")).toBe("marketplace");
    expect(listingScopeFromHash("#/listings?scope=mine-other")).toBe("marketplace");
    expect(listingScopeFromHash("#/jobs?scope=mine")).toBe("marketplace");
  });
});

describe("Signed-out view", () => {
  it.each([
    ["", false, "home"],
    ["#/", false, "home"],
    ["#/home", false, "home"],
    ["#/login", false, "login"],
    ["#/explorer", false, "explorer"],
    ["#/jobs/33333333-3333-4333-8333-333333333351", false, "login"],
    ["#/listings?scope=mine", false, "login"],
    ["", true, "login"],
    ["#/explorer", true, "explorer"],
  ] as const)("resolves %s (ended session: %s) to %s", (hash, hasNotice, expected) => {
    expect(publicViewFromHash(hash, hasNotice)).toBe(expected);
  });
});
