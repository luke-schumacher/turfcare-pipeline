import { useState } from "react";
import { setSource, type DataSource } from "../api/client";

/**
 * The data-source mode stamp + toggle. Deliberately minimal: today the mode
 * is a labeled expectation (real sensors publish to the same MQTT topics).
 * Future real-hardware logic hooks in behind the same /api/source contract.
 */
export default function SourceSwitch({
  source,
  onChanged,
}: {
  source: DataSource;
  onChanged: (s: DataSource) => void;
}) {
  const [busy, setBusy] = useState(false);

  const flip = async () => {
    const next: DataSource = source === "simulated" ? "live" : "simulated";
    setBusy(true);
    try {
      const out = await setSource(next);
      onChanged(out.source);
    } finally {
      setBusy(false);
    }
  };

  return (
    <button
      onClick={flip}
      disabled={busy}
      title="Toggle expected data source (simulated demo vs live hardware)"
      className={`stamp cursor-pointer disabled:opacity-50 ${
        source === "simulated" ? "border-accent text-accent" : "border-blue text-blue"
      }`}
    >
      {source === "simulated" ? "SYNTHETIC DATA" : "LIVE HARDWARE"} ⇄
    </button>
  );
}
