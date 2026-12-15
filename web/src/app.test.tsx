import { describe, expect, it } from "vitest";
import { query, SiteInfo } from "./api";
import { defaultMode } from "./pages/Setup";
import { nice } from "./pages/Applications";
import { safeLink } from "./ui";

describe("query", () => {
  it("drops empty values and encodes the rest", () => {
    expect(query({ decision: "new,review", q: "", source: undefined, min_score: 70 })).toBe("?decision=new%2Creview&min_score=70");
    expect(query({})).toBe("");
  });
});

describe("safeLink", () => {
  it("only lets web addresses through", () => {
    expect(safeLink("https://www.naukri.com/job-listings-x-1")).toBe("https://www.naukri.com/job-listings-x-1");
    expect(safeLink("javascript:alert(1)")).toBeUndefined();
    expect(safeLink(null)).toBeUndefined();
  });
});

describe("defaultMode", () => {
  const naukri: SiteInfo = { label: "Naukri", note: "", default_mode: "approve", countries: ["india"], mode: null };
  const linkedin: SiteInfo = { label: "LinkedIn", note: "", default_mode: "assisted", countries: [], mode: null };
  it("offers Naukri only to people in India", () => {
    expect(defaultMode(naukri, "India")).toBe("approve");
    expect(defaultMode(naukri, " bharat ")).toBe("approve");
    expect(defaultMode(naukri, "Germany")).toBe("off");
    expect(defaultMode(linkedin, "Germany")).toBe("assisted");
  });
});

describe("nice", () => {
  it("names statuses in plain words", () => {
    expect(nice("apply_failed")).toBe("Not sent");
    expect(nice("interview")).toBe("Interview");
  });
});
