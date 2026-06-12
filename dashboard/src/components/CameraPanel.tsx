/** Latest camera frame; `tick` busts the browser cache each poll cycle. */
export default function CameraPanel({ tick }: { tick: number | null }) {
  return (
    <div className="panel">
      <div className="panel-head">
        <h2>Camera</h2>
        <span className="text-steel text-[11px]">synthetic frame — yellows as moisture drops</span>
      </div>
      <div className="p-3">
        {tick === null ? (
          <p className="text-steel">no frame yet</p>
        ) : (
          <img
            src={`/api/frames/latest?tick=${tick}`}
            alt="Latest turf camera frame"
            className="w-full border-2 border-ink"
            style={{ imageRendering: "pixelated" }}
            onError={(e) => {
              (e.target as HTMLImageElement).style.display = "none";
            }}
          />
        )}
      </div>
    </div>
  );
}
