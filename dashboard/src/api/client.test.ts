import { describe, expect, it, vi, afterEach } from "vitest";
import { getReadings, setSource } from "./client";

afterEach(() => vi.unstubAllGlobals());

function mockFetch(body: unknown, ok = true) {
  return vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({ ok, status: ok ? 200 : 503, json: async () => body })),
  );
}

describe("api client", () => {
  it("getReadings hits /api/readings with hours", async () => {
    mockFetch({ channels: {}, bucket_seconds: 24 });
    await getReadings(2);
    expect(fetch).toHaveBeenCalledWith("/api/readings?hours=2");
  });

  it("setSource POSTs the mode", async () => {
    mockFetch({ source: "live" });
    const out = await setSource("live");
    expect(out.source).toBe("live");
    expect(fetch).toHaveBeenCalledWith("/api/source", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source: "live" }),
    });
  });

  it("throws on non-ok responses", async () => {
    mockFetch({ detail: "db down" }, false);
    await expect(getReadings()).rejects.toThrow("503");
  });
});
