import { FLAG_DESCRIPTIONS } from "../config/channels";

export default function StressFlags({ flags }: { flags: string[] | null }) {
  return (
    <div className="panel">
      <div className="panel-head">
        <h2>Stress Flags</h2>
        <span className="text-steel text-[11px]">rule-triggered</span>
      </div>
      <div className="p-4 space-y-2">
        {flags === null ? (
          <p className="text-steel">no state data</p>
        ) : flags.length === 0 ? (
          <p className="text-ok font-semibold">● NO STRESS CONDITIONS</p>
        ) : (
          flags.map((flag) => {
            const meta = FLAG_DESCRIPTIONS[flag] ?? { severity: "warn" as const, text: flag };
            return (
              <p key={flag} className={meta.severity === "bad" ? "text-bad" : "text-warn"}>
                ▲ <span className="font-semibold">{flag}</span> — {meta.text}
              </p>
            );
          })
        )}
      </div>
    </div>
  );
}
