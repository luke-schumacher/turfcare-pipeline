/**
 * THE sensor channel registry. Every chart, tile, and type derives from this
 * list — adding a sensor channel to the whole dashboard is one entry here
 * (mirrors SENSOR_TO_FEATURE in state/main.py).
 */
export interface Channel {
  /** sensor_id as published on MQTT / stored in sensor_readings */
  id: string;
  label: string;
  unit: string;
  /** line color in charts */
  color: string;
  /** plausible operating range, drawn as a band behind the chart */
  range: [number, number];
  /** key of this channel in the state service's state_vector */
  feature: string;
}

export const CHANNELS: Channel[] = [
  { id: "soil_moisture", label: "Soil Moisture", unit: "%", color: "#24559f", range: [30, 60], feature: "soil_moisture_pct" },
  { id: "soil_temp", label: "Soil Temperature", unit: "°C", color: "#c0321c", range: [15, 28], feature: "soil_temp_c" },
  { id: "soil_ph", label: "Soil pH", unit: "pH", color: "#7b4ea3", range: [6.0, 7.0], feature: "soil_ph" },
  { id: "ambient_temp", label: "Ambient Temperature", unit: "°C", color: "#e8500a", range: [18, 32], feature: "ambient_temp_c" },
  { id: "ambient_humidity", label: "Ambient Humidity", unit: "%", color: "#1d7a3e", range: [40, 75], feature: "ambient_humidity_pct" },
  { id: "light", label: "Light Intensity", unit: "lux", color: "#a96a00", range: [5000, 25000], feature: "light_lux" },
];

export function featureKey(id: string): string {
  return CHANNELS.find((c) => c.id === id)?.feature ?? "";
}

/** Stress flag id -> severity + human description (from the state service rules). */
export const FLAG_DESCRIPTIONS: Record<string, { severity: "bad" | "warn"; text: string }> = {
  moisture_below_30: { severity: "bad", text: "Soil moisture below 30 %" },
  moisture_declining: { severity: "warn", text: "Soil moisture declining" },
  temp_above_28: { severity: "bad", text: "Soil temperature above 28 °C" },
  ph_out_of_range: { severity: "warn", text: "Soil pH outside 6.0–7.0" },
  humidity_low: { severity: "warn", text: "Ambient humidity low" },
};
