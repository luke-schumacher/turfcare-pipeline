import { describe, expect, it } from "vitest";
import { CHANNELS, featureKey } from "./channels";

describe("channel registry", () => {
  it("covers the six pipeline sensors", () => {
    expect(CHANNELS.map((c) => c.id)).toEqual([
      "soil_moisture",
      "soil_temp",
      "soil_ph",
      "ambient_temp",
      "ambient_humidity",
      "light",
    ]);
  });

  it("every channel is fully specified", () => {
    for (const c of CHANNELS) {
      expect(c.label.length).toBeGreaterThan(0);
      expect(c.unit.length).toBeGreaterThan(0);
      expect(c.color).toMatch(/^#[0-9a-f]{6}$/i);
      expect(c.range[0]).toBeLessThan(c.range[1]);
      expect(featureKey(c.id).length).toBeGreaterThan(0);
    }
  });
});
