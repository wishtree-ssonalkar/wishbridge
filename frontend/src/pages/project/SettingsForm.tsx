import { useEffect, useState } from "react";
import { FullSettings, migration, Workspace } from "../../api/client";
import { AiProblemPanel } from "./AiAssist";
import { Alert, Card, Help } from "../../components/ui";

const IDENT = /^[A-Za-z0-9_]+$/;
const NEW_CATALOG = "➕ New catalog…";
const PROD = /(^|[._-])(prod|production|live)([._-]|$)/i;
type Msg = { ok: boolean; text: string } | null;

const Req = ({ children }: { children: string }) => <p style={{ color: "var(--bad)", margin: "4px 0" }}>{children}</p>;
const Note = ({ m }: { m: Msg }) => (m ? <Alert kind={m.ok ? "ok" : "bad"}>{m.text}</Alert> : null);

function profileLabel(s: FullSettings, n: string) {
  const p = s.profiles.find((x) => x.name === n);
  if (n === s.app_profile && p) return `This app's workspace — ${p.host}`;
  if (!p) return `${n} — not set up on this computer`;
  const state = p.valid === true ? "signed in" : p.valid === false ? "login expired" : "status unknown";
  return `${n} — ${p.host} (${state})`;
}

/** Is the data read straight from the source warehouse (not from exported files)? */
const otherTargetLive = (s: FullSettings, canLive: boolean) => s.target !== "databricks" && canLive && s.data.method === ("live" as FullSettings["data"]["method"]);

