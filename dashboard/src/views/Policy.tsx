import { getActions } from "../api/client";
import { usePoll } from "../api/usePoll";

export default function Policy() {
  const { data, error } = usePoll(() => getActions(50));

  return (
    <div className="panel">
      <div className="panel-head">
        <h2>Policy Log</h2>
        <span className="text-steel text-[11px]">
          (s, a) trajectory — the baseline a future RL agent is compared against
        </span>
      </div>
      <div className="p-3 overflow-x-auto">
        {error && <p className="text-bad mb-2">feed error — showing last known data</p>}
        {!data || data.actions.length === 0 ? (
          <p className="text-steel">no policy actions logged yet</p>
        ) : (
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="font-disp uppercase tracking-wider border-b-2 border-ink">
                <th className="py-1 pr-3">Time (UTC)</th>
                <th className="py-1 pr-3">Action</th>
                <th className="py-1 pr-3">Duration</th>
                <th className="py-1 pr-3">Reasoning</th>
                <th className="py-1">Policy</th>
              </tr>
            </thead>
            <tbody>
              {data.actions.map((a, i) => (
                <tr key={i} className="border-b border-ink/15">
                  <td className="py-1.5 pr-3 whitespace-nowrap">
                    {new Date(a.time).toISOString().slice(0, 19).replace("T", " ")}
                  </td>
                  <td className="py-1.5 pr-3 font-semibold">{a.action}</td>
                  <td className="py-1.5 pr-3">{a.duration_seconds ? `${a.duration_seconds}s` : "—"}</td>
                  <td className="py-1.5 pr-3">{a.reasoning}</td>
                  <td className="py-1.5 text-steel">{a.policy_type}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
