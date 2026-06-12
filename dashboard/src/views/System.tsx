import type { Status } from "../api/client";

function Check({ ok, label, detail }: { ok: boolean; label: string; detail?: string }) {
  return (
    <p>
      <span className={ok ? "text-ok" : "text-bad"}>{ok ? "●" : "✕"}</span>{" "}
      <span className="font-semibold">{label}</span>
      {detail ? <span className="text-steel"> — {detail}</span> : null}
    </p>
  );
}

const ARCHITECTURE = String.raw`
 simulator --> mosquitto --> ingestion --> timescaledb <-- state <-- policy
     ^                                          ^                     |
     |          (irrigation cmd via MQTT)       |                     |
     +------------------------------------- api gateway <------------+
                                                ^
                                            dashboard (you are here)
`;

export default function System({ status }: { status: Status | null }) {
  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <div className="panel">
        <div className="panel-head">
          <h2>Component Status</h2>
          <span className="text-steel text-[11px]">via /api/status</span>
        </div>
        <div className="p-4 space-y-2">
          {status === null ? (
            <p className="text-steel">status unavailable</p>
          ) : (
            <>
              <Check ok={status.mqtt.ok} label="MQTT broker" />
              <Check
                ok={status.db.ok}
                label="TimescaleDB"
                detail={
                  status.db.last_reading_age_seconds !== null
                    ? `last reading ${Math.round(status.db.last_reading_age_seconds)}s ago`
                    : "no readings"
                }
              />
              <Check
                ok={status.ingestion.ok}
                label="Ingestion"
                detail={
                  status.ingestion.detail
                    ? `${status.ingestion.detail["messages_ingested"]} ingested, ${status.ingestion.detail["anomalies_flagged"]} anomalies`
                    : undefined
                }
              />
              <Check ok={status.state.ok} label="State service" />
              <p className="pt-2 border-t border-ink/15">
                <span className="font-semibold">Data source:</span>{" "}
                <span className={status.data_source === "simulated" ? "text-accent" : "text-blue"}>
                  {status.data_source === "simulated" ? "SYNTHETIC (demo simulator)" : "LIVE HARDWARE expected"}
                </span>
              </p>
            </>
          )}
        </div>
      </div>

      <div className="panel">
        <div className="panel-head">
          <h2>Architecture</h2>
          <span className="text-steel text-[11px]">data flow</span>
        </div>
        <pre className="p-4 text-[11px] leading-relaxed overflow-x-auto">{ARCHITECTURE}</pre>
      </div>

      <div className="panel lg:col-span-2">
        <div className="panel-head">
          <h2>MDP Formulation</h2>
          <span className="text-steel text-[11px]">following VentAI (Peine et al., npj Digit. Med. 2021)</span>
        </div>
        <div className="p-4 overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="font-disp uppercase tracking-wider border-b-2 border-ink">
                <th className="py-1 pr-3">MDP element</th>
                <th className="py-1 pr-3">VentAI (ICU)</th>
                <th className="py-1">TurfCare (this system)</th>
              </tr>
            </thead>
            <tbody>
              <tr className="border-b border-ink/15">
                <td className="py-1.5 pr-3 font-semibold">State S</td>
                <td className="py-1.5 pr-3">44 vitals/labs, 4 h steps</td>
                <td className="py-1.5">~8 sensor channels + trends (/api/state/current)</td>
              </tr>
              <tr className="border-b border-ink/15">
                <td className="py-1.5 pr-3 font-semibold">Actions A</td>
                <td className="py-1.5 pr-3">PEEP / FiO₂ / Vt settings</td>
                <td className="py-1.5">no_action · irrigate_short · irrigate_long · alert_fertilize</td>
              </tr>
              <tr className="border-b border-ink/15">
                <td className="py-1.5 pr-3 font-semibold">Reward R</td>
                <td className="py-1.5 pr-3">mortality-based return</td>
                <td className="py-1.5">TBD (future work) — will build on the turf health score</td>
              </tr>
              <tr>
                <td className="py-1.5 pr-3 font-semibold">Baseline policy</td>
                <td className="py-1.5 pr-3">attending clinician</td>
                <td className="py-1.5">rule-based threshold policy (policy/)</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
