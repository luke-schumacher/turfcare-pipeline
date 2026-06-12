import { useEffect, useRef, useState } from "react";

export const POLL_INTERVAL_MS = 5000;

export interface Polled<T> {
  data: T | null;
  /** non-null while the most recent fetch failed (last good data is kept) */
  error: string | null;
  /** epoch ms of the last successful fetch */
  lastUpdated: number | null;
}

/** Poll `fetcher` every `intervalMs`, keeping stale data through failures. */
export function usePoll<T>(fetcher: () => Promise<T>, intervalMs = POLL_INTERVAL_MS): Polled<T> {
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const [state, setState] = useState<Polled<T>>({ data: null, error: null, lastUpdated: null });

  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        const data = await fetcherRef.current();
        if (alive) setState({ data, error: null, lastUpdated: Date.now() });
      } catch (err) {
        if (alive) setState((prev) => ({ ...prev, error: String(err) }));
      }
    };
    tick();
    const id = setInterval(tick, intervalMs);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [intervalMs]);

  return state;
}
