import { ReactNode, useEffect, useState } from "react";
import { api, Compare, migration, Overview, ReportData } from "../../api/client";
import { Alert, Card, Stat, Help } from "../../components/ui";

const n = (v: number | null | undefined) => (v ?? 0).toLocaleString();

function Table({ cols, rows, max = 360 }: { cols: string[]; rows: ReactNode[][]; max?: number }) {
  return (
    <div className="wrap-x" style={{ maxHeight: max, overflowY: "auto" }}>
      <table>
        <thead><tr>{cols.map((c) => (<th key={c}>{c}</th>))}</tr></thead>
        <tbody>{rows.map((r, i) => (<tr key={i}>{r.map((c, j) => (<td key={j}>{c}</td>))}</tr>))}</tbody>
      </table>
    </div>
  );
}
const More = ({ title, children, open }: { title: string; children: ReactNode; open?: boolean }) => (
  <details open={open} style={{ margin: "10px 0" }}><summary><b>{title}</b></summary>{children}</details>
);
const Metrics = ({ items }: { items: [string, ReactNode][] }) => (
  <div className="kpis">{items.map(([l, v]) => (<div className="kpi" key={l}><Stat value={v} label={l} /></div>))}</div>
);

/** Step 4 · Report: the report of the project's phase, with everything the original screen shows. */
export function ReportView({ o, reload, goStep, aiPanel }: { o: Overview; reload: () => void; goStep: (k: string) => void; aiPanel?: (problems: string[], targets: string[], page: string) => ReactNode }) {
  const [d, setD] = useState<ReportData | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState("");
  const [done, setDone] = useState<Record<string, string>>({});
  const load = () => migration.reportData(o.name).then(setD).catch((e) => setError(e.message));
  useEffect(() => { load(); }, [o.name, o.phase]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!d) return error ? <Alert kind="bad">{error}</Alert> : <p className="muted">Loading…</p>;

  async function make(what: string, label: string) {
    setBusy(what);
    setError("");
    try {
      const r = await migration.repPost(o.name, what);
      setDone((x) => ({ ...x, [what]: r.name }));
      await load();
      setMsg(label);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }
  async function moveOn(phase: string) {
    setError("");
    try {
      await migration.setPhase(o.name, phase);
      reload();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  const fullReport = d.report_html && (
    <More title="The full report">
      <iframe className="report" title="Report" src={api.reportUrl(o.name)} sandbox="allow-scripts" />
    </More>
  );
  const downloads = d.reports.length > 0 && (
    <div className="row" style={{ margin: "10px 0" }}>
      <button className="btn" onClick={() => goStep("download")}>⬇ Download the reports →</button>
    </div>
  );

  if (d.phase === "code-migration") return (
    <>
      <h2>Code migration report</h2>
      {error && <Alert kind="bad">{error}</Alert>}
      <CodeMigrationReport d={d} o={o} downloads={downloads} fullReport={fullReport} moveOn={moveOn} goStep={goStep} aiPanel={aiPanel} />
    </>
  );
  if (d.phase === "data-migration") return (
    <>
      <h2>Data migration report</h2>
      {error && <Alert kind="bad">{error}</Alert>}
      <DataReport d={d} o={o} downloads={downloads} fullReport={fullReport} goStep={goStep} aiPanel={aiPanel}
        signoff={null} />
    </>
  );

  // ---- assessment (and the report of any phase's analysis)
  const ov = d.overview, c = d.convert, fit = d.fit;
  if (!d.has_state) return <Alert>Nothing has run yet. Use the Run tab.</Alert>;
  const lines: ReactNode[] = [];
  if (ov) lines.push(<><b>The code:</b> {ov.files} files, {n(ov.lines)} lines — {ov.tables} tables, {ov.procedures} procedures, {ov.views} views, {ov.functions} functions{ov.schemas?.length ? ` (schemas: ${ov.schemas.slice(0, 6).join(", ")})` : ""}.</>);
  if (fit) lines.push(<><b>Is it a data warehouse?</b> {fit.headline}</>);
  if (c) lines.push(<><b>Conversion:</b> {c.summary.ready} of {c.summary.files} files ready, {c.summary.review} to review, {c.summary.needs_fix} need a fix ({c.summary.open_errors} open errors, {c.summary.open_warnings} warnings).</>);
  if (d.analyze) lines.push(<><b>Effort:</b> about {d.analyze.hours} hours of manual work without WishBridge.</>);
  if (d.deploy) lines.push(<><b>Deployed:</b> {d.deploy.summary.statements_ok} of {d.deploy.summary.statements} statements ran in <code>{d.deploy.summary.target}</code>.</>);
  if (d.reconcile) lines.push(<><b>Data:</b> {d.reconcile.summary.matched} of {d.reconcile.summary.tables} tables match the source{d.reconcile.counts ? ` (${n(d.reconcile.counts.source_rows)} rows in the source, ${n(d.reconcile.counts.databricks_rows)} in Databricks).` : "."}</>);
  return (
    <>
      <h2>Report — at a glance</h2>
      {error && <Alert kind="bad">{error}</Alert>}
      {lines.length > 0 && <Alert kind={fit?.verdict === "application" ? "bad" : "info"}>{lines.map((l, i) => (<p key={i} style={{ margin: "4px 0" }}>{l}</p>))}</Alert>}
      {ov?.headline && ov.headline !== fit?.headline && <p className="muted">{ov.headline}</p>}
      <div className="row" style={{ marginBottom: 12 }}>
        {d.overview_file && <a className="btn" href={migration.rep(o.name, "overview-html")}>📘 Code overview (how the system is built)</a>}
        {d.report_html && <a className="btn" href={migration.rep(o.name, "phase-report") + `?phase=${d.phase}`}>⬇ Download the report</a>}
      </div>
      {d.phase === "assessment" && (
        <>
          <div className="row"><button className="btn primary" onClick={() => goStep("send")}>Next: share the zip →</button></div>
          {c && (
            <Card>
              <h3>Next: code migration</h3>
              <Help>Continue in this same project: <b>Fix code</b> opens first, with the converted code and every finding from the assessment; then the Databricks settings and Deploy. Needs the client's Databricks workspace.</Help>
              <button className="btn primary" onClick={() => moveOn("code-migration")}>🧩 Start the code migration →</button>
            </Card>
          )}
        </>
      )}
      {d.phase === "code-migration" && c && <div className="row"><button className="btn primary" onClick={() => goStep("fix")}>Next: fix code →</button></div>}
      {d.phase !== "assessment" && c && (
        <div style={{ margin: "8px 0" }}>
          <button className="btn" disabled={!!busy} onClick={() => make("review-zip", "")}>{busy === "review-zip" ? "Saving…" : "📦 Save everything in one zip"}</button>
          {done["review-zip"] && (<><a className="btn primary" style={{ marginLeft: 8 }} href={migration.rep(o.name, "review-zip")}>Download {done["review-zip"]}</a><Help>Report, code overview, open items, and the code before and after conversion in one zip.</Help></>)}
        </div>
      )}
      <Metrics items={[
        ...(d.analyze ? ([["Files analysed", d.analyze.programs]] as [string, ReactNode][]) : []),
        ...(c ? ([["Ready", `${c.summary.ready}/${c.summary.files}`], ["Open items", c.summary.open_errors + c.summary.open_warnings]] as [string, ReactNode][]) : []),
        ...(d.deploy ? ([["Statements deployed", `${d.deploy.summary.statements_ok}/${d.deploy.summary.statements}`]] as [string, ReactNode][]) : []),
        ...(d.reconcile?.quick ? ([["Tables reconciled", `${d.reconcile.summary.matched}/${d.reconcile.summary.tables}`]] as [string, ReactNode][]) : []),
      ]} />
      {fit && <FitCheck fit={fit} scope={d.scope} />}
      {c && (
        <>
          <h3>Files</h3>
          <Table cols={["file", "status", "auto-fixed", "open errors", "open warnings"]} rows={c.files.map((f) => [f.file, f.label + (f.manual ? " · manual fix" : ""), f.fixed, f.errors, f.warnings])} />
          {c.items.length > 0 && (<><h3>Open items</h3><Table cols={["file", "line", "severity", "what to do"]} rows={c.items.map((x) => [x.file, x.line, x.severity, x.what])} /></>)}
          <CompareCode name={o.name} files={c.files} target={o.target_label || "Databricks"} />
        </>
      )}
      {d.deploy && d.deploy.errors.length > 0 && (<><h3>Deployment errors</h3><Table cols={["file", "statement", "error"]} rows={d.deploy.errors.map((x) => [x.file, x.statement, x.error])} /></>)}
      {d.reconcile?.quick && (<><h3>Reconciliation</h3><Table cols={["table", "result", "details"]} rows={d.reconcile.rows.map((x) => [x.table, x.result, x.details])} /></>)}
      <Dummy d={d} name={o.name} />
      {fullReport}
    </>
  );
}

function FitCheck({ fit, scope }: { fit: NonNullable<ReportData["fit"]>; scope: string }) {
  const [show, setShow] = useState<string[]>(Object.keys(fit.labels));
  return (
    <>
      <h3>Is this a data warehouse? (fit check)</h3>
      <Alert kind={fit.verdict === "application" ? "bad" : fit.verdict === "mixed" ? "info" : "ok"}>
        <b>{fit.headline}</b>
        <ul>{fit.advice.map((a) => (<li key={a}>{a}</li>))}</ul>
      </Alert>
      <Metrics items={Object.entries(fit.labels).map(([k, l]) => [l, fit.counts[k] ?? 0] as [string, ReactNode])} />
      <details>
        <summary>Why, and every object's recommendation</summary>
        {fit.app_evidence.length > 0 && <p><b>Signs of an application database:</b> {fit.app_evidence.join("; ")}</p>}
        {fit.warehouse_evidence.length > 0 && <p><b>Signs of reporting / warehouse use:</b> {fit.warehouse_evidence.join("; ")}</p>}
        <div className="chk">
          {Object.entries(fit.labels).map(([k, l]) => (<label key={k}><input type="checkbox" checked={show.includes(k)} onChange={(e) => setShow(e.target.checked ? [...show, k] : show.filter((x) => x !== k))} /> {l}</label>))}
        </div>
        <Table cols={["file", "type", "recommendation", "why"]} rows={fit.objects.filter((x) => show.includes(x.category)).map((x) => [x.file, x.type, x.recommendation, x.why])} />
      </details>
      {scope !== "recommended" && <Help>To deploy only what belongs on Databricks, set <b>What to deploy</b> in Settings.</Help>}
    </>
  );
}

const ORDER: Record<string, number> = { "needs-fix": 0, review: 1, ready: 2 };
function CompareCode({ name, files, target = "Databricks" }: { name: string; target?: string; files: { file: string; status: string; label: string }[] }) {
  const sorted = [...files].sort((a, b) => (ORDER[a.status] ?? 3) - (ORDER[b.status] ?? 3) || a.file.localeCompare(b.file));
  const [pick, setPick] = useState(sorted[0]?.file ?? "");
  const [c, setC] = useState<Compare | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!pick) return;
    setC(null);
    migration.compare(name, pick).then(setC).catch((e) => setError(e.message));
  }, [name, pick]);
  if (!sorted.length) return null;
  return (
    <>
      <h3>Original and converted code</h3>
      <Help>Pick a file to read the client's original next to the {target} version. This is for reading: to change the converted code, use <b>Fix code</b>.</Help>
      <select value={pick} onChange={(e) => setPick(e.target.value)}>
        {sorted.map((f) => (<option key={f.file} value={f.file}>{f.file} — {f.label}</option>))}
      </select>
      {error && <Alert kind="bad">{error}</Alert>}
      {c?.findings.map((x, i) => (<Alert key={i} kind={x.severity === "error" ? "bad" : "info"}>Line {x.line}: {x.message}</Alert>))}
      {c && (
        <div className="code-pair">
          <div>
            <b>Original (as received)</b>
            {c.original != null ? <pre className="sql">{c.original}</pre> : <Alert>{c.original_note}</Alert>}
          </div>
          <div>
            <b>{target} version</b> {c.converted_kind && <span className="muted">({c.converted_kind})</span>}
            {c.converted != null ? <pre className="sql">{c.converted}</pre> : <Alert>{c.converted_note}</Alert>}
          </div>
        </div>
      )}
    </>
  );
}

