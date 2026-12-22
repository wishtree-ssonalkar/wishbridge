import { RunStatus } from "../api/client";
import { Card, Pill, Help } from "./ui";

export function RunProgress({ status, title = "Run" }: { status: RunStatus | null; title?: string }) {
  if (!status || status.state === "none") return null;
  return (
    <Card>
      <div className="row" style={{ marginBottom: 8 }}>
        <h2 style={{ margin: 0 }}>{title}</h2>
        <Pill kind={status.state === "done" ? "ok" : status.state === "running" ? "warn" : "bad"}>{status.state}</Pill>
      </div>
      <ul className="steps">
        {status.steps.map((s, i) => (
          <li key={s.name}>
            <span className={`dot ${s.state}`}>{s.state === "done" ? "✓" : s.state === "failed" ? "!" : i + 1}</span>
            <div>
              <b>{s.label}</b>
              {s.summary && <div className="muted">{s.summary}</div>}
              {s.error && <div style={{ color: "var(--bad)" }}>{s.error}</div>}
            </div>
          </li>
        ))}
      </ul>
      {status.state === "interrupted" && <Help>The run stopped before it finished (the app was restarted). Start it again.</Help>}
      {status.log && status.state !== "done" && <pre className="log">{status.log}</pre>}
    </Card>
  );
}
