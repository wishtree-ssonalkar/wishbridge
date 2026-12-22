import { useEffect, useState } from "react";
import { LoadBehavior, LoadRow, migration } from "../../api/client";
import { Alert, Card, Help, Pill } from "../../components/ui";

// What the old ETL does with the data, read from its code. A person who knows the system corrects it: the timetable and
// the data refresh must do the same as the old ETL did.
export function LoadBehaviorPanel({ name }: { name: string }) {
  const [d, setD] = useState<LoadBehavior | null>(null);
  const [edit, setEdit] = useState<Record<string, { pattern: string; key: string }>>({});
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const load = (refresh = false) => migration.loadBehavior(name, refresh).then((x) => { setD(x); setEdit({}); }).catch((e) => setMsg({ ok: false, text: e.message }));
  useEffect(() => { load(); }, [name]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!d) return <Card><h2>How the old ETL loads the data</h2>{msg ? <Alert kind="bad">{msg.text}</Alert> : <p className="muted">Reading the code…</p>}</Card>;
  const val = (r: LoadRow) => edit[r.file] ?? { pattern: r.pattern, key: r.key };
  const changed = Object.keys(edit);
  async function save() {
    setBusy(true); setMsg(null);
    try { setD(await migration.saveLoadBehavior(name, edit)); setEdit({}); setMsg({ ok: true, text: "Saved. Your answers are kept when the code is read again." }); }
    catch (e) { setMsg({ ok: false, text: (e as Error).message }); }
    setBusy(false);
  }
  return (
    <Card>
      <h2>How the old ETL loads the data</h2>
      <Help>
        Read from the code: for each package or script that loads data, whether it reloads everything, adds rows, updates and adds, or loads only what is new. The timetable should do the same as the old ETL did, so check this list and correct what is wrong.
      </Help>
      {!d.files.length ? <p className="muted">No code that loads data was found.</p> : (
        <>
          <p className="muted">
            {Object.entries(d.counts).filter(([, n]) => n > 0).map(([k, n]) => `${n} ${d.patterns[k].split(" (")[0].toLowerCase()}`).join(" · ")}
          </p>
          <table>
            <thead><tr><th>File</th><th>Loads by</th><th>New-since column</th><th>Reads from</th><th>Writes to</th></tr></thead>
            <tbody>
              {d.files.map((r) => (
                <tr key={r.file}>
                  <td title={r.evidence.join("\n")}>{r.file}{r.confirmed && <> <Pill kind="ok">confirmed</Pill></>}{r.pattern === "unknown" && <> <Pill kind="warn">check</Pill></>}
                    <div className="muted" style={{ fontSize: 12 }}>{r.evidence.join(" · ")}{r.window_days ? ` (${r.window_days} days)` : ""}</div></td>
                  <td>
                    <select aria-label={`Load pattern of ${r.file}`} value={val(r).pattern} onChange={(e) => setEdit({ ...edit, [r.file]: { ...val(r), pattern: e.target.value } })}>
                      {Object.entries(d.patterns).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                    </select>
                  </td>
                  <td><input aria-label={`New-since column of ${r.file}`} value={val(r).key} placeholder="e.g. ModifiedDate" onChange={(e) => setEdit({ ...edit, [r.file]: { ...val(r), key: e.target.value } })} /></td>
                  <td>{[...r.sources, ...r.reads].join(", ")}</td>
                  <td>{r.writes.join(", ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="muted">{d.note}{d.schedule_in_code.length > 0 && ` A timetable is written in: ${d.schedule_in_code.join(", ")}.`}</p>
        </>
      )}
      <div className="row" style={{ gap: 8, marginTop: 8 }}>
        <button className="btn primary" disabled={!changed.length || busy} onClick={save}>Save my answers{changed.length ? ` (${changed.length})` : ""}</button>
        <button className="btn" disabled={busy} onClick={() => load(true)}>Read the code again</button>
      </div>
      {msg && <Alert kind={msg.ok ? "ok" : "bad"}>{msg.text}</Alert>}
    </Card>
  );
}
