import { useEffect, useState } from "react";
import { DbInfo, migration } from "../../api/client";
import { Alert, Card, Help } from "../../components/ui";

const typeLabel: Record<string, string> = { sqlserver: "SQL Server / Azure SQL", synapse: "Azure Synapse" };
const AZURE = /(\.database\.windows\.net|\.sql\.azuresynapse\.net|\.database\.azure\.com|\.sql\.azuresynapse\.net)$/i;
const isAzure = (s: string) => AZURE.test(s.trim().toLowerCase().replace(/^tcp:/, "").split(",")[0].split(":")[0]);

/** Code step: read the tables (and code) from the client's database, or import the DBA's CSV. */
export function DatabasePanel({ name, onChanged }: { name: string; onChanged: () => void }) {
  const [d, setD] = useState<DbInfo | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [how, setHow] = useState<"connect" | "dba">("connect");
  const [where, setWhere] = useState<"local" | "cloud">("local");
  const [f, setF] = useState({ server: "", database: "", kind: "sqlserver", login: "windows", user: "", password: "", trust: false, with_code: false });
  const [dbaType, setDbaType] = useState("");
  const [csv, setCsv] = useState<File | null>(null);
  const [script, setScript] = useState("");
  const [scriptText, setScriptText] = useState("");
  const [msg, setMsg] = useState("");

  useEffect(() => {
    migration.dbInfo(name).then((i) => { setD(i); setF((x) => ({ ...x, with_code: i.read_code_default })); setDbaType(i.default_dba_type); }).catch((e) => setError(e.message));
  }, [name]);
  useEffect(() => {
    const first = d?.scripts?.files?.[0];
    if (first && !script) setScript(first);
  }, [d, script]);
  useEffect(() => {
    if (!script) return;
    migration.dbScript(name, script).then((t) => setScriptText(t.slice(0, 20000))).catch(() => setScriptText(""));
  }, [name, script, d?.scripts?.tables]);
  if (!d) return error ? <Alert kind="bad">{error}</Alert> : null;

  const cloud = where === "cloud";
  const logins: Record<string, string> = cloud ? { entra: "Microsoft Entra ID (sign in in the browser)", "entra-password": "Microsoft Entra ID user and password", sql: "SQL user and password" } : { windows: "Windows login", sql: "User and password" };
  const login = logins[f.login] ? f.login : Object.keys(logins)[0];
  const missing = [["server", f.server], ["database", f.database], ...(login === "sql" || login === "entra-password" ? [["user", f.user], ["password", f.password]] : [])].filter(([, v]) => !String(v).trim()).map(([n]) => n);
  const inv = d.inventory;

  async function run<T>(key: string, job: () => Promise<T>, done?: (r: T) => void) {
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
  const apply = (r: DbInfo) => { setD(r); onChanged(); };

  return (
    <>
    <details open={d.open} style={{ margin: "12px 0" }}>
      <summary><b>{d.title}</b></summary>
      <Card>
        <p>{d.intro}</p>
        {error && <Alert kind="bad">{error}</Alert>}
        <label>How to read them</label>
        <div className="chk">
          <label><input type="radio" name="how" checked={how === "connect"} onChange={() => setHow("connect")} /> Connect to the database</label>
          <label><input type="radio" name="how" checked={how === "dba"} onChange={() => setHow("dba")} /> Send a query to the client's DBA</label>
        </div>
        <Help>Connecting works for SQL Server - on the client's network or in the cloud as Azure SQL Database or Azure Synapse. The DBA query works for every database WishBridge supports.</Help>

        {how === "connect" ? (
          d.in_app ? (
            <Alert>Connecting to a database from here works on the laptop only (it needs the SQL Server driver and a route to the database). Use <b>Send a query to the client's DBA</b> and import the CSV, or add the code as a zip.</Alert>
          ) : (
            <>
              <label>Where is the database?</label>
              <div className="chk">
                <label><input type="radio" name="where" checked={where === "local"} onChange={() => setWhere("local")} /> On the client's network or this computer</label>
                <label><input type="radio" name="where" checked={cloud} onChange={() => setWhere("cloud")} /> In the cloud: Azure SQL Database / Azure Synapse</label>
              </div>
              <div className="row">
                <div style={{ flex: 1 }}><label>Server *</label><input value={f.server} placeholder={cloud ? "myserver.database.windows.net  or  myworkspace.sql.azuresynapse.net" : "myserver\\SQLEXPRESS or myserver,1433"} onChange={(e) => setF({ ...f, server: e.target.value })} /></div>
                <div style={{ flex: 1 }}><label>Database *</label><input value={f.database} placeholder={cloud ? "the warehouse database (Synapse: the dedicated SQL pool)" : ""} onChange={(e) => setF({ ...f, database: e.target.value })} /></div>
              </div>
              <div className="row">
                <div style={{ flex: 1 }}>
                  <label>Database type</label>
                  <select value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}>
                    {d.live_types.map((k) => (<option key={k} value={k}>{typeLabel[k] ?? k}</option>))}
                  </select>
                </div>
                <div style={{ flex: 1 }}>
                  <label>Login</label>
                  <div className="chk" style={{ flexDirection: cloud ? "column" : "row", gap: 4 }}>
                    {Object.entries(logins).map(([k, l]) => (<label key={k}><input type="radio" name="login" checked={login === k} onChange={() => setF({ ...f, login: k })} /> {l}</label>))}
                  </div>
                </div>
              </div>
              {(login === "sql" || login === "entra-password") && (
                <div className="row">
                  <div style={{ flex: 1 }}><label>User *</label><input value={f.user} placeholder={login === "entra-password" ? "name@client.com" : ""} onChange={(e) => setF({ ...f, user: e.target.value })} /></div>
                  <div style={{ flex: 1 }}><label>Password *</label><input type="password" autoComplete="off" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /><p className="hint">Used once to read the tables; never saved.</p></div>
                </div>
              )}
              {login === "entra" && <><label>Your Entra ID e-mail (optional)</label><input value={f.user} placeholder="name@client.com" onChange={(e) => setF({ ...f, user: e.target.value })} /><Help>Pre-fills the Microsoft sign-in window that opens when you press Read.</Help></>}
              {cloud ? (
                <>
                  <Help>Azure's certificate is checked as usual. If the read is refused by the firewall, the client adds this computer's IP address in the Azure portal (SQL server &gt; Networking).</Help>
                  {f.server.trim() && !isAzure(f.server) && <Help>That does not look like an Azure server name (...database.windows.net or ...sql.azuresynapse.net).</Help>}
                </>
              ) : (
                <>
                  <label style={{ fontWeight: 400 }}><input type="checkbox" checked={f.trust} onChange={(e) => setF({ ...f, trust: e.target.checked })} style={{ width: "auto", marginRight: 6 }} /> Trust the server certificate</label>
                  <Help>Needed for servers with a self-signed certificate (common on local servers).</Help>
                  {isAzure(f.server) && <Alert>This is an Azure server: choose <b>In the cloud</b> above to sign in with Microsoft Entra ID.</Alert>}
                </>
              )}
              <label style={{ fontWeight: 400 }}><input type="checkbox" checked={f.with_code} onChange={(e) => setF({ ...f, with_code: e.target.checked })} style={{ width: "auto", marginRight: 6 }} /> Also read the code (procedures, views, functions, triggers)</label>
              <Help>Saved as one .sql file per object. Encrypted objects cannot be read; they are listed so the client can send them.</Help>
              {missing.length > 0 && <p style={{ color: "var(--bad)" }}>Fill in the {missing.join(", ")} to read the tables.</p>}
              <button className="btn primary" disabled={!!busy || missing.length > 0}
                onClick={() => run("read", () => migration.dbRead(name, { ...f, login, kind: f.kind }), (r) => { apply(r); setF({ ...f, password: "" }); })}>
                {busy === "read" ? `Reading from ${f.server} / ${f.database}…` : f.with_code ? "🔍 Read the tables and code" : "🔍 Read the tables"}
              </button>
            </>
          )
        ) : (
          <>
            <p>Give the client's DBA this read-only query and import the CSV they send back.</p>
            <Help>For the code without a connection: ask the DBA for SSMS › right-click the database › Tasks › Generate Scripts (all procedures, views, functions; schema only) and add the files below.</Help>
            <label>Database type</label>
            <select value={dbaType || d.default_dba_type} onChange={(e) => setDbaType(e.target.value)}>
              {d.dba_types.map((k) => (<option key={k} value={k}>{k}</option>))}
            </select>
            <div className="row" style={{ margin: "8px 0" }}>
              <a className="btn" href={migration.dbQueryUrl(name, dbaType || d.default_dba_type)}>Download the query for the DBA</a>
            </div>
            <label>Import the DBA's CSV</label>
            <input type="file" accept=".csv,.txt" onChange={(e) => setCsv(e.target.files?.[0] ?? null)} />
            <div style={{ marginTop: 8 }}>
              <button className="btn primary" disabled={!csv || !!busy} onClick={() => run("csv", () => migration.dbImport(name, dbaType || d.default_dba_type, csv!), apply)}>{busy === "csv" ? "Importing…" : "Import the CSV"}</button>
            </div>
          </>
        )}

        {inv && (
          <>
            <hr />
            <Alert kind="ok">{inv.summary.tables} tables · {inv.summary.columns} columns · {inv.summary.rows.toLocaleString()} rows · {inv.summary.size_mb.toLocaleString()} MB (from {inv.read_from}, {inv.imported_at})</Alert>
            <div className="wrap-x" style={{ maxHeight: 280, overflowY: "auto" }}>
              <table>
                <thead><tr><th>table</th><th className="num">rows</th><th className="num">size (MB)</th><th className="num">columns</th></tr></thead>
                <tbody>{inv.tables.map((t) => (<tr key={t.table}><td>{t.table}</td><td className="num">{t.rows}</td><td className="num">{t.size_mb}</td><td className="num">{t.columns}</td></tr>))}</tbody>
              </table>
            </div>

            {d.dbcode && (
              <>
                <p><b>Code read from the database</b></p>
                <p>{Object.entries(d.dbcode.counts).sort().map(([k, n]) => `${n} ${n === 1 ? k.toLowerCase().slice(0, -1) : k.toLowerCase()}`).join(" · ") || "no objects"} (from {d.dbcode.read_from}, {d.dbcode.read_at}), saved as one .sql file per object.</p>
                {d.dbcode.encrypted.length > 0 && <Alert kind="bad">{d.dbcode.encrypted.length} object(s) are encrypted in the database and cannot be read — ask the client for their scripts: {d.dbcode.encrypted.slice(0, 10).join(", ")}</Alert>}
                {d.dbcode.unreadable.length > 0 && <Alert kind="bad">{d.dbcode.unreadable.length} object(s) could not be read: the login needs VIEW DEFINITION. {d.dbcode.unreadable.slice(0, 10).join(", ")}</Alert>}
                {d.assess_together && d.has_code_files ? (
                  <Alert kind="ok">Assessed <b>together with the packages</b>: the packages as {d.source_label}, this code as the warehouse database's SQL. Both are converted, counted in the estimate and in the zip.</Alert>
                ) : !d.has_code_files ? (
                  <p className="hint">The run assesses this code (the project has no other code files).</p>
                ) : (
                  <>
                    {d.compare && (
                      <>
                        <p>Compared with the code files: <b>{d.compare.same.length} the same</b>, <b>{d.compare.different.length} different</b>, <b>{d.compare.only_in_database.length} only in the database</b>, <b>{d.compare.only_in_files.length} only in the files</b>.</p>
                        {(d.compare.different.length > 0 || d.compare.only_in_database.length > 0 || d.compare.only_in_files.length > 0) && (
                          <details>
                            <summary>What differs</summary>
                            {([["Different", d.compare.different], ["Only in the database", d.compare.only_in_database], ["Only in the files", d.compare.only_in_files]] as [string, string[]][]).filter(([, l]) => l.length).map(([label, l]) => (<p key={label}><i>{label}:</i> {l.map((n) => (<code key={n} style={{ marginRight: 6 }}>{n}</code>))}</p>))}
                            <Help>The database holds what really runs; the files may be older or newer than it.</Help>
                          </details>
                        )}
                      </>
                    )}
                    <label>Code to assess</label>
                    <div className="chk">
                      <label><input type="radio" name="csrc" checked={d.code_source === "files"} onChange={() => run("src", () => migration.dbCodeSource(name, "files"), apply)} /> The code files</label>
                      <label><input type="radio" name="csrc" checked={d.code_source === "database"} onChange={() => run("src", () => migration.dbCodeSource(name, "database"), apply)} /> The code from the database</label>
                    </div>
                  </>
                )}
              </>
            )}

            <p><b>Databricks table scripts</b></p>
            {d.scripts?.error ? <Alert kind="bad">{d.scripts.error}</Alert> : d.scripts && (
              <>
                <p>{d.scripts.tables} table(s) scripted in {d.scripts.files?.length} file(s){d.scripts.skipped ? ` · ${d.scripts.skipped} skipped because the code already creates them` : ""}. They go into the converted code on the next run{d.phase !== "assessment" ? " and are created in Databricks first when you deploy." : " and into the zip."}</p>
                {d.scripts.unknown_types && Object.keys(d.scripts.unknown_types).length > 0 && <Alert kind="bad">Some column types are unknown and were made STRING — search the scripts for <code>review</code>: {Object.entries(d.scripts.unknown_types).map(([t, c]) => `${t}: ${c.join(", ")}`).join("; ")}</Alert>}
                {d.scripts.files && d.scripts.files.length > 0 && (
                  <>
                    <div className="row">
                      <select value={script} onChange={(e) => setScript(e.target.value)} style={{ maxWidth: 360 }}>
                        {d.scripts.files.map((n) => (<option key={n} value={n}>{n.split("/").pop()}</option>))}
                      </select>
                      <a className="btn" href={migration.dbScriptUrl(name, script || d.scripts.files[0], true)}>⬇ Download this script</a>
                    </div>
                    <pre className="sql" style={{ maxHeight: 320, overflow: "auto" }}>{scriptText}</pre>
                  </>
                )}
              </>
            )}
            <div className="row" style={{ marginTop: 10 }}>
              <button className="btn" disabled={!!busy} title="After changing the schema mapping in Settings." onClick={() => run("rb", () => migration.dbScripts(name), apply)}>↻ Make the scripts again</button>
              {d.phase !== "assessment" && <button className="btn" disabled={!!busy} onClick={() => run("ut", () => migration.dbUseTables(name), (r) => setMsg(r.message))}>Use these tables for the data copy</button>}
            </div>
            {msg && <Alert kind="ok">{msg}</Alert>}

          </>
        )}
      </Card>
    </details>
    {d.dependencies.length > 0 && (
      <>
        <h3>What the packages use</h3>
        {d.dependencies[0].found === null ? <Alert>Read the warehouse database (above) to check that every table and procedure the packages use is there.</Alert> : d.dependencies.some((x) => x.found === false) ? <Alert kind="bad"><b>{d.dependencies.filter((x) => x.found === false).length} object(s) the packages use are not in what was read from the database.</b> Ask the client for them (or check the database name). Tables that are only read may belong to the source system.</Alert> : <Alert kind="ok">Everything the packages use is in what was read from the database.</Alert>}
        <table>
          <thead><tr><th>object</th><th>kind</th><th>how</th><th>packages</th><th>in the database</th></tr></thead>
          <tbody>{d.dependencies.map((x) => (<tr key={x.name}><td>{x.name}</td><td>{x.kind}</td><td>{x.how}</td><td>{String(x.packages)}</td><td>{x.found === true ? "✅ found" : x.found === false ? "❌ missing" : "— not checked"}</td></tr>))}</tbody>
        </table>
      </>
    )}

    </>
  );
}
