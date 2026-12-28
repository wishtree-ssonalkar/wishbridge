import { useEffect, useState } from "react";
import { api, CodeInfo, migration, ProjectRow, SystemState } from "../api/client";
import { Alert, Card, Pill, Tabs, Help } from "../components/ui";
import { go, useLoad } from "../hooks";

export type Goal = "assessment" | "code-migration" | "data-migration";
export const GOALS: Record<Goal, { icon: string; title: string; start: string; text: string[]; appText?: string[] }> = {
  assessment: {
    icon: "🔍",
    title: "Assessment",
    start: "Start an assessment",
    text: [
      "At the client, offline (nothing goes to Databricks):",
      "Open the client's code folder, or read the tables and code straight from their database (read-only, no data)",
      "Check it really is a data warehouse, size it and convert it",
      "Share everything as one zip",
    ],
    appText: [
      "Assess the client's code:",
      "Upload the code as a zip (a local folder or the database: on the laptop)",
      "Check it really is a data warehouse, size it and convert it",
      "Everything as one zip (the code is processed in this workspace)",
    ],
  },
  "code-migration": {
    icon: "🧩",
    title: "Code migration",
    start: "Start a code migration",
    text: [
      "Move the code to Databricks:",
      "Usually starts from the assessment zip",
      "Needs the client's Databricks workspace",
      "Create the tables and code there, check them, fix what is left",
    ],
  },
  "data-migration": {
    icon: "🚚",
    title: "Data migration",
    start: "Start a data migration",
    text: [
      "Move the data to Databricks:",
      "On the project whose code migration is done",
      "Needs the client's database reachable from Databricks (or exported files)",
      "Map the tables, copy the data, prove it matches",
    ],
  },
};

type Way = "folder" | "codezip" | "gitrepo" | "new" | "package";
// The ways to start, per goal: the same as the original WishBridge screens.
const START: Record<Goal, Record<string, Way>> = {
  assessment: { "Open a folder": "folder", "Upload the code (zip)": "codezip", "Connect a Git repo": "gitrepo", "Start from the database": "new" },
  "code-migration": { "Open the assessment zip": "package", "Open a project": "folder", "Create new": "new" },
  "data-migration": { "Open the code migration project": "folder", "Data only: tables already in Databricks": "new" },
};

export const projectPath = (name: string) => `/project/${encodeURIComponent(name)}`;

// ------------------------------------------------------------------ the landing page: What do you want to do?

export function Scm({ goal: asked }: { goal: Goal | "" | "system" }) {
  const sys = useLoad(() => api.system());
  const [state, setState] = useState<SystemState | null>(null);
  const [skip, setSkip] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (sys.data) setState(sys.data);
  }, [sys.data]);
  // while an install runs in the background, look at its progress
  useEffect(() => {
    if (!state?.installing) return;
    const t = window.setInterval(() => api.system().then(setState).catch(() => undefined), 3000);
    return () => window.clearInterval(t);
  }, [state?.installing]);
  const app = state?.app ?? false;
  const ready = !!state && ((state.checked && state.ready) || skip);
  const goal: Goal | "" = asked === "system" ? "" : asked;
  // Step 0 is a page of its own: until the computer is ready (or on request) only the system check is shown
  if (state && (asked === "system" || !ready)) {
    return (
      <>
        <p className="eyebrow">Step 0</p>
        <h1>🩺 System check</h1>
        <Help>Checks that this computer (or the app) has everything WishBridge needs, before you start.</Help>
        {error && <Alert kind="bad">{error}</Alert>}
        <SystemCheck state={state} onState={setState} onError={setError} skip={skip} onSkip={setSkip} />
        {ready && <div className="row" style={{ margin: "14px 0" }}><a className="btn primary" href="#/migrate">Continue: choose what to do →</a></div>}
      </>
    );
  }
  return (
    <>
      <p className="eyebrow">1 · Migrate</p>
      <h1>🌉 WishBridge</h1>
      {error && <Alert kind="bad">{error}</Alert>}
      {state && <p className="muted">{app ? "✅ Running in Databricks" : "✅ This computer is ready"} · <a href="#/migrate/system">System check</a></p>}
      <h2 style={{ marginTop: 20 }}>What do you want to do?</h2>
      {app && (
        <details>
          <summary className="muted" style={{ cursor: "pointer" }}>Running in the Databricks workspace</summary>
          <p className="muted">

          </p>
        </details>
      )}
      <GoalCards goal={goal} app={app} />
      {!goal && (
        <details open style={{ marginTop: 14 }}>
          <summary className="muted" style={{ cursor: "pointer" }}>How it works</summary>
          <p className="muted">Choose what you want to do, then open or start a project.</p>
          <p className="muted">1. open the warehouse code · 2. fill in the settings · 3. analyze (is it a warehouse? how big?) · 4. convert and deploy · 5. copy the data and reconcile · 6. share the report.</p>
        </details>
      )}
      {goal && (
        <Intake goal={goal} app={app} locked={!ready} />
      )}
    </>
  );
}

