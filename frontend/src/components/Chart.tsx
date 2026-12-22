import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { BarController, BarElement, CategoryScale, Chart as ChartJS, ChartConfiguration, Filler, Legend, LineController, LineElement, LinearScale, PointElement, Tooltip } from "chart.js";

ChartJS.register(BarController, BarElement, CategoryScale, Filler, Legend, LineController, LineElement, LinearScale, PointElement, Tooltip);

export type Dataset = { label: string; data: (number | null)[]; color?: string | string[]; dashed?: boolean };

const fmt = (v: number, percent: boolean) => (percent ? `${v.toLocaleString(undefined, { maximumFractionDigits: 1 })}%` : v.toLocaleString(undefined, { maximumFractionDigits: Math.abs(v) < 100 ? 2 : 0 }));

/** The reading of a picture, folded away until it is wanted: what it shows, and what that means. */
export function ChartNote({ shows, means }: { shows: string; means?: string }) {
  if (!shows && !means) return null;
  return (
    <>
      {means && <p className="chart-means"><b>What it means: </b>{means}</p>}
      {shows && (
        <details className="chart-note">
          <summary>What this shows</summary>
          <p>{shows}</p>
        </details>
      )}
    </>
  );
}

/** A few plain sentences about what a chart shows: where it started and ended, the high and the low, the forecast. */
export function describe(type: "line" | "bar", labels: string[], datasets: Dataset[], percent: boolean): string[] {
  const out: string[] = [];
  for (const d of datasets.slice(0, 2)) {
    const pts = d.data.map((v, i) => ({ v, l: labels[i] })).filter((p): p is { v: number; l: string } => typeof p.v === "number" && Number.isFinite(p.v));
    if (pts.length < 2) continue;
    const name = datasets.length > 1 ? `${d.label}: ` : "";
    const hi = pts.reduce((a, b) => (b.v > a.v ? b : a));
    const lo = pts.reduce((a, b) => (b.v < a.v ? b : a));
    if (d.dashed || /forecast/i.test(d.label)) {
      const avg = pts.reduce((a, b) => a + b.v, 0) / pts.length;
      out.push(`${name}the forecast for ${pts[0].l} to ${pts[pts.length - 1].l} averages ${fmt(avg, percent)} a month.`);
    } else if (type === "line") {
      const first = pts[0], last = pts[pts.length - 1];
      const change = first.v ? ((last.v - first.v) / Math.abs(first.v)) * 100 : 0;
      const move = Math.abs(change) < 2 ? "stayed steady" : `${change > 0 ? "rose" : "fell"} ${Math.abs(change).toFixed(0)}%`;
      out.push(`${name}it ${move}, from ${fmt(first.v, percent)} (${first.l}) to ${fmt(last.v, percent)} (${last.l}). Highest ${fmt(hi.v, percent)} in ${hi.l}, lowest ${fmt(lo.v, percent)} in ${lo.l}.`);
    } else {
      const total = pts.reduce((a, b) => a + b.v, 0);
      const share = !percent && total > 0 && hi.v >= 0 ? ` (${((hi.v / total) * 100).toFixed(0)}% of the total ${fmt(total, false)})` : "";
      out.push(`${name}highest is ${hi.l} at ${fmt(hi.v, percent)}${share}; lowest is ${lo.l} at ${fmt(lo.v, percent)}.`);
    }
  }
  return out;
}

