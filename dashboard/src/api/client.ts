/** Typed fetchers for every API gateway endpoint. */

export interface Point {
  t: string;
  v: number;
}

export interface Readings {
  channels: Record<string, Point[]>;
  bucket_seconds: number;
}

export interface CurrentState {
  timestamp: string;
  state_vector: Record<string, number | null>;
  turf_health_score: number;
  stress_flags: string[];
}

export interface PolicyAction {
  time: string;
  action: string;
  duration_seconds: number | null;
  reasoning: string;
  policy_type: string;
}

export type DataSource = "simulated" | "live";

export interface Status {
  data_source: DataSource;
  mqtt: { ok: boolean };
  db: { ok: boolean; last_reading_at: string | null; last_reading_age_seconds: number | null };
  ingestion: { ok: boolean; detail: Record<string, unknown> | null };
  state: { ok: boolean };
}

async function getJson<T>(url: string): Promise<T> {
  const resp = await fetch(url);
  if (!resp.ok) throw new Error(`${url} -> ${resp.status}`);
  return resp.json() as Promise<T>;
}

export const getReadings = (hours = 2) => getJson<Readings>(`/api/readings?hours=${hours}`);
export const getCurrentState = () => getJson<CurrentState>("/api/state/current");
export const getActions = (limit = 50) =>
  getJson<{ actions: PolicyAction[] }>(`/api/actions?limit=${limit}`);
export const getStatus = () => getJson<Status>("/api/status");
export const getSource = () => getJson<{ source: DataSource }>("/api/source");

export async function setSource(source: DataSource): Promise<{ source: DataSource }> {
  const resp = await fetch("/api/source", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source }),
  });
  if (!resp.ok) throw new Error(`/api/source -> ${resp.status}`);
  return resp.json();
}