function GoalCards({ goal, app }: { goal: Goal | ""; app: boolean }) {
  const { data: me } = useLoad(() => api.me());
  const keys = (Object.keys(GOALS) as Goal[]).filter((k) => !me || me.modules.includes(k));
  return (
    <div className="tiles">
      {keys.map((k) => {
        const g = GOALS[k];
        const text = app && g.appText ? g.appText : g.text;
        const chosen = goal === k;
        return (
          <div key={k} className="tile" style={chosen ? { borderColor: "var(--accent)" } : undefined}>
            <a href={`#/migrate/${k}`} style={{ color: "inherit", textDecoration: "none" }}>
              <h2>
                {g.icon} {g.title} {chosen && "✅"}
              </h2>
            </a>
            <p className="muted" style={{ margin: 0 }}>{text[0]}</p>
            <ul>
              {text.slice(1).map((t) => (
                <li key={t}>{t}</li>
              ))}
            </ul>
            <div className="go">
              <span />
              <a className="open" href={`#/migrate/${k}`}>{chosen ? "Selected" : g.start + " →"}</a>
            </div>
          </div>
        );
      })}
    </div>
  );
}

// ------------------------------------------------------------------ step 0: system check

function SystemCheck({ state, onState, onError, skip, onSkip }: { state: SystemState | null; onState: (s: SystemState) => void; onError: (e: string) => void; skip: boolean; onSkip: (b: boolean) => void }) {
  const [busy, setBusy] = useState(false);
  const [showAll, setShowAll] = useState(false);
  async function run(call: () => Promise<SystemState>) {
    setBusy(true);
    onError("");
    try {
      onState(await call());
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  if (!state) return <p className="muted">Checking…</p>;
  const missing = state.items.filter((i) => !i.ok);
  const GROUP: Record<string, string> = { databricks: "Databricks", snowflake: "Snowflake", fabric: "Microsoft Fabric", bigquery: "BigQuery", redshift: "Redshift" };
  const groups = Array.from(new Set(state.items.map((i) => i.group || "databricks")));
  const readyFor = groups.filter((g) => state.items.filter((i) => (i.group || "databricks") === g).every((i) => i.ok)).map((g) => GROUP[g] ?? g);
  return (
    <Card>
      <div className="row">
        <b>{state.app ? "App check" : "Step 0 · System check"}</b>
        <span className="spacer" />
        {!state.checked && !state.app && (
          <button className="btn primary" disabled={busy} onClick={() => run(api.systemCheck)}>
            {busy ? "Checking…" : "🔍 Check this computer"}
          </button>
        )}
        {state.checked && (
          <button className="btn" disabled={busy || !!state.installing} onClick={() => run(api.systemCheck)}>
            Check again
          </button>
        )}
      </div>
      {!state.checked && !state.app && <Help>Check that this computer has what WishBridge needs before opening a project.</Help>}
      {state.installing && <Alert kind="info">⏳ Installing in the background: {state.installing}</Alert>}
      {state.checked && !state.installing && (missing.length === 0 ? <Alert kind="ok">{state.app ? "✅ Running in Databricks" : "✅ This computer is ready"}</Alert> : !state.app && state.ready ? <Alert kind="ok">✅ This computer is ready for: {readyFor.join(", ")}. What is missing below is only needed for those other targets.</Alert> : <Alert kind="bad">{state.app ? "The app is missing access: " : "Missing: "}{missing.map((m) => m.name).join(", ")}</Alert>)}
      {state.checked && (
        <>
          <button className="btn link" onClick={() => setShowAll(!showAll)}>
            {showAll || missing.length ? "Hide details" : "Show details"}
          </button>
          {(showAll || missing.length > 0) &&
            state.items.map((i) => (
              <div key={i.key} style={{ margin: "6px 0" }}>
                {i.ok ? "✅" : "❌"} <b>{i.name}</b> {state.items.some((x) => x.group && x.group !== "databricks") && <span className="muted">[{GROUP[i.group || "databricks"] ?? i.group}]</span>} {i.version && <code>{i.version}</code>} <span className="muted">– {i.detail}</span>
                {!i.ok && i.fix && <pre style={{ margin: "4px 0 0", whiteSpace: "pre-wrap" }}>{i.fix}</pre>}
              </div>
            ))}
        </>
      )}
      {!state.app && missing.length > 0 && !state.installing && (
        <div className="row" style={{ marginTop: 10 }}>
          <button className="btn primary" disabled={busy} onClick={() => run(api.systemInstall)}>
            ⬇ Install missing
          </button>
          <label style={{ margin: 0 }}>
            <input type="checkbox" checked={skip} onChange={(e) => onSkip(e.target.checked)} style={{ width: "auto", marginRight: 6 }} />
            Continue anyway – steps that need the missing tools will be skipped
          </label>
        </div>
      )}
    </Card>
  );
}

// ------------------------------------------------------------------ open or start a project

function Intake({ goal, app, locked }: { goal: Goal; app: boolean; locked: boolean }) {
  const ways = START[goal];
  const [way, setWay] = useState<string>(Object.keys(ways)[0]);
  useEffect(() => setWay(Object.keys(ways)[0]), [goal]); // eslint-disable-line react-hooks/exhaustive-deps
  const mode = ways[way] ?? ways[Object.keys(ways)[0]];
  const g = GOALS[goal];
  return (
    <>
      <h2 style={{ marginTop: 24 }}>
        {g.icon} {g.title}
      </h2>
      {locked && <Alert kind="info">🔒 Opening a project is available once the system check is done and the computer is ready.</Alert>}
      <Card>
        <Tabs tabs={Object.fromEntries(Object.keys(ways).map((k) => [k, k])) as Record<string, string>} value={way} onChange={setWay} />
        <fieldset disabled={locked} style={{ border: 0, padding: 0, margin: 0 }}>
          {mode === "folder" && <FolderWay goal={goal} app={app} />}
          {mode === "codezip" && <ZipWay goal={goal} />}
          {mode === "gitrepo" && <GitWay goal={goal} />}
          {mode === "package" && <PackageWay goal={goal} />}
          {mode === "new" && <NewWay goal={goal} app={app} />}
        </fieldset>
      </Card>
      <ProjectList goal={goal} locked={locked} />
    </>
  );
}

async function openProject(name: string, goal: Goal) {
  await migration.setPhase(name, goal);
  go(projectPath(name));
}

function ProjectList({ goal, locked }: { goal: Goal; locked: boolean }) {
  const { data, error } = useLoad(() => api.projects());
  const rows: ProjectRow[] = (data ?? []).filter((p) => (p.phase || "assessment") === goal || p.saved_only);
  const others = (data ?? []).filter((p) => !rows.includes(p));
  const [more, setMore] = useState(false);
  const list = more ? [...rows, ...others] : rows;
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  async function open(p: ProjectRow) {
    setBusy(p.name);
    setErr("");
    try {
      await openProject(p.name, goal);
    } catch (e) {
      setErr((e as Error).message);
      setBusy("");
    }
  }
  return (
    <details style={{ marginTop: 20 }}>
      <summary style={{ cursor: "pointer" }}><b>Projects</b> <span className="muted">({rows.length}{others.length ? ` of ${rows.length + others.length}` : ""})</span></summary>
      {others.length > 0 && (
        <button className="btn link" onClick={() => setMore(!more)}>
          {more ? "Only this kind" : `Show all (${others.length} more)`}
        </button>
      )}
      {(error || err) && <Alert kind="bad">{error || err}</Alert>}
      {data && list.length === 0 && <p className="muted">No projects yet: open or start one above.</p>}
      <table style={{ marginTop: 8 }}>
        <tbody>
          {list.map((p) => (
            <tr key={p.name}>
              <td><button className="btn link" disabled={locked || !!busy} onClick={() => open(p)}>{busy === p.name ? "Opening…" : p.name}</button></td>
              <td className="muted">{[p.source, p.phase, p.status === "done" ? "last run done" : p.status === "running" ? "running" : "", p.saved_only ? "saved in workspace" : ""].filter(Boolean).join(" · ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}

// -- Open a folder: a WishBridge project opens, any other folder of code gets a project

function FolderWay({ goal, app }: { goal: Goal; app: boolean }) {
  const [path, setPath] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [code, setCode] = useState<CodeInfo | null>(null);
  if (code) return <CreateFromCode goal={goal} code={code} onBack={() => setCode(null)} />;
  if (app) return <VolumeWay goal={goal} />;
  async function browse() {
    setBusy(true);
    setError("");
    setNote("");
    try {
      const r = await api.pickFolder(path);
      if (r.path) setPath(r.path);
      else if (r.note) setNote(r.note);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function open() {
    setBusy(true);
    setError("");
    try {
      const r = await api.openFolder(path);
      if (r.kind === "project") await openProject(r.project.name, goal);
      else setCode(r.code);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      {error && <Alert kind="bad">{error}</Alert>}
      {note && <Alert kind="info">{note}</Alert>}
      <div className="row" style={{ marginBottom: 6 }}>
        <button className="btn" disabled={busy} onClick={browse} title="Opens the folder window of this computer, so the path does not have to be typed or pasted.">
          📁 Browse for the folder…
        </button>
      </div>
      <label htmlFor="folder">Project or client code folder</label>
      <input id="folder" type="text" value={path} placeholder={String.raw`C:\WishBridge\Assessments\acme-dw  or  C:\client-repo`} onChange={(e) => setPath(e.target.value)} />
      <Help>A WishBridge project opens directly. Any other folder of SQL/ETL code (a repository, a Visual Studio database project, an export) gets a project created for it. WishBridge only reads the folder.</Help>
      <button className="btn primary" disabled={busy || !path.trim()} onClick={open}>
        {busy ? "Opening…" : "Open"}
      </button>
    </>
  );
}

// -- In the Databricks app: code kept in a Unity Catalog volume

function VolumeWay({ goal }: { goal: Goal }) {
  const [info, setInfo] = useState<{ volume: string; folders: string[]; note?: string } | null>(null);
  const [path, setPath] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [code, setCode] = useState<CodeInfo | null>(null);
  useEffect(() => { api.volumeInfo().then(setInfo).catch((e) => setError(e.message)); }, []);
  if (code) return <CreateFromCode goal={goal} code={code} onBack={() => setCode(null)} />;
  async function open() {
    setBusy(true);
    setError("");
    try {
      setCode(await api.openVolumeFolder(path.trim()));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      {error && <Alert kind="bad">{error}</Alert>}
      <Help>The app runs in Databricks, so it cannot see folders on your computer. Put the client's code in a Unity Catalog volume (Catalog → your volume → Upload), then open it here. WishBridge only reads the folder.</Help>
      {info?.volume && <p className="hint">Folders put in <code>{info.volume}</code> are listed below.</p>}
      {info?.note && <Alert kind="info">{info.note}</Alert>}
      {info && info.folders.length > 0 && (
        <>
          <label htmlFor="vfolder">Code folder in the workspace</label>
          <select id="vfolder" value={info.folders.includes(path) ? path : ""} onChange={(e) => setPath(e.target.value)}>
            <option value="">Choose a folder…</option>
            {info.folders.map((f) => <option key={f}>{f}</option>)}
          </select>
        </>
      )}
      <label htmlFor="vpath">…or a volume path</label>
      <input id="vpath" type="text" value={path} placeholder="/Volumes/workspace/wishbridge/projects/acme-dw-code" onChange={(e) => setPath(e.target.value)} />
      <p className="hint">The app can read a volume only if it has been given access to it. The projects volume above always works.</p>
      <button className="btn primary" disabled={busy || !path.trim()} onClick={open}>
        {busy ? "Copying the code…" : "Open the code"}
      </button>
    </>
  );
}

function ZipWay({ goal }: { goal: Goal }) {
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [code, setCode] = useState<CodeInfo | null>(null);
  if (code) return <CreateFromCode goal={goal} code={code} onBack={() => setCode(null)} />;
  async function get() {
    setBusy(true);
    setError("");
    try {
      setCode(await api.codeFromZip(file!));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      {error && <Alert kind="bad">{error}</Alert>}
      <Help>A zip of the client's code folder (SQL scripts, SSIS packages, a database project…). WishBridge unpacks it and creates the project, the same as opening the folder. Works on the laptop and in the Databricks app.</Help>
      <label htmlFor="zip">Client code (.zip)</label>
      <input id="zip" type="file" accept=".zip" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
      <p className="hint">Up to 200 MB.</p>
      <button className="btn primary" disabled={busy || !file} onClick={get}>
        {busy ? "Looking at the code…" : "Open the code"}
      </button>
    </>
  );
}

function GitWay({ goal }: { goal: Goal }) {
  const [url, setUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [code, setCode] = useState<CodeInfo | null>(null);
  if (code) return <CreateFromCode goal={goal} code={code} onBack={() => setCode(null)} />;
  async function get() {
    setBusy(true);
    setError("");
    try {
      setCode(await api.codeFromGit(url, branch, token));
      setToken("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      {error && <Alert kind="bad">{error}</Alert>}
      <Help>The client's code from a Git repository (GitHub or any https Git server): WishBridge fetches the branch, then creates the project the same as for a zip. Works on the laptop and in the app.</Help>
      <label htmlFor="url">Repository address</label>
      <input id="url" type="text" placeholder="https://github.com/acme/dw-code" value={url} onChange={(e) => setUrl(e.target.value)} />
      <label htmlFor="branch">Branch (empty = the default branch)</label>
      <input id="branch" type="text" value={branch} onChange={(e) => setBranch(e.target.value)} />
      <label htmlFor="token">Access token (private repositories only)</label>
      <input id="token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} />
      <Help>A token with read access to this repository. Used once to fetch the code; not saved.</Help>
      <button className="btn primary" disabled={busy || !url.trim()} onClick={get}>
        {busy ? "Getting the code…" : "Get the code"}
      </button>
    </>
  );
}

function PackageWay({ goal }: { goal: Goal }) {
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function open() {
    setBusy(true);
    setError("");
    try {
      const o = await migration.openZip(file!);
      await openProject(o.name, goal);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }
  return (
    <>
      {error && <Alert kind="bad">{error}</Alert>}
      <Help>The zip saved by the assessment (<i>Assess and save everything</i>) on any computer. It becomes a project here, ready to migrate.</Help>
      <label htmlFor="pkg">Package (.zip)</label>
      <input id="pkg" type="file" accept=".zip" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
      <div style={{ marginTop: 14 }}>
        <button className="btn primary" disabled={!file || busy} onClick={open}>
          {busy ? "Opening…" : "Open package"}
        </button>
      </div>
    </>
  );
}

// -- Start from the database / Create new / Data only: a project with no code yet

function NewWay({ goal, app }: { goal: Goal; app: boolean }) {
  const sources = useLoad(() => api.sources());
  const [name, setName] = useState("");
  const [source, setSource] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!source && sources.data?.length) setSource(sources.data[0].key);
  }, [sources.data, source]);
  async function create() {
    setBusy(true);
    setError("");
    try {
      const p = await api.blankProject(name, source, goal);
      go(projectPath(p.name));
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }
  return (
    <>
      {error && <Alert kind="bad">{error}</Alert>}
      {goal === "assessment" && app && <Help>Reading the client's database works on the laptop only (it needs the SQL Server driver and a route to the database). Here, create the project and add the code with Upload the code (zip).</Help>}
      {goal === "assessment" && !app && <Help>No code folder? Create the project here, then read the tables and code straight from the client's database in Code › Read from the database (read-only, no data).</Help>}
      {goal === "data-migration" && <Help>Only when the tables already exist in Databricks (created outside WishBridge). Then give the workspace, the schema the tables are in, and where the data comes from in Settings, and map the tables. Otherwise open the code migration project instead.</Help>}
      <label htmlFor="pname">Project name</label>
      <input id="pname" type="text" placeholder="acme-dw" value={name} onChange={(e) => setName(e.target.value)} />
      <label htmlFor="psource">Source system</label>
      <select id="psource" value={source} onChange={(e) => setSource(e.target.value)}>
        {sources.data?.map((s) => (
          <option key={s.key} value={s.key}>
            {s.label}
          </option>
        ))}
      </select>
      <div style={{ marginTop: 14 }}>
        <button className="btn primary" disabled={busy || !name.trim() || !source} onClick={create}>
          {busy ? "Creating…" : "Create project"}
        </button>
      </div>
    </>
  );
}

// -- Code found: create the project for it

function CreateFromCode({ goal, code, onBack }: { goal: Goal; code: CodeInfo; onBack: () => void }) {
  const sources = useLoad(() => api.sources());
  const [name, setName] = useState(code.suggested_name);
  const [source, setSource] = useState(code.source);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function create() {
    setBusy(true);
    setError("");
    try {
      const p = await api.createProject(code.code_id, name, source);
      await openProject(p.name, goal);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }
  return (
    <>
      <h3>Create a project for this code</h3>
      {error && <Alert kind="bad">{error}</Alert>}
      <Alert kind="ok">
        <b>{code.name}</b> is client code, not a WishBridge project yet: <b>{code.files}</b> code files ({code.sql_files} SQL). WishBridge only reads it; the project and everything it produces go in a separate folder.
      </Alert>
      <p className="muted">
        Detected source system: <b>{sources.data?.find((s) => s.key === code.source)?.label ?? code.source}</b> ({code.confidence} confidence). {code.reason}
      </p>
      {code.databases.length > 0 && <p className="muted">The code holds {code.databases.length} databases: {code.databases.map((d) => `${d.name} (${d.files} files)`).join(", ")}. One project is created for everything.</p>}
      <label htmlFor="source">Source system</label>
      <select id="source" value={source} onChange={(e) => setSource(e.target.value)}>
        {sources.data?.map((s) => (
          <option key={s.key} value={s.key}>
            {s.label}
          </option>
        ))}
      </select>
      <label htmlFor="name">Project name</label>
      <input id="name" type="text" value={name} onChange={(e) => setName(e.target.value)} />
      <div className="row" style={{ marginTop: 14 }}>
        <button className="btn primary" disabled={busy || !name.trim() || !source} onClick={create}>
          {busy ? "Creating…" : "Create project"}
        </button>
        <button className="btn" disabled={busy} onClick={onBack}>
          Cancel
        </button>
      </div>
    </>
  );
}
