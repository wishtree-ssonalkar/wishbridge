import { useState } from "react";
import { api, migration, Overview, RunStatus } from "../../api/client";
import { RunProgress } from "../../components/RunProgress";
import { Alert, Card, Stat, Tabs, Help } from "../../components/ui";
import { useRunStatus } from "../../hooks";
import { CodeFilesPanel } from "./CodeFilesPanel";
import { DatabasePanel } from "./DatabasePanel";
import { DataView } from "./DataView";
import { AiProblemPanel } from "./AiAssist";
import { FixPanel } from "./FixPanel";
import { LoadBehaviorPanel } from "./LoadBehaviorPanel";
import { SchedulePanel } from "./SchedulePanel";
import { SettingsForm } from "./SettingsForm";
import { SharePanel } from "./SharePanel";
import { useLoad } from "../../hooks";

export type StepKey = "settings" | "code" | "run" | "data" | "results" | "download" | "fix" | "send";
type Flags = { settingsDone: boolean; fixDone: boolean; sent: boolean };

/** The steps of a phase, their order and labels: the same as the original WishBridge screens. */
export function stepsFor(o: Overview) {
  const labels: Record<StepKey, string> = {
    settings: "Settings",
    code: "Code",
    run: "Run",
    data: "Map the data",
    results: o.phase === "code-migration" ? "Deployment report" : o.phase === "data-migration" ? "Data report" : "Report",
    download: "Download reports",
    fix: "Fix code",
    send: "Share the zip",
  };
  let order: StepKey[];
  if (o.phase === "assessment") order = ["settings", "code", "run", "results", "download", ...(o.from_package ? (["fix"] as StepKey[]) : []), "send"];
  else if (o.phase === "code-migration") {
    const fixFirst = o.converted;
    order = fixFirst ? ["fix", "settings", "run", "results", "download"] : ["settings", "code", "run", "results", "download", "fix"];
    if (fixFirst) labels.run = "Deploy";
  } else order = ["settings", "data", "results", "download"];
  return { order, labels };
}

export function stepState(o: Overview, flags: Flags, running: boolean) {
  const { order } = stepsFor(o);
  const done: Record<StepKey, boolean> = {
    settings: flags.settingsDone || o.has_results,
    code: o.has_code,
    run: o.has_results && !running,
    data: o.load.executed && !running,
    results: (o.phase === "data-migration" ? o.load.executed : o.has_results) && !running,
    fix: flags.fixDone || o.deployed,
    send: flags.sent,
    download: false,
  };
  const reachable = (key: StepKey): boolean => {
    if (running) return key === "run" || key === "data";
    if (key === "results" || key === "download") {
      if (o.phase === "data-migration") return done.settings && (o.load.executed || Object.keys(o.reconcile).length > 0);
      return done.settings && done.code && done.run;
    }
    if (key === "fix") {
      if (order[0] === "fix") return o.converted;
      return o.converted && done.settings && done.code;
    }
    if (key === "send") return o.package && done.settings && done.code && done.run;
    return order.slice(0, order.indexOf(key)).every((k) => done[k]);
  };
  return { done, reachable };
}

export function Next({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <div className="row" style={{ margin: "12px 0" }}>
      <button className="btn primary" onClick={onClick}>{label}</button>
    </div>
  );
}

// ------------------------------------------------------------------ Settings

export function SettingsStep({ o, next, onNext, reload }: { o: Overview; next: string; onNext: () => void; reload: () => void }) {
  return (
    <>
      <h2>Settings</h2>
      <SettingsForm name={o.name} nextLabel={`Next: ${next} →`} onNext={onNext} onChanged={reload} />
    </>
  );
}

// ------------------------------------------------------------------ Code

