import { useState } from "react";

const TABS = ["Overview", "Policy Log", "System"] as const;
export type Tab = (typeof TABS)[number];

export default function App() {
  const [tab, setTab] = useState<Tab>("Overview");

  return (
    <div className="px-4 py-6 sm:px-8 max-w-[1600px] mx-auto">
      <header className="flex flex-wrap items-end justify-between gap-4 border-b-[3px] border-ink pb-3 mb-4">
        <div>
          <h1 className="font-disp font-extrabold uppercase leading-[0.95] tracking-wide text-[clamp(32px,4.5vw,50px)]">
            TurfCare<span className="text-accent">_</span>Lab
          </h1>
          <p className="text-steel text-xs mt-1 tracking-wider">
            MDP-ready turf monitoring pipeline — live demo
          </p>
        </div>
        <div className="flex items-center gap-2">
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

      <main>{tab}</main>
    </div>
  );
}