// 2500000 -> 2.5M, so axes stay short and readable
const compact = (v: number | string) => (typeof v === "number" ? new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(v) : v);
// ISO dates ("2025-10-03") and months ("2025-10") become "Oct 25"
const short = (l: string) => {
  const m = /^(\d{4})-(\d{2})(?:-(\d{2}))?/.exec(l);
  if (!m) return l;
  return new Date(+m[1], +m[2] - 1, 1).toLocaleDateString(undefined, { month: "short", year: "2-digit" });
};
const tint = (hex: string, alpha: number) => {
  const m = /^#([0-9a-f]{6})$/i.exec(hex);
  if (!m) return "transparent";
  const n = parseInt(m[1], 16);
  return `rgba(${n >> 16}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
};

const css = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

type PlotProps = { type: "line" | "bar"; labels: string[]; datasets: Dataset[]; height?: number | string; percent?: boolean; prefix?: string; zero?: boolean; stacked?: boolean; onPick?: (index: number) => void };

/** The picture itself: takes its colours from the theme (theme.css), so a re-brand needs no change here. */
function Plot({ type, labels, datasets, height = 240, percent = false, prefix = "", zero = true, stacked = false, onPick }: PlotProps) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const pick = useRef(onPick);
  pick.current = onPick; // the chart is not drawn again when only the handler changes
  useEffect(() => {
    if (!canvas.current) return;
    const palette = [css("--brand"), css("--warn"), css("--ok"), css("--muted")];
    const muted = css("--muted");
    const grid = css("--border");
    const config: ChartConfiguration = {
      type,
      data: {
        labels,
        datasets: datasets.map((d, i) => ({
          label: d.label,
          data: d.data,
          borderColor: typeof d.color === "string" ? d.color : palette[i % palette.length],
          backgroundColor: d.color ?? (type === "line" ? (datasets.length === 1 && !d.dashed ? tint(palette[0], 0.14) : "transparent") : palette[i % palette.length]),
          fill: type === "line" && datasets.length === 1 && !d.dashed,
          borderWidth: type === "line" ? 2 : 0,
          borderDash: d.dashed ? [5, 4] : [],
          pointRadius: 0,
          tension: 0.25,
          borderRadius: 3,
        })),
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: onPick ? "nearest" : "index", intersect: !!onPick },
        onClick: (_e, hit) => { if (hit.length) pick.current?.(hit[0].index); },
        onHover: (e, hit) => { const c = e.native?.target as HTMLElement | undefined; if (c && pick.current) c.style.cursor = hit.length ? "pointer" : "default"; },
        plugins: {
          legend: { display: datasets.length > 1, labels: { color: muted, boxWidth: 12 } },
          tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${typeof c.parsed.y === "number" ? (percent ? `${c.parsed.y.toLocaleString(undefined, { maximumFractionDigits: 1 })}%` : prefix + c.parsed.y.toLocaleString(undefined, { maximumFractionDigits: 2 })) : ""}` } },
        },
        scales: {
          x: { stacked, grid: { display: false }, ticks: { color: muted, maxTicksLimit: 8, maxRotation: 0, autoSkip: true, font: { size: 11 }, callback(v) { return short(String(this.getLabelForValue(v as number))); } } },
          y: { stacked, beginAtZero: zero, grid: { color: grid }, ticks: { color: muted, font: { size: 11 }, callback: (v) => (percent ? `${v}%` : prefix + compact(v)) } },
        },
      },
    };
    const chart = new ChartJS(canvas.current, config);
    return () => chart.destroy();
  }, [type, JSON.stringify(labels), JSON.stringify(datasets), percent, prefix, zero, stacked]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div style={{ position: "relative", height }}>
      <canvas ref={canvas} />
    </div>
  );
}

/** A chart with a "bigger" button: it opens full screen, where it can also be saved as an image. */
export function Chart({ height = 240, explain = true, insight = "", ...plot }: PlotProps & { explain?: boolean; insight?: string }) {
  const [big, setBig] = useState<string | null>(null);
  const modal = useRef<HTMLDivElement>(null);
  const notes = explain ? describe(plot.type, plot.labels, plot.datasets, plot.percent ?? false) : [];
  useEffect(() => {
    if (big === null) return;
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") setBig(null); };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [big]);
  const open = (e: React.MouseEvent) => {
    const box = (e.currentTarget as HTMLElement).closest(".card, .chat-a, .dialog");
    setBig(box?.querySelector("h2")?.textContent?.trim() || "Chart");
  };
  const save = () => {
    const c = modal.current?.querySelector("canvas");
    if (!c) return;
    const a = document.createElement("a");
    a.href = c.toDataURL("image/png");
    a.download = `${(big || "chart").toLowerCase().replace(/[^a-z0-9]+/g, "-")}.png`;
    a.click();
  };
  return (
    <>
      <div className="chart-wrap" onDoubleClick={open} title="Double-click to make the chart bigger">
        <button type="button" className="chart-expand" onClick={open} title="Make the chart bigger" aria-label="Make the chart bigger">
          <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7" /></svg>
        </button>
        <Plot {...plot} height={height} />
      </div>
      <ChartNote shows={notes.join(" ")} means={insight} />
      {big !== null && createPortal(
        <div className="chart-modal-back" onMouseDown={(e) => { if (e.target === e.currentTarget) setBig(null); }}>
          <div className="chart-modal" role="dialog" aria-label={`${big}, bigger`} ref={modal}>
            <div className="chart-modal-head">
              <b>{big}</b>
              <span className="row" style={{ gap: 8 }}>
                <button type="button" className="btn" onClick={save}>Save as image</button>
                <button type="button" className="btn" onClick={() => setBig(null)} aria-label="Close">Close</button>
              </span>
            </div>
            <Plot {...plot} height="min(68vh, 640px)" />
            {(insight || notes.length > 0) && <p className="muted" style={{ marginTop: 12 }}>{[...notes, insight].filter(Boolean).join(" ")}</p>}
          </div>
        </div>,
        document.body,
      )}
    </>
  );
}