export function CodeStep({ o, reload, onNext }: { o: Overview; reload: () => void; onNext: () => void }) {
  const [tab, setTab] = useState<"files" | "database">(o.code_from_database ? "database" : "files");
  return (
    <>
      <Tabs tabs={{ files: "📁 Code files", database: "🗄 Read from the database" }} value={tab} onChange={setTab} />
      {tab === "files" && <CodeFilesPanel name={o.name} onChanged={reload} fromDb={o.code_from_database || !o.has_code} />}
      {tab === "database" && <DatabasePanel name={o.name} onChanged={reload} />}
      {o.has_code ? <Next label="Next: run →" onClick={onNext} /> : <Alert>No code yet. Add files above, or copy them into the project's input folder.</Alert>}
    </>
  );
}

// ------------------------------------------------------------------ Run

export function RunStep({ o, reload, onNext }: { o: Overview; reload: () => void; onNext: () => void }) {
  const { status, setStatus, error: statusError } = useRunStatus(o.name, reload);
  const [error, setError] = useState("");
  const [analyze, setAnalyze] = useState(true);
  const [convert, setConvert] = useState(true);
  const [ai, setAi] = useState(o.ai_enabled);
  const [deploy, setDeploy] = useState(true);
  const [recreate, setRecreate] = useState(false);
  const [report, setReport] = useState(true);
  const [again, setAgain] = useState(false);
  const [pw, setPw] = useState("");
  const other = !!o.target_label && o.target_label !== "Databricks"; // another platform: the deploy runs on its own connection and needs its password
  const running = status?.state === "running" || o.running;
  const fromAssessment = o.phase === "code-migration" && o.converted;

  async function start(call: () => Promise<RunStatus>) {
    setError("");
    try {
      setStatus(await call());
    } catch (e) {
      setError((e as Error).message);
    }
  }
  const last = status && (status.state === "done" || status.state === "interrupted") && !running ? status : null;
  return (
    <>
      {(error || statusError) && <Alert kind="bad">{error || statusError}</Alert>}
      {running ? (
        <h2>Running…</h2>
      ) : o.phase === "assessment" ? (
        <Card>
          <h2>First run: assess the code and save everything</h2>
          <p>One button does it all, on this computer only (nothing goes to the client's database):</p>
          <ol>
            <li><b>Describe</b> the code: what is there and whether it really is a data warehouse.</li>
            <li><b>Analyze</b> it: size, complexity and effort.</li>
            <li><b>Convert</b> it to Databricks.</li>
            <li>Write the <b>report</b> and the <b>code overview</b>.</li>
            <li>Save <b>everything in one zip</b>: the code before and after conversion, the report, the code overview, the list of open items and <b>dummy data</b> – 5 made-up rows per table, built from the column types only (no client data).</li>
          </ol>
          <Help>Nothing needs to be fixed now. A step that cannot run here is noted and skipped; the rest still runs.</Help>
          <button className="btn primary" onClick={() => start(() => api.run(o.name))}>▶ Assess and save everything</button>
        </Card>
      ) : fromAssessment ? (
        <Card>
          <h2>Deploy to {other ? o.target_label : "Databricks"}</h2>
          {other
            ? <p>The code was analyzed and converted. This creates the tables, procedures, functions and pipeline tasks in {o.target_label} (the database and schema of Settings), using the converted code <b>and every hand fix from Fix code</b>. Pipeline tasks are created suspended: nothing runs until you switch them on.</p>
            : <p>The code was analyzed and converted in the assessment. This creates the tables and code in <code>{o.target}</code>, using the converted code <b>and every hand fix from Fix code</b>.</p>}
          {o.reconvert && <Alert>You changed the catalog or schema after the code was converted. The converted code is made again first; your hand fixes are kept.</Alert>}
          <div className="chk">
            <label><input type="checkbox" checked={deploy} onChange={(e) => setDeploy(e.target.checked)} /> Create the tables and code in the test schema</label>
            <label><input type="checkbox" checked={recreate} disabled={!deploy} onChange={(e) => setRecreate(e.target.checked)} /> …rebuild objects that already exist</label>
            <label title="Only when the client's code changed since the assessment. Hand fixes are kept."><input type="checkbox" checked={again} onChange={(e) => setAgain(e.target.checked)} /> Analyze and convert again first</label>
            <label><input type="checkbox" checked={report} onChange={(e) => setReport(e.target.checked)} /> Build the report</label>
          </div>
          {other && (
            <div style={{ marginTop: 12, maxWidth: 360 }}>
              <label>Password for {o.target_label}</label>
              <input type="password" autoComplete="off" value={pw} onChange={(e) => setPw(e.target.value)} />
              <p className="muted">Used for this run only. It is never saved.</p>
            </div>
          )}
          <button className="btn primary" disabled={!deploy || (other && !pw)} style={{ marginTop: 12 }}
            onClick={() => start(() => migration.run(o.name, "custom", { recreate, password: other ? pw : undefined, steps: [...(again ? ["analyze", "convert"] : []), "deploy", ...(report ? ["report"] : [])] }))}>▶ Deploy</button>
        </Card>
      ) : (
        <Card>
          <h2>Run the migration</h2>
          <div className="chk">
            <label><input type="checkbox" checked={analyze} onChange={(e) => setAnalyze(e.target.checked)} /> 1. Analyze the code</label>
            <label><input type="checkbox" checked={convert} onChange={(e) => setConvert(e.target.checked)} /> 2. Convert to Databricks SQL</label>
            <label><input type="checkbox" checked={ai} disabled={!convert} onChange={(e) => setAi(e.target.checked)} /> …with Claude suggestions</label>
            <label><input type="checkbox" checked={deploy} onChange={(e) => setDeploy(e.target.checked)} /> 3. Create the tables and code in the test schema</label>
            <label><input type="checkbox" checked={recreate} disabled={!deploy} onChange={(e) => setRecreate(e.target.checked)} /> …rebuild objects that already exist</label>
            <label><input type="checkbox" checked={report} onChange={(e) => setReport(e.target.checked)} /> 4. Build the report</label>
          </div>
          <Help>Copying the data comes next, in the data migration. Target: <code>{o.target}</code> · conversion: {o.auto_converter ? "automatic" : "one method"} · source: {o.source_label}</Help>
          <button className="btn primary" disabled={!(analyze || convert || deploy || report)}
            onClick={() => start(() => migration.run(o.name, "custom", { ai, recreate, steps: [analyze && "analyze", convert && "convert", deploy && "deploy", report && "report"].filter(Boolean) as string[] }))}>▶ Start</button>
        </Card>
      )}
      <RunProgress status={status} title={running ? "Progress" : "Last run"} />
      {last?.state === "interrupted" && <Alert kind="bad">The last run stopped before it finished (the app or computer was closed). Start it again.</Alert>}
      {last && o.package && (
        <Alert kind="ok">
          Everything is saved in the zip. <a href={api.packageUrl(o.name)}>⬇ Download the zip</a>
        </Alert>
      )}
      {!running && o.phase === "code-migration" && <LoadBehaviorPanel name={o.name} />}
      {!running && o.phase === "code-migration" && <SchedulePanel name={o.name} />}
      {last && o.has_results && <Next label="Next: see the report →" onClick={onNext} />}
    </>
  );
}

// ------------------------------------------------------------------ Data

export function DataStep({ o, reload, onNext }: { o: Overview; reload: () => void; onNext: () => void }) {
  return <DataView o={o} reload={reload} onNext={onNext} aiPanel={(problems, targets, page) => <AiProblemPanel name={o.name} page={page} problems={problems} targets={targets} onApplied={reload} />} />;
}

export { FixPanel, SharePanel };
