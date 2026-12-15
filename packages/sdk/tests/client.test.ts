import { describe, expect, it } from "vitest";
import { AlphaLynxApiClient, AlphaLynxSdkError } from "../src/client";

describe("AlphaLynxApiClient", () => {
  it("parses unified response envelope and forwards X-Trace-ID", async () => {
    const capturedHeaders: Record<string, string> = {};
    const mockFetch: typeof fetch = (_input, init) => {
      Object.assign(capturedHeaders, init?.headers);
      return Promise.resolve(
        new Response(
          JSON.stringify({
            code: 0,
            message: "ok",
            data: {
              status: "healthy",
              service: "alphalynx-api",
              env: "development",
              timestamp: "2026-12-13T00:00:00Z",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      );
    };

    const client = new AlphaLynxApiClient({
      baseUrl: "http://localhost:8000",
      fetchImpl: mockFetch,
    });
    const res = await client.getHealth("trace-sdk-001");
    expect(res.code).toBe(0);
    expect(res.data.status).toBe("healthy");
    expect(capturedHeaders["X-Trace-ID"]).toBe("trace-sdk-001");
  });

  it("throws AlphaLynxSdkError when business code is non-zero", async () => {
    const mockFetch: typeof fetch = () =>
      Promise.resolve(
        new Response(JSON.stringify({ code: 40001, message: "risk rejected", data: null }), {
          status: 400,
          headers: { "Content-Type": "application/json" },
        })
      );

    const client = new AlphaLynxApiClient({
      baseUrl: "http://localhost:8000",
      fetchImpl: mockFetch,
    });
    await expect(client.getHealth()).rejects.toBeInstanceOf(AlphaLynxSdkError);
  });
});
