import {
  Line,
  LineChart,
  ReferenceArea,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { Channel } from "../config/channels";
import type { Point } from "../api/client";

export default function SensorChart({
  channel,
  points,
  current,
}: {
  channel: Channel;
  points: Point[];
  current: number | null;
}) {
  const data = points.map((p) => ({ ...p, ts: new Date(p.t).getTime() }));
  return (
    <div className="panel">
      <div className="panel-head">
        <h2>{channel.label}</h2>
        <span className="font-disp font-bold text-lg" style={{ color: channel.color }}>
          {current === null ? "—" : `${current.toLocaleString()} ${channel.unit}`}
        </span>
      </div>
      <div className="h-36 p-1">
        <ResponsiveContainer>
          <LineChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: -16 }}>
            <ReferenceArea
              y1={channel.range[0]}
              y2={channel.range[1]}
              fill={channel.color}
              fillOpacity={0.07}
              stroke="none"
            />
            <XAxis
              dataKey="ts"
              type="number"
              domain={["dataMin", "dataMax"]}
              tickFormatter={(ts: number) =>
                new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
              }
              tick={{ fontSize: 10, fontFamily: "var(--font-mono)" }}
              stroke="#5d6571"
            />
            <YAxis
              tick={{ fontSize: 10, fontFamily: "var(--font-mono)" }}
              stroke="#5d6571"
              domain={["auto", "auto"]}
            />
            <Tooltip
              labelFormatter={(ts) => new Date(ts as number).toLocaleTimeString()}
              formatter={(v) => [`${Number(v).toFixed(2)} ${channel.unit}`, channel.label]}
              contentStyle={{
                fontFamily: "var(--font-mono)",
                fontSize: 11,
                border: "2px solid #16191d",
                borderRadius: 0,
                background: "#fbfaf4",
              }}
            />
            <Line
              type="monotone"
              dataKey="v"
              stroke={channel.color}
              strokeWidth={2}
              dot={false}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