/** Step 1 · Settings: the same fields, parts and checks as the original screen. */
export function SettingsForm({ name, nextLabel, onNext, onChanged }: { name: string; nextLabel: string; onNext: () => void; onChanged: () => void }) {
  const [s, setS] = useState<FullSettings | null>(null);
  const [error, setError] = useState("");
  const [ws, setWs] = useState<Workspace | null>(null);
  const [wsMsg, setWsMsg] = useState<Msg>(null);
  const [busy, setBusy] = useState("");
  const [showProject, setShowProject] = useState(false);
  const [changeTarget, setChangeTarget] = useState(false);
  const [newCat, setNewCat] = useState(false);
  const [signHost, setSignHost] = useState("");
  const [signProfile, setSignProfile] = useState("");
  const [signMsg, setSignMsg] = useState<Msg>(null);
  const [secret, setSecret] = useState("");
  const [connMsg, setConnMsg] = useState<{ ok: boolean; message: string } | null>(null);
  const [srcMsg, setSrcMsg] = useState<{ ok: boolean; message: string } | null>(null);
  const [pw, setPw] = useState({ sdb: "", local: "" });
  const [sdbMsg, setSdbMsg] = useState<Msg>(null);
  const [testMsg, setTestMsg] = useState<Msg>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [form, setForm] = useState<Record<string, any> | null>(null);

  useEffect(() => {
    migration.fullSettings(name).then(setS).catch((e) => setError(e.message));
  }, [name]);
  if (!s) return error ? <Alert kind="bad">{error}</Alert> : <p className="muted">Loading…</p>;

  const patch = (p: Partial<FullSettings>) => setS({ ...s, ...p });
  const connFields = s.connection_fields?.[s.target] ?? [];
  const connSecret = s.connection_secret?.[s.target] && (s.target !== "fabric" || s.connection.authentication === "service-principal") ? s.connection_secret[s.target] : "";
  const setConn = (k: string, v: string) => patch({ connection: { ...s.connection, [k]: v } });
  const canLive = (s.live_sources ?? []).includes(s.source);
  const live = otherTargetLive(s, canLive);
  const srcFields = s.connection_fields?.[s.source] ?? [];
  const setSrc = (k: string, v: string) => patch({ source_connection: { ...(s.source_connection ?? {}), [k]: v } });
  const srcSecret = live && s.connection_secret?.[s.source] && (s.source !== "fabric" || s.source_connection?.authentication === "service-principal") ? s.connection_secret[s.source] : "";
  const db = s.databricks;
  const setDb = (k: keyof FullSettings["databricks"], v: string) => patch({ databricks: { ...db, [k]: v } });
  const setData = (p: Partial<FullSettings["data"]>) => patch({ data: { ...s.data, ...p } });
  const phase = s.phase;
  const offline = phase === "assessment";
  const otherTarget = s.target !== "databricks";
  const targetInfo = s.targets.find((t) => t.key === s.target);
  const profile = s.profiles.find((p) => p.name === db.profile);
  const names = s.profiles.some((p) => p.name === db.profile) ? s.profiles.map((p) => p.name) : [db.profile, ...s.profiles.map((p) => p.name)];
  const sameHost = (a: string, b: string) => a.replace(/\/+$/, "").toLowerCase() === b.replace(/\/+$/, "").toLowerCase();
  const otherWs = !!(db.host && profile?.host && !sameHost(db.host, profile.host));
  const wsOk = !!profile && profile.valid !== false && !otherWs;
  const settled = phase === "data-migration" && !!db.host && !!db.catalog && !!db.schema;
  const showTarget = settled ? changeTarget : true;
  const catOk = IDENT.test(db.catalog);
  const schemaOk = IDENT.test(db.schema.trim());
  const prod = PROD.test(`${db.catalog}.${db.schema}`);
  const targetOk = catOk && schemaOk && !prod;
  const cats = ws?.catalogs.map((c) => c.name) ?? [];
  const method = s.data.method;
  const local = s.data.local as Record<string, any>;
  const setLocal = (p: Record<string, any>) => setData({ local: { ...local, ...p } });
  const sdb = s.source_db;
  const dbType = (sdb.type as string) || s.default_db_type || "sqlserver";
  const dbt = s.db_types[dbType];
  const f = form ?? { type: dbType, host: sdb.host ?? "", port: sdb.port ?? dbt?.port ?? 1433, database: sdb.database ?? "", user: sdb.user ?? "", options: sdb.options ?? {} };
  const setF = (p: Record<string, any>) => setForm({ ...f, ...p });
  const ft = s.db_types[f.type] ?? dbt;
  const connected = !!sdb.catalog;
  const landing = `/Volumes/${db.catalog}/${db.schema}/wishbridge_landing`;
  const srcDone = method === "local" ? !s.in_app && !!(local.server && local.database && (s.data.files_root || landing).trim()) : method === "files" ? !!s.data.files_root.trim() : !!s.data.source_catalog.trim();

  const problems: string[] = [];
  if (!s.source) problems.push("Source system");
  if (!offline && !otherTarget) {
    if (!profile) problems.push("Workspace login");
    else if (profile.valid === false) problems.push("Workspace login has expired");
    if (!db.catalog.trim()) problems.push("Catalog");
    else if (!catOk) problems.push("Catalog");
    if (!schemaOk) problems.push("Test schema");
    else if (prod) problems.push("Test schema: looks like production");
    if (phase === "data-migration" && !srcDone) problems.push("Source data");
  }
  const connMissing = otherTarget && phase === "data-migration" ? [...connFields.filter((f) => f.required && !(s.connection[f.key] || "").trim()).map((f) => f.label), ...(live ? srcFields.filter((f) => f.required && !((s.source_connection ?? {})[f.key] || "").trim()).map((f) => `${s.source_label}: ${f.label}`) : s.data.files_root.trim() ? [] : ["Folder with the exported files"])] : [];
  const ready = offline || (otherTarget ? connMissing.length === 0 : ( phase === "code-migration" ? wsOk && targetOk : phase === "data-migration" ? srcDone : false));

  async function run<T>(key: string, job: () => Promise<T>, done?: (r: T) => void, fail?: (m: string) => void) {
    setBusy(key);
    try {
      const r = await job();
      done?.(r);
    } catch (e) {
      (fail ?? ((m: string) => setError(m)))((e as Error).message);
    } finally {
      setBusy("");
    }
  }
  const saveNow = (values: Record<string, unknown>) => run("save", () => migration.saveFull(name, values), (r) => { setS(r); onChanged(); });

  async function next() {
    setErrors([]);
    setBusy("next");
    try {
      const values: Record<string, unknown> = { target: s!.target, connection: s!.connection, source_connection: s!.source_connection ?? {}, phase, source: s!.source, transpiler: s!.transpiler, scope: s!.scope, schema_map: s!.schema_map, data: otherTarget ? { ...s!.data, method: live ? "live" : "files" } : method === "local" && !s!.data.files_root ? { ...s!.data, files_root: landing } : s!.data, autofix: s!.autofix, hours_per_issue: s!.hours_per_issue };
      if (!offline && !otherTarget) values.databricks = { profile: db.profile, host: ws?.host || profile?.host || db.host, warehouse_id: db.warehouse_id, catalog: db.catalog.trim(), schema: db.schema.trim() };
      const r = await migration.saveFull(name, values, !offline && !otherTarget, newCat || cats.length === 0);
      setS(r);
      onChanged();
      onNext();
    } catch (e) {
      setErrors(String((e as Error).message).split("\n"));
    } finally {
      setBusy("");
    }
  }

  const converterOptions = ["auto", ...["morph", "bladebridge"].filter((c) => (s.converters[c] ?? []).includes(s.sources.find((x) => x.key === s.source)?.dialect ?? ""))];
  const convLabels: Record<string, string> = { auto: "Automatic (recommended)", morph: "First method only", bladebridge: "Second method only" };

  const sourceBlock = targetOk && phase === "data-migration" ? (
                    <>
                      <h3>3 · Source data {srcDone && "✅"}</h3>
                      <p className="hint">Where the data is copied from.</p>
                      <label>How to copy the data *</label>
                      <div className="chk" style={{ flexDirection: "column", gap: 4 }}>
                        {[["federation", "Client's database, read directly by Databricks (Lakehouse Federation)"], ["local", `A database on this computer (WishBridge exports and uploads it)${s.in_app ? ` - ${s.laptop_only.toLowerCase()}` : ""}`], ["files", "Exported files already in a Unity Catalog volume"]].map(([k, l]) => (
                          <label key={k}><input type="radio" name="method" checked={method === k} onChange={() => setData({ method: k })} /> {l}</label>
                        ))}
                      </div>

                      {method === "federation" && (
                        <>
                          <p><b>Source database *</b> — WishBridge creates a Lakehouse Federation connection in Databricks; the password goes into Databricks secrets, never into project.yml.</p>
                          <Card>
                            <Note m={sdbMsg} />
                            {!s.default_db_type && !sdb.type && <Alert>{s.not_supported_hint}</Alert>}
                            <div className="row">
                              <div style={{ flex: 2 }}>
                                <label>Database type</label>
                                <select value={f.type} onChange={(e) => setF({ type: e.target.value, port: s.db_types[e.target.value]?.port })}>
                                  {Object.entries(s.db_types).map(([k, t]) => (<option key={k} value={k}>{t.label}</option>))}
                                </select>
                              </div>
                              <div style={{ flex: 3 }}><label>Server (host) *</label><input value={f.host} placeholder="sqlprod01.client.com" onChange={(e) => setF({ host: e.target.value })} /></div>
                              <div style={{ flex: 1 }}><label>Port</label><input type="number" value={f.port} onChange={(e) => setF({ port: Number(e.target.value) })} /></div>
                            </div>
                            {/^(localhost|127\.0\.0\.1|\.|\(local\)|::1)(\\.*)?$/i.test(String(f.host).trim()) && (
                              <Alert kind="bad"><b>{f.host}</b> is this computer. Databricks runs in the cloud and cannot reach a database on this computer, and a federation connection needs a SQL user and password. Use the server's network name or, for a database on a laptop, choose <b>Exported files in a Unity Catalog volume</b> above.</Alert>
                            )}
                            <div className="row">
                              <div style={{ flex: 1 }}>
                                <label>{ft?.catalog_label}{ft?.catalog_option ? " *" : ""}</label>
                                <input value={f.database} disabled={!ft?.catalog_option} onChange={(e) => setF({ database: e.target.value })} />
                                {!ft?.catalog_option && <p className="hint">Not needed for {ft?.label}: the whole server is exposed.</p>}
                              </div>
                              <div style={{ flex: 1 }}><label>User (read-only is enough) *</label><input value={f.user} onChange={(e) => setF({ user: e.target.value })} /></div>
                              <div style={{ flex: 1 }}><label>Password *</label><input type="password" autoComplete="off" value={pw.sdb} onChange={(e) => setPw({ ...pw, sdb: e.target.value })} /><p className="hint">Sent straight to Databricks secrets; not saved anywhere else.</p></div>
                            </div>
                            {ft?.extra.map((x) => (
                              <div key={x.key}><label>{x.label} *</label><input value={f.options?.[x.key] ?? ""} onChange={(e) => setF({ options: { ...(f.options ?? {}), [x.key]: e.target.value } })} /></div>
                            ))}
                            <div className="row" style={{ marginTop: 10 }}>
                              <button className="btn primary" disabled={!!busy || !String(f.host).trim() || !String(f.user).trim() || !pw.sdb || (ft?.catalog_option && !String(f.database).trim())}
                                onClick={() => run("sdb", () => migration.sdbCreate(name, { ...f }, pw.sdb), (r) => { setS(r.settings); setForm(null); setPw({ ...pw, sdb: "" }); setSdbMsg({ ok: true, text: r.message }); onChanged(); }, (m) => setSdbMsg({ ok: false, text: `Connection not created: ${m}` }))}>
                                {busy === "sdb" ? "Creating the connection in Databricks…" : connected ? "🔌 Re-create connection" : "🔌 Create connection"}
                              </button>
                              <button className="btn" disabled={!!busy || !connected} onClick={() => run("sdbt", () => migration.sdbTest(name), (r) => setSdbMsg({ ok: true, text: r.message }), (m) => setSdbMsg({ ok: false, text: `Databricks could not read the database: ${m}. Check the server, port, database and login, and that the database accepts connections from Databricks (firewall allow-list, VPN or private link - usually an IT change).` }))}>
                                {busy === "sdbt" ? "Asking Databricks…" : "🔎 Test connection"}
                              </button>
                              <button className="btn" disabled={!!busy || !connected} onClick={() => run("sdbr", () => migration.sdbRemove(name), (r) => { setS(r.settings); setSdbMsg({ ok: true, text: r.message }); onChanged(); }, (m) => setSdbMsg({ ok: false, text: `Could not remove it: ${m}` }))}>🗑 Remove connection</button>
                            </div>
                            {connected && <p className="hint">Connected through catalog <code>{sdb.catalog}</code> ({s.db_types[sdb.type]?.label ?? ft?.label} at {sdb.host}:{sdb.port}).</p>}
                          </Card>
                          <details>
                            <summary>The client already has a federation catalog in Databricks</summary>
                            {ws && ws.catalogs.length ? (
                              <select value={s.data.source_catalog} onChange={(e) => setData({ source_catalog: e.target.value })}>
                                <option value="" />
                                {[...new Set([s.data.source_catalog, ...cats].filter(Boolean))].map((c) => (<option key={c} value={c}>{c}</option>))}
                              </select>
                            ) : (
                              <input value={s.data.source_catalog} placeholder="Source catalog (federation)" onChange={(e) => setData({ source_catalog: e.target.value })} />
                            )}
                            <p className="hint">Press Next to save it.</p>
                          </details>
                          {!s.data.source_catalog.trim() && <Req>Required: create the connection above (or use an existing federation catalog).</Req>}
                        </>
                      )}

                      {method === "local" && s.in_app && (
                        <Alert><b>{s.laptop_only}:</b> WishBridge reads the database on the computer it runs on, and the Databricks app runs in Databricks. Here choose the <b>client's database</b> (Databricks reads it directly) or <b>exported files</b> in a volume - or copy this way from WishBridge on the laptop.</Alert>
                      )}
                      {method === "local" && !s.in_app && (
                        <Card>
                          <p><b>Database on this computer *</b> – for a demo, or a database Databricks cannot reach. When you copy, WishBridge reads the mapped tables (read-only), saves them as Parquet, uploads them to a Databricks volume and copies them into the tables; the comparison counts the source right here. At a client, choose the first option: Databricks reads their database directly.</p>
                          <div className="row">
                            <div style={{ flex: 1 }}><label>Server *</label><input value={local.server ?? ""} placeholder=".\SQLEXPRESS" onChange={(e) => setLocal({ server: e.target.value })} /></div>
                            <div style={{ flex: 1 }}><label>Database *</label><input value={local.database ?? ""} onChange={(e) => setLocal({ database: e.target.value })} /></div>
                          </div>
                          <label>Login</label>
                          <div className="chk">
                            <label><input type="radio" name="llogin" checked={local.windows_login !== false} onChange={() => setLocal({ windows_login: true })} /> Windows login</label>
                            <label><input type="radio" name="llogin" checked={local.windows_login === false} onChange={() => setLocal({ windows_login: false })} /> User and password</label>
                          </div>
                          {local.windows_login === false && (
                            <>
                              <label>User</label><input value={local.user ?? ""} onChange={(e) => setLocal({ user: e.target.value })} />
                              <Help>The password is asked in Map the data when you copy – used for that copy only, never saved.</Help>
                              <label>Password (for the test)</label><input type="password" autoComplete="off" value={pw.local} onChange={(e) => setPw({ ...pw, local: e.target.value })} />
                            </>
                          )}
                          <label style={{ fontWeight: 400 }}><input type="checkbox" checked={local.trust !== false} onChange={(e) => setLocal({ trust: e.target.checked })} style={{ width: "auto", marginRight: 6 }} /> Trust the server certificate</label>
                          <label>Upload to (Unity Catalog volume folder)</label>
                          <input value={s.data.files_root || landing} onChange={(e) => setData({ files_root: e.target.value })} />
                          <p className="hint">WishBridge creates the volume when needed.</p>
                          {!(local.server && local.database) && <Req>Required: the server and the database on this computer.</Req>}
                          <div className="row">
                            <button className="btn" disabled={!!busy || !(local.server && local.database)} onClick={() => run("tl", () => migration.testLocal(name, local, pw.local), (r) => setTestMsg({ ok: r.ok, text: r.message }), (m) => setTestMsg({ ok: false, text: m }))}>{busy === "tl" ? "Connecting…" : "🔎 Test connection"}</button>
                            <button className="btn" disabled={!!busy || !(s.data.files_root || landing).trim()} onClick={() => run("cv", () => migration.checkVolume(name, s.data.files_root || landing), (r) => setTestMsg({ ok: r.ok, text: r.message }), (m) => setTestMsg({ ok: false, text: m }))}>📁 Check the upload folder</button>
                          </div>
                          <Note m={testMsg} />
                        </Card>
                      )}

                      {method === "files" && (
                        <>
                          <label>Files root (volume path) *</label>
                          <input value={s.data.files_root} placeholder="/Volumes/main/landing/acme" onChange={(e) => setData({ files_root: e.target.value })} />
                          {!s.data.files_root.trim() && <Req>Required: the volume folder the exported tables are in.</Req>}
                          <div className="row" style={{ margin: "8px 0" }}>
                            <button className="btn" disabled={!!busy || !s.data.files_root.trim()} title="Lists the table folders Databricks finds there (one folder per table)." onClick={() => run("cf", () => migration.checkFiles(name, s.data.files_root), (r) => setTestMsg({ ok: r.ok, text: r.message }), (m) => setTestMsg({ ok: false, text: m }))}>{busy === "cf" ? "Asking the workspace…" : "🔎 Check the folder"}</button>
                          </div>
                          <Note m={testMsg} />
                          <label>File format</label>
                          <select value={s.data.file_format} onChange={(e) => setData({ file_format: e.target.value })}>
                            {["PARQUET", "CSV", "JSON", "AVRO", "ORC"].map((x) => (<option key={x}>{x}</option>))}
                          </select>
                        </>
                      )}
                      {srcDone && <Help>Which tables to copy, only new rows or all, and whether to add to or replace what is in Databricks are chosen in <i>Map the data</i>.</Help>}
                    </>
  ) : null;

  return (
    <>
      {error && <Alert kind="bad">{error}</Alert>}
      <label>Phase</label>
      <div className="chk">
        {Object.entries(s.phases).map(([k, label]) => (
          <label key={k}>
            <input type="radio" name="phase" checked={phase === k} disabled={!!busy} onChange={() => saveNow({ phase: k })} /> {label}
          </label>
        ))}
      </div>
      <Help>Assessment: nothing is sent to Databricks or the client's database. Switch to Migration for the visit where the code is deployed and the data copied. Changing it saves right away.</Help>

      {phase === "data-migration" && (
        <label style={{ fontWeight: 400 }}>
          <input type="checkbox" checked={showProject} onChange={(e) => setShowProject(e.target.checked)} style={{ width: "auto", marginRight: 6 }} />
          Show the project settings ({s.source_label}, from the assessment and code migration)
        </label>
      )}
      {(phase !== "data-migration" || showProject) && (
        <Card>
          <h2>Project settings</h2>
          <div className="grid">
            <div>
              <label htmlFor="src">Source system *</label>
              <select id="src" value={s.source} onChange={(e) => patch({ source: e.target.value, transpiler: "auto" })}>
                {s.sources.map((x) => (
                  <option key={x.key} value={x.key}>{x.label}</option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="conv">Converter</label>
              <select id="conv" value={converterOptions.includes(s.transpiler) ? s.transpiler : "auto"} onChange={(e) => patch({ transpiler: e.target.value })}>
                {converterOptions.map((c) => (
                  <option key={c} value={c}>{convLabels[c]}</option>
                ))}
              </select>
              <p className="hint">{s.transpiler === "auto" ? s.converter_summary : "Fixed converter: no second attempt on files it can't convert."}</p>
            </div>
          </div>
          <details>
            <summary>Schema names in the converted code (optional)</summary>
            <Help>Rename source schemas in the converted code, e.g. <code>dbo</code> → <code>main.sales</code>. WishBridge fills in a sensible default; adjust it once the Databricks catalog is known.</Help>
            <table>
              <thead><tr><th>Source schema</th><th>Target catalog.schema</th><th /></tr></thead>
              <tbody>
                {[...s.schema_map, { source_schema: "", target: "" }].map((r, i) => (
                  <tr key={i}>
                    <td><input value={r.source_schema} onChange={(e) => { const rows = [...s.schema_map]; rows[i] = { ...(rows[i] ?? { target: "" }), source_schema: e.target.value }; patch({ schema_map: rows }); }} /></td>
                    <td><input value={r.target} onChange={(e) => { const rows = [...s.schema_map]; rows[i] = { ...(rows[i] ?? { source_schema: "" }), target: e.target.value }; patch({ schema_map: rows }); }} /></td>
                    <td>{i < s.schema_map.length && <button className="btn link" onClick={() => patch({ schema_map: s.schema_map.filter((_, j) => j !== i) })}>Remove</button>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
        </Card>
      )}

      {offline && <Alert>Databricks, source database and data-copy settings are not needed for the assessment. They appear here in the <b>Code migration</b> and <b>Data migration</b> phases.</Alert>}

      {(
        <Card>
          <h3 style={{ marginTop: 0 }}>Where is the warehouse going? <Help>Databricks, Snowflake and Microsoft Fabric are fully supported: convert, deploy, copy the data and compare. The others are a preview: Convert translates the SQL; creating tables, copying the data and scheduling come with each platform's connection.</Help></h3>
          <div className="row" style={{ alignItems: "center" }}>
            <select value={s.target} style={{ maxWidth: 280 }} onChange={(e) => saveNow({ target: e.target.value })} disabled={busy === "save"} aria-label="Target platform">
              {s.targets.map((t) => <option key={t.key} value={t.key}>{t.label}{t.status !== "supported" ? " (preview)" : ""}</option>)}
            </select>
            {targetInfo && <span className="muted">{targetInfo.note}</span>}
          </div>
        </Card>
      )}

      {otherTarget && targetInfo?.status === "supported" && (
        <Alert>
          <b>{targetInfo?.label}</b>: <b>Convert</b> translates the SQL code, stored procedures and functions, pipelines (as suspended tasks) and notebooks (their Spark SQL). <b>Deploy</b> creates them in {targetInfo?.label} through the connection below, and <b>Data migration</b> copies the data and compares it. Files marked for review need a look first; ETL jobs and packages are still rebuilt by hand.
        </Alert>
      )}

      {otherTarget && targetInfo?.status !== "supported" && (
        <Alert>
          <b>{targetInfo?.label} is a preview target.</b> <b>Convert</b> translates the SQL code; ETL jobs and packages, stored procedures and functions are listed for manual work.
          In <b>Data migration</b>, the tables are created in {targetInfo?.label} and the exported files are copied and compared through the connection below. Deploying and running the converted code stay on Databricks for now.
        </Alert>
      )}

      {otherTarget && !offline && (
        <Card>
          <h3 style={{ marginTop: 0 }}>Connection to {targetInfo?.label} <Help>Where the tables and data go. Nothing here is a password: the password or secret is asked for when you test or copy, and is never saved.</Help></h3>
          {connFields.map((f) => (
            <div key={f.key}>
              <label>{f.label}{f.required && " *"}</label>
              {f.choices ? (
                <select value={s.connection[f.key] || f.choices[0][0]} onChange={(e) => setConn(f.key, e.target.value)} aria-label={f.label}>
                  {f.choices.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                </select>
              ) : (
                <input value={s.connection[f.key] || ""} onChange={(e) => setConn(f.key, e.target.value)} aria-label={f.label} autoComplete="off" />
              )}
              {f.hint && <p className="hint">{f.hint}</p>}
            </div>
          ))}
          {canLive && (
            <>
              <label>Where the data is read from</label>
              <select value={live ? "live" : "files"} onChange={(e) => setData({ method: e.target.value as any })} aria-label="Where the data is read from">
                <option value="live">Straight from {s.source_label} (live connection)</option>
                <option value="files">Exported files (CSV or Parquet) on this computer</option>
              </select>
            </>
          )}
          {live ? (
            <>
              <h4 style={{ marginBottom: 4 }}>Connection to {s.source_label} (where the data is read from)</h4>
              {srcFields.map((f) => (
                <div key={f.key}>
                  <label>{f.label}{f.required && " *"}</label>
                  {f.choices ? (
                    <select value={(s.source_connection ?? {})[f.key] || f.choices[0][0]} onChange={(e) => setSrc(f.key, e.target.value)} aria-label={`${s.source_label} ${f.label}`}>
                      {f.choices.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                    </select>
                  ) : (
                    <input value={(s.source_connection ?? {})[f.key] || ""} onChange={(e) => setSrc(f.key, e.target.value)} aria-label={`${s.source_label} ${f.label}`} autoComplete="off" />
                  )}
                  {f.hint && <p className="hint">{f.hint}</p>}
                </div>
              ))}
              <div className="row" style={{ alignItems: "center", marginTop: 8 }}>
                <button className="btn" disabled={!!busy} onClick={() => run("sconn", async () => { await migration.saveFull(name, { source_connection: s.source_connection ?? {}, data: { ...s.data, method: "live" } }); return migration.testSourceConnection(name, secret); }, setSrcMsg)}>{busy === "sconn" ? "Testing…" : `Test connection to ${s.source_label}`}</button>
                {srcMsg && <span className={srcMsg.ok ? "ok" : "bad"} role="status">{srcMsg.ok ? "✅ " : "❌ "}{srcMsg.message}</span>}
              </div>
              <p className="hint">The tables are read one after the other and written to {targetInfo?.label}; nothing is stored on this computer. A Microsoft sign-in opens in your browser when this app runs on your computer; for a hosted app use the service principal.</p>
            </>
          ) : (
            <>
              <label>Folder with the exported files{s.target !== "databricks" ? " *" : ""}</label>
              <input value={s.data.files_root} onChange={(e) => setData({ files_root: e.target.value })} aria-label="Folder with the exported files" placeholder="e.g. D:/exports/my-warehouse" />
              <p className="hint">One sub-folder per table with .csv or .parquet files, on this computer. The sample project has a <b>data</b> folder like this.</p>
            </>
          )}
          {connSecret && (
            <>
              <label>{connSecret}</label>
              <input type="password" autoComplete="off" value={secret} onChange={(e) => setSecret(e.target.value)} aria-label={connSecret} />
              <p className="hint">Used for the test and the copy only; never saved.</p>
            </>
          )}
          <div className="row" style={{ alignItems: "center", marginTop: 8 }}>
            <button className="btn" disabled={!!busy} onClick={() => run("conn", async () => { await migration.saveFull(name, { connection: s.connection, data: { ...s.data, method: "files" } }); return migration.testConnection(name, secret); }, setConnMsg)}>{busy === "conn" ? "Testing…" : "Test connection"}</button>
            {connMsg && <span className={connMsg.ok ? "ok" : "bad"} role="status">{connMsg.ok ? "✅ " : "❌ "}{connMsg.message}</span>}
          </div>
        </Card>
      )}

      {!offline && !otherTarget && (
        <>
          <Help>Fill in each part; the next one appears when it is complete. Finished parts are saved when you press Next.</Help>
          {settled && (
            <Alert kind="ok">
              ✅ <b>Workspace and target</b> (from the code migration): {db.host} · <code>{db.catalog}.{db.schema}</code>
              <label style={{ fontWeight: 400 }}>
                <input type="checkbox" checked={changeTarget} onChange={(e) => setChangeTarget(e.target.checked)} style={{ width: "auto", marginRight: 6 }} /> Change the workspace or target
              </label>
            </Alert>
          )}
          {settled && !changeTarget && sourceBlock}
          {showTarget && (
            <>
              <h3>1 · Databricks workspace {wsOk && "✅"}</h3>
              <p className="hint">The client workspace this project migrates into.</p>
              <div className="row">
                <div style={{ flex: 3, minWidth: 260 }}>
                  <label htmlFor="prof">Workspace login *</label>
                  <select id="prof" value={db.profile} onChange={(e) => { setDb("profile", e.target.value); setWs(null); }} disabled={s.in_app}>
                    {names.map((n) => (
                      <option key={n} value={n}>{profileLabel(s, n)}</option>
                    ))}
                  </select>
                </div>
                <button className="btn" style={{ marginTop: 26 }} disabled={!!busy || !profile} onClick={() => run("ws", () => migration.workspace(name, db.profile), (w) => { setWs(w); setWsMsg(null); }, (m) => { setWs(null); setWsMsg({ ok: false, text: `Could not reach the workspace: ${m}` }); })}>
                  {busy === "ws" ? "Asking the workspace…" : "Load warehouses and catalogs"}
                </button>
              </div>
              {!profile && <Req>Required: choose a saved login, or sign in to the client's workspace below.</Req>}
              {profile?.valid === false && <Req>This login has expired: sign in again below.</Req>}
              <Note m={wsMsg} />
              {ws && ws.profile === db.profile && <Alert kind="ok">Connected as <b>{ws.user}</b> on <b>{ws.host}</b></Alert>}
              {otherWs && (
                <Alert kind="bad">
                  This project belongs to <b>{db.host}</b>, but the selected login is for <b>{profile?.host}</b>. Pick the login for the project's workspace, or move the project to the selected one.{" "}
                  <button className="btn" onClick={() => saveNow({ databricks: { profile: db.profile, host: profile?.host } })}>Move this project to {profile?.host}</button>
                </Alert>
              )}
              {s.in_app ? (
                <Help>The Databricks app works in its own workspace, with its own identity. Signing in to another workspace: {s.laptop_only.toLowerCase()}.</Help>
              ) : (
                <details>
                  <summary>Connect to another workspace (sign in)</summary>
                  <Help>Opens a browser on this computer to sign in. The login is saved in this user's ~/.databrickscfg; WishBridge never sees the password.</Help>
                  <div className="row">
                    <div style={{ flex: 3 }}><label>Workspace URL *</label><input value={signHost} placeholder="https://adb-1234567890.12.azuredatabricks.net" onChange={(e) => setSignHost(e.target.value)} /></div>
                    <div style={{ flex: 2 }}><label>Profile name *</label><input value={signProfile} placeholder="CLIENT_ACME" onChange={(e) => setSignProfile(e.target.value)} /></div>
                    <button className="btn" style={{ marginTop: 26 }} disabled={!!busy || !signHost.trim().toLowerCase().startsWith("https://") || !signProfile.trim()}
                      onClick={() => run("sign", () => migration.signIn(name, signHost, signProfile), (r) => { setSignMsg({ ok: true, text: r.message }); patch({ profiles: r.profiles }); setDb("profile", signProfile.trim()); }, (m) => setSignMsg({ ok: false, text: m }))}>
                      {busy === "sign" ? "Finish signing in in the browser window…" : "Sign in"}
                    </button>
                  </div>
                  {signHost.trim() && !signHost.trim().toLowerCase().startsWith("https://") && <Req>The workspace URL starts with https://</Req>}
                  <Note m={signMsg} />
                </details>
              )}
              {!wsOk ? (
                <p className="hint">The next part appears here when this one is filled in.</p>
              ) : (
                <>
                  <h3>2 · Target in Databricks {targetOk && "✅"}</h3>
                  <p className="hint">Converted objects and the copied data go into this test schema.</p>
                  <div className="grid">
                    <div>
                      {ws && ws.warehouses.length ? (
                        <>
                          <label>SQL warehouse</label>
                          <select value={db.warehouse_id} onChange={(e) => setDb("warehouse_id", e.target.value)}>
                            <option value="">(first running warehouse)</option>
                            {ws.warehouses.map((w) => (
                              <option key={w.id} value={w.id}>{w.name} · {w.state}</option>
                            ))}
                          </select>
                        </>
                      ) : (
                        <>
                          <label>SQL warehouse ID</label>
                          <input value={db.warehouse_id} onChange={(e) => setDb("warehouse_id", e.target.value)} />
                          <p className="hint">Leave blank to use the first running warehouse.</p>
                        </>
                      )}
                    </div>
                    <div>
                      {cats.length ? (
                        <>
                          <label>Catalog *</label>
                          <select value={newCat ? NEW_CATALOG : cats.includes(db.catalog) ? db.catalog : NEW_CATALOG}
                            onChange={(e) => { if (e.target.value === NEW_CATALOG) { setNewCat(true); setDb("catalog", cats.includes(db.catalog) ? "" : db.catalog); } else { setNewCat(false); setDb("catalog", e.target.value); } }}>
                            {[...cats, NEW_CATALOG].map((c) => (
                              <option key={c} value={c}>{c}</option>
                            ))}
                          </select>
                          {(newCat || !cats.includes(db.catalog)) && (
                            <>
                              <label>New catalog name *</label>
                              <input value={db.catalog} placeholder="e.g. wishbridge_demo" onChange={(e) => setDb("catalog", e.target.value.trim())} />
                              {db.catalog && <p className="hint"><code>{db.catalog}</code> is created in Databricks when you press <b>Next</b> (needs the CREATE CATALOG permission).</p>}
                            </>
                          )}
                        </>
                      ) : (
                        <>
                          <label>Catalog *</label>
                          <input value={db.catalog} onChange={(e) => setDb("catalog", e.target.value.trim())} />
                          <Help>An existing catalog, or a new name – WishBridge creates it when you press Next.</Help>
                        </>
                      )}
                      {!db.catalog.trim() ? <Req>Required: the Databricks catalog.</Req> : !catOk ? <Req>Catalog names use letters, digits and _ only.</Req> : null}
                    </div>
                    <div>
                      <label>Test schema *</label>
                      <input value={db.schema} onChange={(e) => setDb("schema", e.target.value)} />
                      <Help>An existing schema or a new name – WishBridge creates it when you press Next.</Help>
                      {!db.schema.trim() ? <Req>Required: the test schema.</Req> : !schemaOk ? <Req>Schema names use letters, digits and _ only.</Req> : null}
                    </div>
                  </div>
                  <label>What to deploy</label>
                  <select value={s.scope} onChange={(e) => patch({ scope: e.target.value })}>
                    <option value="all">Everything</option>
                    <option value="recommended">Only what belongs on Databricks (fit check)</option>
                  </select>
                  <Help>The fit check (run with Analyze) marks application logic to keep on the source and objects Databricks does not need. "Only what belongs" leaves those out of deploy.</Help>
                  {prod && <Req>This looks like a production schema - use a test schema. WishBridge will not deploy there.</Req>}

                  {sourceBlock}
                </>
              )}
            </>
          )}
        </>
      )}

      {phase !== "data-migration" && (
        <details>
          <summary>AI suggestions and estimates</summary>
          <label style={{ fontWeight: 400 }}><input type="checkbox" checked={s.autofix.ai} onChange={(e) => patch({ autofix: { ...s.autofix, ai: e.target.checked } })} style={{ width: "auto", marginRight: 6 }} /> Ask Claude for fix suggestions during convert (needs ANTHROPIC_API_KEY; sends code, not data)</label>
          <label style={{ fontWeight: 400 }}><input type="checkbox" checked={s.autofix.assist} onChange={(e) => patch({ autofix: { ...s.autofix, assist: e.target.checked } })} style={{ width: "auto", marginRight: 6 }} /> Fix code may ask Claude to fix a file (only when the client agreed that their code may be sent to Claude; never data)</label>
          <label>Claude model</label>
          <input value={s.autofix.model} onChange={(e) => patch({ autofix: { ...s.autofix, model: e.target.value } })} />
          <label>Hours per open item</label>
          <input type="number" step={0.25} value={s.hours_per_issue} onChange={(e) => patch({ hours_per_issue: Number(e.target.value) })} />
        </details>
      )}

      {errors.length > 0 && errors.map((e, i) => (<Alert key={i} kind="bad">{e}</Alert>))}
      {errors.length > 0 && ready && <AiProblemPanel name={name} page="Settings" problems={errors} />}
      {ready && problems.length > 0 && <Req>Fill in the fields marked * (see the red notes above) before going on.</Req>}
      {ready && (
        <div className="row" style={{ margin: "14px 0" }}>
          <button className="btn primary" disabled={problems.length > 0 || busy === "next"} onClick={next} title="Checks and saves the settings and opens the next step.">
            {busy === "next" ? (offline ? "Saving…" : "Checking the workspace, catalog and SQL warehouse…") : nextLabel}
          </button>
        </div>
      )}
    </>
  );
}
