import { ReactNode } from "react";

/** A card whose body can be minimised: click the heading to open or close it. */
export const Fold = ({ title, open = true, ask, children }: { title: string; open?: boolean; ask?: string; children: ReactNode }) => (
  <section className="card">
    {ask && <BoxTools topic={ask} title={title} />}
    <details className="fold" open={open}>
      <summary><h2>{title}</h2></summary>
      {children}
    </details>
  </section>
);

/** On hover, every box shows "Ask" (questions about that box only) and "Data & sources" (where its number comes from). */
export function BoxTools({ topic, title }: { topic: string; title?: string }) {
  const emit = (name: string) => (e: React.MouseEvent) => {
    e.stopPropagation();
    const box = (e.currentTarget as HTMLElement).closest(".card, .kpi") as HTMLElement | null;
    const r = box?.getBoundingClientRect();
    window.dispatchEvent(new CustomEvent(name, { detail: { topic, rect: r ? { left: r.left, top: r.top, bottom: r.bottom, width: r.width } : null } }));
  };
  const label = title ?? topic;
  return (
    <div className="box-tools">
      <button type="button" className="ask-pill" aria-label={`Ask about ${label}`} title={`Ask about ${label}`} onClick={emit("sc360-ask-box")}>
        <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z" /></svg>
        Ask
      </button>
      <button type="button" className="src-ico" aria-label={`View data & sources for ${label}`} title="Data & sources" onClick={emit("sc360-sources")}>
        <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><ellipse cx="12" cy="5" rx="8" ry="3" /><path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6" /></svg>
      </button>
    </div>
  );
}

export const Card = ({ children, ask }: { children: ReactNode; ask?: string }) => (
  <section className="card">
    {ask && <BoxTools topic={ask} />}
    {children}
  </section>
);

export const Alert = ({ kind = "info", children }: { kind?: "info" | "bad" | "ok"; children: ReactNode }) => (
  <div className={`alert ${kind}`}>{children}</div>
);

export const Pill = ({ kind = "", children }: { kind?: "" | "ok" | "warn" | "bad"; children: ReactNode }) => (
  <span className={`pill ${kind}`}>{children}</span>
);

export const Stat = ({ value, label }: { value: ReactNode; label: string }) => (
  <div>
    <div className="stat">{value}</div>
    <div className="stat-label">{label}</div>
  </div>
);

export function Tabs<T extends string>({ tabs, value, onChange }: { tabs: Record<T, string>; value: T; onChange: (t: T) => void }) {
  return (
    <div className="tabs-bar">
      <div className="tabs" role="tablist">
        {(Object.keys(tabs) as T[]).map((k) => (
          <button key={k} role="tab" aria-selected={k === value} className={`tab ${k === value ? "active" : ""}`} onClick={() => onChange(k)}>
            {tabs[k]}
          </button>
        ))}
      </div>
    </div>
  );
}

/** A short explanation kept out of the way: shown on request. */
export const Help = ({ children, label = "What is this?" }: { children: ReactNode; label?: string }) => (
  <details className="help">
    <summary>ⓘ {label}</summary>
    <p className="muted">{children}</p>
  </details>
);