function Dummy({ d, name }: { d: ReportData; name: string }) {
  const [pick, setPick] = useState(d.dummy?.tables[0] ?? "");
  const [t, setT] = useState<{ columns: string[]; rows: string[][]; total: number } | null>(null);
  useEffect(() => {
    if (pick) migration.dummyTable(name, pick).then(setT).catch(() => setT(null));
  }, [name, pick]);
  if (!d.dummy) return null;
  return (
    <>
      <h3>Dummy data</h3>
      <p className="muted"><b>Made-up values, not client data:</b> {d.dummy.rows} rows per table, built from {d.dummy.origin} (types, lengths, NULL rules and column names). Key columns are 1..{d.dummy.rows} so tables join; the last row is NULL wherever a column allows it. It is in the zip, and <code>dummy_data.sql</code> loads it into the Databricks tables to try the converted code.</p>
      <div className="row">
        <select value={pick} onChange={(e) => setPick(e.target.value)} style={{ maxWidth: 420 }}>{d.dummy.tables.map((x) => (<option key={x}>{x}</option>))}</select>
        {d.dummy.sql && <a className="btn" href={migration.rep(name, "dummy-sql")}>⬇ dummy_data.sql</a>}
      </div>
      {t && <Table cols={t.columns} rows={t.rows} max={320} />}
    </>
  );
}

