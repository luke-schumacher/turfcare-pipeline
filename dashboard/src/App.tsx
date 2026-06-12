import { useState } from "react";
import { getStatus, type DataSource } from "./api/client";
import { usePoll } from "./api/usePoll";
import SourceSwitch from "./components/SourceSwitch";
import StatusBar from "./components/StatusBar";
import Overview from "./views/Overview";
import Policy from "./views/Policy";
import System from "./views/System";

const TABS = ["Overview", "Policy Log", "System"] as const;
export type Tab = (typeof TABS)[number];

export default function App() {
  const [tab, setTab] = useState<Tab>("Overview");
  const status = usePoll(getStatus);
  // Optimistic local copy so the switch flips instantly; the status poll
  // reconciles it within one cycle.
  const [sourceOverride, setSourceOverride] = useState<DataSource | null>(null);
  const source = sourceOverride ?? status.data?.data_source ?? "simulated";
  const statusWithSource = status.data ? { ...status.data, data_source: source } : null;

  return (
    <div className="px-4 py-6 sm:px-8 max-w-[1600px] mx-auto">
      <header className="flex flex-wrap items-end justify-between gap-4 border-b-[3px] border-ink pb-3 mb-4">
        <div>
          <h1 className="font-disp font-extrabold uppercase leading-[0.95] tracking-wide text-[clamp(32px,4.5vw,50px)]">
            TurfCare<span className="text-accent">_</span>Lab
          </h1>
          <p className="text-steel text-xs mt-1 tracking-wider">
            MDP-ready turf monitoring pipeline — updates every 5 s
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <SourceSwitch source={source} onChanged={setSourceOverride} />
          <StatusBar status={statusWithSource} error={status.error} />
          <span className="stamp bg-ink text-paper">LAB-01</span>
        </div>
      </header>

      <nav className="flex gap-2 mb-5">
        {TABS.map((t) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={`stamp cursor-pointer ${
              tab === t ? "bg-ink text-paper" : "bg-panel hover:bg-paper"
            }`}
          >
            {t}
          </button>
        ))}
      </nav>

      <main>
        {tab === "Overview" && <Overview />}
        {tab === "Policy Log" && <Policy />}
        {tab === "System" && <System status={statusWithSource} />}
      </main>

      <footer className="mt-8 pt-3 border-t-2 border-ink/20 text-[11px] text-steel flex justify-between">
        <span>TurfCare Lab Pipeline — research demonstrator</span>
        <span>state · policy · ingestion · api · dashboard</span>
      </footer>
    </div>
  );
}
