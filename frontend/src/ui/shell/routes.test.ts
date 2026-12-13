import { describe, expect, it } from "vitest";

import { listingScopeFromHash } from "./routes";

describe("Listing deep link scope", () => {
  it("accepts only the exact mine scope on the Listings route", () => {
    expect(listingScopeFromHash("#/listings?scope=mine")).toBe("mine");
    expect(listingScopeFromHash("#/listings?scope=marketplace")).toBe("marketplace");
    expect(listingScopeFromHash("#/listings?scope=mine-other")).toBe("marketplace");
    expect(listingScopeFromHash("#/jobs?scope=mine")).toBe("marketplace");
  });
});
