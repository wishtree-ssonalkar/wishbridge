import { useEffect, useState } from "react";
import { migration, ScheduleInfo } from "../../api/client";
import { Alert, Card, Help, Pill } from "../../components/ui";

const CUSTOM = "custom";
const when = (ms: number | null) => (ms ? new Date(ms).toLocaleString() : "");

// Run the converted ETL on a timetable: this creates (or changes) one Databricks job that runs the notebooks in order.
export function SchedulePanel({ name }: { name: string }) {
  const [info, setInfo] = useState<ScheduleInfo | null>(null);
  const [preset, setPreset] = useState("daily");
  const [cron, setCron] = useState("");
  const [tz, setTz] = useState("UTC");
  const [enabled, setEnabled] = useState(false);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  function show(i: ScheduleInfo) {
    setInfo(i);
    const c = i.cron || i.default_cron;
    const hit = i.presets.find((p) => p.cron === c);
    setPreset(hit ? hit.key : CUSTOM);
    setCron(c);
    setTz(i.timezone || i.default_timezone);
    setEnabled(i.scheduled ? !i.paused : false);
  }
  useEffect(() => { migration.schedule(name).then(show).catch((e) => setMsg({ ok: false, text: e.message })); }, [name]);

  async function act(label: string, fn: () => Promise<unknown>, done: string) {
    setBusy(label); setMsg(null);
    try { const r = await fn(); if (r && (r as ScheduleInfo).presets) show(r as ScheduleInfo); setMsg({ ok: true, text: done }); }
    catch (e) { setMsg({ ok: false, text: (e as Error).message }); }
    setBusy("");
  }
  if (!info) return <Card><h2>Run on a timetable</h2>{msg ? <Alert kind="bad">{msg.text}</Alert> : <p className="muted">Loading…</p>}</Card>;
  const pick = (k: string) => { setPreset(k); const p = info.presets.find((x) => x.key === k); if (p) setCron(p.cron); };
  return (
    <Card>
      <h2>Run the ETL on a timetable</h2>
      <Help>
        The old ETL ran on a schedule, so the converted one should too. This makes one Databricks job that runs the converted notebooks in order. It runs the converted notebooks as uploaded by <b>Deploy</b> (with your hand fixes), in the old ETL's order. After you fix code again, run Deploy again: the job always runs the deployed notebooks. It is created switched off; nothing runs until you switch it on.
      </Help>
      {info.scheduled && (
        <p>
          Job saved: {info.paused ? <Pill kind="warn">switched off</Pill> : <Pill kind="ok">on</Pill>}{" "}
          {info.url && <a href={info.url} target="_blank" rel="noreferrer">Open the job in Databricks ↗</a>}
        </p>
      )}
      <div className="row" style={{ gap: 12, flexWrap: "wrap", alignItems: "end" }}>
        <div>
          <label htmlFor="sch-when">How often</label>
          <select id="sch-when" value={preset} onChange={(e) => pick(e.target.value)}>
            {info.presets.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}
            <option value={CUSTOM}>My own (cron)</option>
          </select>
        </div>
        <div>
          <label htmlFor="sch-cron">Cron (Quartz)</label>
          <input id="sch-cron" value={cron} disabled={preset !== CUSTOM} onChange={(e) => setCron(e.target.value)} />
        </div>
        <div>
          <label htmlFor="sch-tz">Time zone</label>
          <input id="sch-tz" value={tz} onChange={(e) => setTz(e.target.value)} placeholder="UTC, Asia/Kolkata…" />
        </div>
      </div>
      <div className="chk" style={{ marginTop: 10 }}>
        <label><input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> Switch the timetable on</label>
      </div>
      <div className="row" style={{ gap: 8, marginTop: 10 }}>
        <button className="btn primary" disabled={!!busy} onClick={() => act("save", () => migration.saveSchedule(name, { cron, timezone: tz, enabled }), info.scheduled ? "Job updated." : "Job created.")}>
          {busy === "save" ? "Saving…" : info.scheduled ? "Save the timetable" : "Create the job"}
        </button>
        {info.scheduled && (
          <>
            <button className="btn" disabled={!!busy} onClick={() => act("pause", () => migration.setSchedulePaused(name, !info.paused), info.paused ? "Switched on." : "Switched off.")}>{info.paused ? "Switch on" : "Switch off"}</button>
            <button className="btn" disabled={!!busy} onClick={() => act("now", () => migration.runScheduleNow(name), "A run was started.")}>▶ Run now</button>
          </>
        )}
      </div>
      {msg && <Alert kind={msg.ok ? "ok" : "bad"}>{msg.text}</Alert>}
      {info.scheduled && (
        <>
          <h3 style={{ marginTop: 16 }}>Latest runs</h3>
          {info.runs_error && <p className="muted">Could not read the runs: {info.runs_error}</p>}
          {!info.runs.length && !info.runs_error && <p className="muted">No run yet.</p>}
          {info.runs.length > 0 && (
            <table>
              <thead><tr><th>Started</th><th>State</th><th>Result</th><th /></tr></thead>
              <tbody>
                {info.runs.map((r) => (
                  <tr key={r.run_id}><td>{when(r.started)}</td><td>{r.state}</td><td>{r.result}</td><td>{r.url && <a href={r.url} target="_blank" rel="noreferrer">Open ↗</a>}</td></tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      )}
    </Card>
  );
}