function CodeMigrationReport({ d, o, downloads, fullReport, moveOn, goStep, aiPanel }: { d: ReportData; o: Overview; downloads: ReactNode; fullReport: ReactNode; moveOn: (p: string) => void; goStep: (k: string) => void; aiPanel?: (p: string[], t: string[], page: string) => ReactNode }) {
  const dep = d.deploy;
  if (!dep) return <Alert>Nothing has been created in {o.target_label || "Databricks"} yet: in <b>Run</b>, tick <i>Create the tables and code in the test schema</i> and press Start.</Alert>;
  const s = dep.summary;
  const failed = dep.files.filter((f) => !f.ok);
  const c = d.convert;
  const af = dep.auto_fixed;
  return (
    <>
      <p className="muted">Target: <code>{s.target}</code></p>
      <Metrics items={[["Files created", `${s.files_ok}/${s.files}`], ["Statements OK", `${s.statements_ok}/${s.statements}`], ["Already there (kept)", s.kept_existing ?? 0], ["Left out (fit check)", s.left_out ?? 0]]} />
      {failed.length > 0 ? (
        <>
          <Alert kind="bad"><b>{failed.length} file(s) failed on Databricks.</b> Fix them in <i>Fix code</i>, then run again (the run keeps every manual fix).</Alert>
          {aiPanel?.(dep.errors.map((e) => `${e.file} statement ${e.statement}: ${e.error}`), failed.map((f) => f.file), "Deployment")}
          <div className="row">
            <button className="btn primary" title="The tables that were created can be filled now; a table whose file failed is not in Databricks yet, so its copy will fail until the file is fixed and deployed." onClick={() => moveOn("data-migration")}>🚚 Start the data migration anyway →</button>
            <button className="btn" onClick={() => goStep("fix")}>Fix the failed files first →</button>
          </div>
        </>
      ) : (
        <>
          <Alert kind="ok">Everything was created in {o.target_label || "Databricks"}.</Alert>
          <button className="btn primary" title="Switches this project to the data migration phase: map the tables and copy the data." onClick={() => moveOn("data-migration")}>Start the data migration →</button>
        </>
      )}
      {af && (af.schema_map || af.scripts_rebuilt) && (
        <Card>
          <h3>🛠 Fixed automatically by WishBridge</h3>
          <Help>Applied while deploying - your files keep the original names, so a later change of catalog or schema in Settings just works. Nothing to save.</Help>
          {af.schema_map && <p><b>Source schemas mapped to {o.target_label || "Databricks"}:</b> {Object.entries(af.schema_map).map(([a, b]) => `${a} → ${b}`).join(", ")}</p>}
          {af.scripts_rebuilt && <p><b>Table scripts rebuilt for <code>{af.target}</code>:</b> {Object.entries(af.scripts_rebuilt).map(([f, k]) => `${f} (${k} table${k !== 1 ? "s" : ""})`).join(", ")}</p>}
          {af.renamed && Object.keys(af.renamed).length > 0 && <Table cols={["file", "names renamed"]} rows={Object.entries(af.renamed).map(([f, k]) => [f, k])} />}
        </Card>
      )}
      {downloads}
      <More title="What was created" open={failed.length > 0}>
        <Table cols={["file", "result", "statements OK", "errors / notes"]} rows={dep.files.map((f) => [f.file, f.ok ? "✅ created" : "❌ failed", `${f.passed}/${f.statements}`, f.notes])} />
      </More>
      {c && (
        <More title="The converted code">
          <p>{c.summary.ready} of {c.summary.files} files ready · {c.summary.review} to review · {c.summary.needs_fix} need a fix · {c.summary.manual_overrides ?? 0} fixed by hand</p>
          {c.items.length > 0 && (<details><summary>Open items ({c.items.length})</summary><Table cols={["file", "line", "severity", "what to do"]} rows={c.items.map((x) => [x.file, x.line, x.severity, x.what])} /></details>)}
          <CompareCode name={o.name} files={c.files} target={o.target_label || "Databricks"} />
        </More>
      )}
      {fullReport}
    </>
  );
}

