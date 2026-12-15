import { describe, expect, it } from "vitest";
import { GET } from "../src/app/api/health/route";

describe("admin /api/health", () => {
  it("returns unified healthy response", async () => {
    const res = GET();
    const json = (await res.json()) as { code: number; message: string; data: { status: string } };
    expect(res.status).toBe(200);
    expect(json.code).toBe(0);
    expect(json.data.status).toBe("healthy");
  });
});
