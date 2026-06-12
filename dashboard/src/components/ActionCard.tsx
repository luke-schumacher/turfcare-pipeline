import type { PolicyAction } from "../api/client";

const ACTION_TONE: Record<string, string> = {
  no_action: "text-steel",
  irrigate_short: "text-blue",
  irrigate_long: "text-blue",
  alert_fertilize: "text-accent",
};

export default function ActionCard({ action }: { action: PolicyAction | null }) {
  return (
    <div className="panel">
      <div className="panel-head">
        <h2>Last Policy Action</h2>
        <span className="text-steel text-[11px]">{action?.policy_type ?? ""}</span>
      </div>
      <div className="p-4">
        {action === null ? (
          <p className="text-steel">no actions logged yet</p>
        ) : (
          <>
            <p className={`font-disp font-bold uppercase text-2xl tracking-wider ${ACTION_TONE[action.action] ?? "text-ink"}`}>
              {action.action.replaceAll("_", " ")}
              {action.duration_seconds ? (
                <span className="text-steel text-base ml-2">{action.duration_seconds}s</span>
              ) : null}
            </p>
            <p className="mt-2 text-xs">{action.reasoning}</p>
            <p className="mt-2 text-[11px] text-steel">
              decided {new Date(action.time).toLocaleTimeString()}
            </p>
          </>
        )}
      </div>
    </div>
  );
}
