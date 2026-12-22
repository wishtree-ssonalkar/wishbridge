import { useEffect, useState } from "react";
import { api, migration, Overview, ReportData } from "../../api/client";
import { Alert, Card, Help } from "../../components/ui";

/** The step after the report: every report and zip of the project in one place, to download. */
export function DownloadsView({ o }: { o: Overview }) {
  const [d, setD] = useState<ReportData | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [signoff, setSignoff] = useState("");
  const load = () => migration.reportData(o.name).then(setD).catch((e) => setError(e.message));
  useEffect(() => { load(); }, [o.name, o.phase]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!d) return error ? <Alert kind="bad">{error}</Alert> : <p className="muted">Loading…</p>;
  const make = async (what: string) => {
    setBusy(what); setError("");
    try { const r = await migration.repPost(o.name, what); if (what === "signoff") setSignoff(r.name); await load(); } catch (e) { setError((e as Error).message); }
    setBusy("");
  };
  return (
    <>
      <h2>Download the reports</h2>
      <Help>Everything this project produced, rebuilt from its saved results: for the client and the project file. No client data and no passwords are in any of them.</Help>
      {error && <Alert kind="bad">{error}</Alert>}
      <Card>
        <h3>Reports</h3>
        {d.reports.length === 0 ? <p className="muted">No report yet: run the earlier steps first.</p> : (
          <div className="row" style={{ flexWrap: "wrap" }}>
            {d.reports.map((r) => <a key={r.phase} className="btn" href={migration.rep(o.name, "phase-report") + `?phase=${r.phase}`}>⬇ {r.title}</a>)}
          </div>
        )}
      </Card>
      <Card>
        <h3>Zip files</h3>
        <div className="row" style={{ flexWrap: "wrap" }}>
          {o.package && <a className="btn" href={api.packageUrl(o.name)}>⬇ Assessment zip</a>}
          <button className="btn" disabled={!!busy} title="All reports, the code (as received, converted, fixed), the deployment results, the mapping and the comparison." onClick={() => make("complete-zip")}>
            {busy === "complete-zip" ? "Putting everything together…" : d.complete_zip ? "📦 Make the zip again" : "📦 Everything in one zip"}
          </button>
          {d.complete_zip && <a className="btn primary" href={migration.rep(o.name, "complete-zip")}>⬇ Everything in one zip ({d.complete_zip.mb} MB, made {d.complete_zip.made})</a>}
        </div>
        {d.phase === "data-migration" && (
          <div className="row" style={{ marginTop: 10, flexWrap: "wrap" }}>
            <button className="btn" disabled={!!busy} title="One zip with the report, every table's result and the comparison." onClick={() => make("signoff")}>{busy === "signoff" ? "Making it…" : "📦 Make the sign-off file for the client"}</button>
            {signoff && <a className="btn primary" href={migration.rep(o.name, "signoff")}>⬇ {signoff}</a>}
          </div>
        )}
      </Card>
    </>
  );
}
