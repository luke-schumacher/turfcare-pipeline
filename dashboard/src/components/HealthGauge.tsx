/** turf_health_score in [0,1] as a blueprint-style segmented bar gauge. */
export default function HealthGauge({ score }: { score: number | null }) {
  const tone = score === null ? "steel" : score >= 0.6 ? "ok" : score >= 0.35 ? "warn" : "bad";
  const toneClass = { ok: "bg-ok", warn: "bg-warn", bad: "bg-bad", steel: "bg-steel" }[tone];

  return (
    <div className="panel">
      <div className="panel-head">
        <h2>Turf Health</h2>
        <span className="text-steel text-[11px]">heuristic score — not the reward</span>
      </div>
      <div className="p-4">
        <div className="font-disp font-extrabold text-5xl leading-none mb-3">
          {score === null ? "—" : score.toFixed(2)}
        </div>
        <div className="h-5 border-2 border-ink flex">
          {Array.from({ length: 20 }, (_, i) => (
            <div
              key={i}
              className={`flex-1 border-r border-ink/20 last:border-r-0 ${
                score !== null && i / 20 < score ? toneClass : "bg-transparent"
              }`}
            />
          ))}
        </div>
        <div className="flex justify-between text-[10px] text-steel mt-1">
          <span>0.0</span>
          <span>0.35</span>
          <span>0.6</span>
          <span>1.0</span>
        </div>
      </div>
    </div>
  );
}