function DataReport({ d, o, downloads, fullReport, goStep, signoff, aiPanel }: { d: ReportData; o: Overview; downloads: ReactNode; fullReport: ReactNode; goStep: (k: string) => void; signoff: ReactNode; aiPanel?: (p: string[], t: string[], page: string) => ReactNode }) {
  if (!d.load) return <Alert>No data copied yet: map the tables and press <b>Copy the data</b> in <i>Map the data</i>.</Alert>;
  const loaded = d.load.tables.filter((t) => t.status === "loaded");
  const failed = d.load.tables.filter((t) => t.status === "failed");
  const rec = d.reconcile?.quick ? d.reconcile : null;
  const differ = rec ? rec.summary.tables - rec.summary.matched : 0;
  const counts = rec?.counts;
  const problems = [
    ...failed.map((t) => `Copy failed for ${t.source} -> ${t.target}: ${t.error}`),
    ...(rec ? rec.rows.filter((r) => r.result !== "match").map((r) => `Source vs ${o.target_label || "Databricks"} for ${r.table}: ${r.result} - ${r.details}`) : []),
  ];
  const targets = [...failed.map((t) => t.target), ...(rec ? rec.rows.filter((r) => r.result !== "match").map((r) => r.table) : [])];
  return (
    <>
      <Metrics items={[["Tables copied", `${loaded.length}/${d.load.tables.length}`], ["Rows copied", n(loaded.reduce((a, t) => a + (t.rows ?? 0), 0))], ["Failed", failed.length], ["Match the source", rec ? `${rec.summary.matched}/${rec.summary.tables}` : "—"]]} />
      {failed.length > 0 ? <Alert kind="bad"><b>{failed.length} table(s) were not copied</b> — see the errors below, fix the mapping and copy again.</Alert>
        : rec && !differ ? <Alert kind="ok"><b>✅ Migration complete.</b> The data is in {o.target_label || "Databricks"} and every copied table matches the source (row counts, numeric totals and checksums). Download the reports and everything in one zip below, then make the sign-off file for the client.</Alert>
        : rec ? <Alert kind="bad"><b>{differ} table(s) differ from the source</b> — see <i>Source vs {o.target_label || "Databricks"}</i> below.</Alert>
        : <Alert>The comparison with the source has not run yet.</Alert>}
      {(failed.length > 0 || differ > 0) && <div className="row"><button className="btn primary" onClick={() => goStep("data")}>Back to Map the data →</button></div>}
      {downloads}
      {counts && (
        <More title="Row count of every table">
          <Metrics items={[["Tables in the source", counts.source_tables], ["Tables in Databricks", counts.databricks_tables], ["Rows in the source", n(counts.source_rows)], ["Rows in Databricks", n(counts.databricks_rows)]]} />
          <Table cols={["table", "source rows", "Databricks rows", "difference", "result"]} rows={counts.rows.map((r) => [r.table, r.source, r.databricks, r.difference, r.result])} />
        </More>
      )}
      <More title="Copied tables" open={failed.length > 0}>
        <Table cols={["source", "Databricks table", "status", "rows", "error"]} rows={d.load.tables.map((t) => [t.source, t.target, t.status, t.rows, t.error])} />
      </More>
      {rec && <More title={`Source vs ${o.target_label || "Databricks"}`} open={differ > 0}><Table cols={["table", "result", "details"]} rows={rec.rows.map((x) => [x.table, x.result, x.details])} /></More>}
      {problems.length > 0 && aiPanel?.(problems, targets, "Data report")}
      {fullReport}
    </>
  );
}
