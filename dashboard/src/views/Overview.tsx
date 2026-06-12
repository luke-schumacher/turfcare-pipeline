import { getActions, getCurrentState, getReadings } from "../api/client";
import { usePoll } from "../api/usePoll";
import { CHANNELS } from "../config/channels";
import ActionCard from "../components/ActionCard";
import CameraPanel from "../components/CameraPanel";
import HealthGauge from "../components/HealthGauge";
import SensorChart from "../components/SensorChart";
import StressFlags from "../components/StressFlags";

export default function Overview() {
  const state = usePoll(getCurrentState);
  const readings = usePoll(() => getReadings(2));
  const actions = usePoll(() => getActions(1));

  const vector = state.data?.state_vector ?? null;

  return (
    <div className="grid gap-5">
      <div className="grid gap-5 md:grid-cols-3">
        <HealthGauge score={state.data?.turf_health_score ?? null} />
        <StressFlags flags={state.data?.stress_flags ?? null} />
        <ActionCard action={actions.data?.actions[0] ?? null} />
      </div>

      <div className="grid gap-5 sm:grid-cols-2 xl:grid-cols-3">
        {CHANNELS.map((channel) => (
          <SensorChart
            key={channel.id}
            channel={channel}
            points={readings.data?.channels[channel.id] ?? []}
            current={(vector?.[channel.feature] as number | null) ?? null}
          />
        ))}
      </div>

      <div className="grid gap-5 md:grid-cols-3">
        <CameraPanel tick={readings.lastUpdated} />
        <div className="panel md:col-span-2">
          <div className="panel-head">
            <h2>Observation s_t</h2>
            <span className="text-steel text-[11px]">
              what a future RL agent will see · {state.data?.timestamp ?? "—"}
            </span>
          </div>
          <pre className="p-4 text-[11px] overflow-x-auto">
            {state.data ? JSON.stringify(state.data, null, 2) : "no state data"}
          </pre>
        </div>
      </div>
    </div>
  );
}
