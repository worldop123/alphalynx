import { describe, expect, it } from "vitest";
import { BRAND_TOKENS, ConnectionStatusPill, SimulationBadge, StatCard } from "../src/index";

describe("@alphalynx/ui exports and tokens", () => {
  it("matches PROJECT_SPEC brand colors and exports components", () => {
    expect(BRAND_TOKENS.colors.cyan).toBe("#00E5FF");
    expect(BRAND_TOKENS.colors.purple).toBe("#7C3AED");
    expect(BRAND_TOKENS.colors.background).toBe("#0A0B0F");
    expect(BRAND_TOKENS.colors.profit).toBe("#16C784");
    expect(BRAND_TOKENS.colors.loss).toBe("#EA3943");
    expect(typeof SimulationBadge).toBe("function");
    expect(typeof ConnectionStatusPill).toBe("function");
    expect(typeof StatCard).toBe("function");
  });
});
