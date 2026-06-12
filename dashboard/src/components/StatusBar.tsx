import type { Status } from "../api/client";

/** Feed older than this is considered stale (3x the 10 s demo sample rate). */
const STALE_AFTER_SECONDS = 30;

export default function StatusBar({ status, error }: { status: Status | null; error: string | null }) {
  const age = status?.db.last_reading_age_seconds ?? null;
  const stale = error !== null || age === null || age > STALE_AFTER_SECONDS;
  const live = status?.data_source === "live";

  if (!stale) {
    return (
      <span className="stamp border-ok text-ok">
        LIVE ● {age !== null ? `${Math.round(age)}s` : ""}
      </span>
    );
  }
  // In live-hardware mode a quiet feed is an expectation gap, not an error.
  if (live) {
    return <span className="stamp border-warn text-warn">NO HARDWARE DATA</span>;
  }
  return <span className="stamp border-bad text-bad">STALE</span>;
}
