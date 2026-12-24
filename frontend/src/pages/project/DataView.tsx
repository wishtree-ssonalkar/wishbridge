import { ReactNode, useEffect, useState } from "react";
import { ColumnCheck, CopyResult, MapInfo, MapRow, migration, Overview, Preflight } from "../../api/client";
import { RunProgress } from "../../components/RunProgress";
import { Alert, Card, Tabs, Help } from "../../components/ui";
import { useRunStatus } from "../../hooks";

const ICON: Record<string, string> = { ready: "✅", "check columns": "⚠️", "compare only": "➖", "no target table": "❌", "no source table": "❌", "no matching columns": "❌" };
const Req = ({ children }: { children: ReactNode }) => <p style={{ color: "var(--bad)", margin: "4px 0" }}>{children}</p>;

/** Step "Map the data": map the source tables to the Databricks tables, check the columns, check, copy. */
export function DataView({ o, reload, onNext, aiPanel }: { o: Overview; reload: () => void; onNext: () => void; aiPanel?: (problems: string[], targets: string[], page: string) => ReactNode }) {
  const [info, setInfo] = useState<MapInfo | null>(null);
  const [rows, setRows] = useState<MapRow[] | null>(null);
  const [manual, setManual] = useState(false);
  const [free, setFree] = useState(false);
  const [sources, setSources] = useState<string[]>([]);
  const [targets, setTargets] = useState<string[]>([]);
  const [check, setCheck] = useState<ColumnCheck[] | null>(null);
  const [tab, setTab] = useState<"map" | "copy">("map");
  const [pf, setPf] = useState<Preflight | null>(null);
  const [results, setResults] = useState<{ tables: CopyResult[]; failed: string[] } | null>(null);
  const [pw, setPw] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [cols, setCols] = useState<Record<string, Record<string, string>>>({});
  const dest = info?.target_label || "Databricks";
  const loadResults = () => migration.copyResults(o.name).then(setResults).catch(() => undefined);
  const { status, setStatus, error: statusError } = useRunStatus(o.name, () => { reload(); loadResults(); });
  const running = status?.state === "running" || o.running;

  useEffect(() => {
    migration.mapInfo(o.name).then(setInfo).catch((e) => setError(e.message));
    migration.mapping(o.name).then(setRows).catch((e) => setError(e.message));
    loadResults();
  }, [o.name]); // eslint-disable-line react-hooks/exhaustive-deps

  async function act<T>(key: string, job: () => Promise<T>, done?: (r: T) => void) {
    setBusy(key);
    setError("");
    try {
      done?.(await job());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }
  if (!info || !rows) return error ? <Alert kind="bad">{error}</Alert> : <p className="muted">Loading…</p>;
  const federation = info.data_method === "federation";
  const head = (
    <>
      <h2>Map the data and copy it</h2>
      <p>The tables are in {dest}{dest === "Databricks" ? " (the code migration created them)" : " or are created when you copy"}. Choose which source table goes into which {dest} table, check the columns, then copy the data. Nothing is copied until you press <i>Copy the data</i>.</p>
    </>
  );
  if (running) return (<>{head}<h3>Copying…</h3><Alert>⏳ Running in the background. You can wait here; the steps above unlock when it is finished.</Alert><RunProgress status={status} title="Progress" /></>);
  if (federation && !info.source_catalog) return (<>{head}<Alert kind="bad">Create the source database connection in <b>Settings › Source database</b> first.</Alert></>);

  const lists = (propose: boolean) => act(propose ? "propose" : "hand", () => migration.propose(o.name, propose), (r) => { setSources(r.sources); setTargets(r.targets); if (propose) setRows(r.rows); setManual(true); setCheck(null); });
  const update = (i: number, p: Partial<MapRow>) => setRows(rows.map((r, j) => (j === i ? { ...r, ...p } : r)));
  const srcOptions = [...new Set([...sources, ...rows.map((r) => r.source).filter(Boolean)])].sort();
  const tgtOptions = [...new Set([...targets, ...rows.map((r) => r.target).filter(Boolean)])].sort();
  const picked = rows.filter((r) => r.copy && r.source.trim() && r.target.trim()).map((r) => {
    const parts = r.target.trim().split(".");
    return { ...r, target: parts.length === 1 ? `${info.target_schema}.${r.target.trim()}` : parts.length === 2 ? `${info.catalog}.${r.target.trim()}` : r.target.trim() };
  });
  const lower = picked.map((p) => p.target.toLowerCase());
  const doubled = [...new Set(picked.filter((p) => lower.filter((x) => x === p.target.toLowerCase()).length > 1).map((p) => p.target))].sort();
  const missingT = rows.filter((r) => r.exists === false);
  const blocking = (check ?? []).filter((c) => ["no target table", "no source table", "no matching columns"].includes(c.status));
  const showTable = rows.length > 0 || manual;
  const again = results?.failed ?? [];
  const problems: string[] = [];
  const ptargets: string[] = [];
  if (pf) {
    if (!pf.source_ok) problems.push(`Check before copying - source: ${pf.source_message || "could not be reached"}`);
    pf.missing_targets.forEach((t) => { problems.push(`Check before copying - Databricks table does not exist: ${t}`); ptargets.push(t); });
  }
  (results?.tables ?? []).filter((t) => t.status === "failed").forEach((t) => { problems.push(`Copy failed for ${t.source} -> ${t.target}: ${t.error}`); ptargets.push(t.target); });
  const lastCopy = status && status.steps.some((s) => s.name === "load") && status.state !== "running";

  return (
    <>
      {head}
      {(error || statusError) && <Alert kind="bad">{error || statusError}</Alert>}
      <Tabs tabs={{ map: "1 · Map the tables", copy: "2 · Check and copy" }} value={tab} onChange={setTab} />
      {tab === "map" && (
      <>
      <div className="row" style={{ marginBottom: 10 }}>
        <button className="btn" disabled={!!busy} title="Lists the source tables and the Databricks tables and pairs them by name." onClick={() => lists(true)}>{busy === "propose" ? "Reading the table lists…" : "🔄 Propose the mapping"}</button>
        <button className="btn" disabled={!!busy} title="Loads both table lists without pairing anything: add rows with + below and pick the tables yourself. Your saved mapping is kept." onClick={() => lists(false)}>{busy === "hand" ? "Reading the table lists…" : "✏️ Map by hand"}</button>
        <button className="btn" title="Clears the list on screen (the saved mapping changes only when you press Save)." onClick={() => { setRows([]); setManual(true); setCheck(null); }}>🧹 Start with an empty list</button>
      </div>
      {!showTable ? (
        <Alert>Press <b>Propose the mapping</b> to pair the source tables with the {dest} tables by name, or <b>Map by hand</b> to choose them yourself.</Alert>
      ) : (
        <>
          <label style={{ fontWeight: 400 }} title={`Type any source or Databricks table, e.g. one not in the lists yet. A short Databricks name like FactDailySales becomes ${info.target_schema}.FactDailySales.`}>
            <input type="checkbox" checked={free} onChange={(e) => setFree(e.target.checked)} style={{ width: "auto", marginRight: 6 }} /> Type table names freely
          </label>
          <div className="wrap-x">
            <table className="table-edit">
              <thead><tr><th style={{ width: 80 }}>Copy now</th><th>Source table</th><th>{dest} table</th>{info.filters && <th>Only rows where (optional)</th>}{info.load_mode === "upsert" && <th>Key column(s)</th>}{info.load_mode === "incremental" && <th>New-since column</th>}<th /></tr></thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={i}>
                    <td className="c"><input type="checkbox" checked={r.copy} title="Untick the tables that should wait for a later copy." onChange={(e) => update(i, { copy: e.target.checked })} /></td>
                    <td>{free || !srcOptions.length ? <input value={r.source} placeholder="schema.table in the source, e.g. dw.FactDailySales" onChange={(e) => update(i, { source: e.target.value })} /> : <select value={r.source} onChange={(e) => update(i, { source: e.target.value })}><option value="" />{srcOptions.map((s) => (<option key={s}>{s}</option>))}</select>}</td>
                    <td>{free || !tgtOptions.length ? <input value={r.target} placeholder="catalog.schema.table; a short name gets the target schema" onChange={(e) => update(i, { target: e.target.value, exists: undefined })} /> : <select value={r.target} onChange={(e) => update(i, { target: e.target.value, exists: undefined })}><option value="" />{tgtOptions.map((s) => (<option key={s}>{s}</option>))}</select>}</td>
                    {info.filters && <td><input value={r.filter} placeholder="ModifiedDate >= '2026-10-01'" title="A condition on the source table. Empty: all rows. A table with a condition is added to, never emptied - use it for new or changed rows." onChange={(e) => update(i, { filter: e.target.value })} /></td>}
                    {info.load_mode === "upsert" && <td><input value={r.key ?? ""} placeholder="OrderId, LineNo" title="The column(s) that identify a row. A row with the same key is updated; a new key is added." onChange={(e) => update(i, { key: e.target.value })} /></td>}
                    {info.load_mode === "incremental" && <td><input value={r.since ?? ""} placeholder="ModifiedDate" title="A column that grows when a row is new or changed. Only rows newer than the newest one already in the target are copied." onChange={(e) => update(i, { since: e.target.value })} /></td>}
                    <td><button className="btn link danger" onClick={() => setRows(rows.filter((_, j) => j !== i))}>Remove</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="row" style={{ margin: "8px 0" }}><button className="btn" onClick={() => setRows([...rows, { copy: true, source: "", target: "", filter: "" }])}>+ Add a row</button></div>
          <Help>Add a row with <b>+ Add a row</b>, remove one with Remove. Rows without both tables are not saved.</Help>
          {missingT.length > 0 && <Req>{missingT.length} {dest} table(s) do not exist yet (e.g. <code>{missingT[0].target}</code>): run <i>Create the tables</i> in Run, or pick another table.</Req>}
          {doubled.length > 0 && <Alert kind="bad">More than one source goes into {doubled.map((d) => <code key={d} style={{ marginRight: 6 }}>{d}</code>)} - check that is wanted (with <i>Replace</i>, the last copy wins).</Alert>}
          <button className="btn primary" disabled={!!busy || picked.length === 0}
            onClick={() => act("save", () => migration.saveMapping(o.name, rows), (c) => { setCheck(c); setPf(null); setCols({}); setTab("copy"); reload(); })}>
            {busy === "save" ? "Reading the columns of both sides…" : `💾 Save and check the columns (${picked.length} table(s))`}
          </button>
        </>
      )}

      </>
      )}
      {tab === "copy" && (
      <>
      {!check && !lastCopy && <Alert>Map the tables first (tab 1) and press <b>Save and check the columns</b>.</Alert>}
      {check && (
        <>
          <h3>Columns</h3>
          <div className="wrap-x">
            <table>
              <thead><tr><th /><th>source</th><th>{dest} table</th><th>status</th><th>columns paired</th><th>note</th></tr></thead>
              <tbody>
                {check.map((c) => (
                  <tr key={c.source + c.target}>
                    <td>{ICON[c.status] ?? ""}</td><td>{c.source}</td><td>{c.target}</td><td>{c.status}</td>
                    <td>{c.pairs ? `${Object.keys(c.pairs).length}/${(c.target_columns ?? []).length}` : ""}</td>
                    <td className="muted">{c.detail || [...(c.target_without_source ?? []).map((x) => `no source for ${x}`), ...(c.source_not_copied ?? []).map((x) => `${x} not copied`)].join(", ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {check.filter((c) => c.target_columns?.length && c.pairs).map((c) => {
            const problem = c.status === "check columns" || c.status === "no matching columns";
            const mine = cols[c.target] ?? c.pairs!;
            return (
              <details key={c.target} open={c.status === "no matching columns"}>
                <summary>{problem ? "⚠️ " : ""}Map the columns: {c.source} → {c.target}</summary>
                <table>
                  <thead><tr><th>{dest} column</th><th>source column</th></tr></thead>
                  <tbody>
                    {c.target_columns!.map((t) => (
                      <tr key={t}><td>{t}</td><td><select value={mine[t] ?? ""} onChange={(e) => setCols({ ...cols, [c.target]: { ...mine, [t]: e.target.value } })}><option value="" />{(c.source_columns ?? []).map((s) => (<option key={s}>{s}</option>))}</select></td></tr>
                    ))}
                  </tbody>
                </table>
                <p className="hint">Leave a column empty to keep it NULL (or its default).</p>
                <button className="btn" disabled={!!busy} onClick={() => act("cols", () => migration.saveColumns(o.name, c.source, mine), (r) => { setCheck(r); setCols({}); })}>💾 Save these columns</button>
              </details>
            );
          })}
          {blocking.length > 0 && <Req>Fix the {blocking.length} table(s) marked ❌ (or untick them above) before copying.</Req>}

          <h3>Copy</h3>
          <div className="chk" style={{ flexDirection: "column", gap: 4 }}>
            {[["append", `Add to what is in ${dest}`], ["overwrite", `Replace what is in ${dest} (tables with a condition are only added to)`], ["upsert", `Update rows that exist and add new ones (needs a key column per table, set in tab 1)`], ["incremental", `Add only rows newer than the newest in ${dest} (needs a new-since column per table, set in tab 1)`]].map(([k, l]) => (
              <label key={k}><input type="radio" name="mode" checked={info.load_mode === k} onChange={() => act("mode", () => migration.setLoadMode(o.name, k), setInfo)} /> {l}</label>
            ))}
          </div>
          {info.needs_password && (
            <>
              <label>{info.password_label ? `${info.password_label} for ${info.target}` : `Password for ${info.local_user} on ${info.local_server}`}</label>
              <input type="password" autoComplete="off" value={pw} onChange={(e) => setPw(e.target.value)} />
              <p className="hint">Used for the check and the copy only; never saved.</p>
            </>
          )}
          <div className="row" style={{ margin: "10px 0" }}>
            <button className="btn" disabled={!!busy} title="The source is reachable, every Databricks table exists, and how many rows there are." onClick={() => act("pf", () => migration.preflight(o.name, pw), setPf)}>{busy === "pf" ? "Checking the source and the Databricks tables…" : "🔎 Check before copying"}</button>
          </div>
          {pf && (
            <>
              <Alert kind={pf.source_ok ? "ok" : "bad"}>{pf.source_message || (pf.source_ok ? "The source is reachable." : "The source could not be reached.")}</Alert>
              {pf.missing_targets.length > 0 && <Alert kind="bad">{pf.missing_targets.length} {dest} table(s) do not exist (e.g. <code>{pf.missing_targets[0]}</code>): deploy them in the code migration first, or map another table.</Alert>}
              <div className="wrap-x">
                <table>
                  <thead><tr><th>source</th><th>{dest} table</th><th>exists</th><th>only rows where</th><th>rows</th><th>size (MB)</th><th>about (min)</th></tr></thead>
                  <tbody>{pf.tables.map((r) => (<tr key={r.source}><td>{r.source}</td><td>{r.target}</td><td>{r.target_exists ? "✅" : "❌"}</td><td>{r.filter || "all rows"}</td><td>{r.rows ?? "–"}</td><td>{r.size_mb ?? "–"}</td><td>{r.minutes ?? "–"}</td></tr>))}</tbody>
                </table>
              </div>
              <p className="hint">About <b>{pf.total_rows.toLocaleString()} rows</b>, roughly <b>{pf.minutes} min</b> - a rough guide (about {info.rows_per_minute.toLocaleString()} rows a minute); the real speed depends on the network.</p>
            </>
          )}
          {!pf && <Help>Tip: <i>Check before copying</i> first - it finds a missing table or an unreachable source in seconds.</Help>}
          <div className="row">
            <button className="btn primary" disabled={blocking.length > 0 || (!!pf && !pf.ready) || !!busy} onClick={() => act("copy", () => migration.run(o.name, "copy", { password: pw }), setStatus)}>▶ Copy the data</button>
            {again.length > 0 && <button className="btn" title="After fixing the problem: copies just these tables again, then compares." onClick={() => act("again", () => migration.run(o.name, "copy", { only: again, password: pw }), setStatus)}>↻ Copy again: only the {again.length} failed or different table(s)</button>}
          </div>
        </>
      )}

      {lastCopy && (
        <>
          <h3>Last copy</h3>
          <RunProgress status={status} title="Last copy" />
          {results && results.tables.length > 0 && (
            <div className="wrap-x">
              <table>
                <thead><tr><th>source</th><th>{dest} table</th><th>status</th><th>rows</th><th>error</th></tr></thead>
                <tbody>{results.tables.map((t) => (<tr key={t.source}><td>{t.source}</td><td>{t.target}</td><td>{t.status}</td><td>{t.rows ?? ""}</td><td>{t.error}</td></tr>))}</tbody>
              </table>
            </div>
          )}
          {o.load.executed && <div className="row" style={{ margin: "10px 0" }}><button className="btn primary" onClick={onNext}>Next: see the updated report →</button></div>}
        </>
      )}
      </>
      )}
      {problems.length > 0 && aiPanel?.(problems, ptargets, "Map the data")}
    </>
  );
}
