import { useEffect, useState } from "react";
import { migration, Overview } from "../api/client";
import { Alert, Help } from "../components/ui";
import { useLoad } from "../hooks";
import { DownloadsView } from "./project/DownloadsView";
import { ReportView } from "./project/ReportView";
import { AiProblemPanel } from "./project/AiAssist";
import { CodeStep, DataStep, FixPanel, Next, RunStep, SettingsStep, SharePanel, StepKey, stepsFor, stepState } from "./project/Steps";

const BACK: Record<string, string> = { assessment: "#/migrate/assessment", "code-migration": "#/migrate/code-migration", "data-migration": "#/migrate/data-migration" };
const PHASE_LABEL: Record<string, string> = { assessment: "Assessment", "code-migration": "Code migration", "data-migration": "Data migration" };

export function ProjectPage({ name, onPhase }: { name: string; onPhase?: (phase: string) => void }) {
  const { data: o, error, reload } = useLoad(() => migration.overview(name), [name]);
  useEffect(() => {
    if (o) onPhase?.(o.phase);
  }, [o?.phase]); // eslint-disable-line react-hooks/exhaustive-deps
  if (error) return <Alert kind="bad">{error}</Alert>;
  if (!o) return <p className="muted">Loading…</p>;
  return <Project key={o.name + o.phase} o={o} reload={reload} />;
}

function Project({ o, reload }: { o: Overview; reload: () => void }) {
  const { order, labels } = stepsFor(o);
  const [step, setStep] = useState<StepKey>(order[0]);
  const [flags, setFlags] = useState({ settingsDone: false, fixDone: false, sent: false });
  const running = o.running;
  const { done, reachable } = stepState(o, flags, running);
  const current: StepKey = running && step !== "run" && step !== "data" ? (order.includes("run") ? "run" : "data") : reachable(step) ? step : order.filter(reachable).slice(-1)[0] ?? order[0];
  const nextOf = (k: StepKey): StepKey => order[Math.min(order.indexOf(k) + 1, order.length - 1)];
  const go = (k: StepKey) => setStep(k);
  const advance = (k: StepKey, flag?: Partial<typeof flags>) => {
    if (flag) setFlags({ ...flags, ...flag });
    setStep(nextOf(k));
  };
  return (
    <>
      <p className="crumb">
        <a href={BACK[o.phase] ?? "#/migrate"}>← {PHASE_LABEL[o.phase] ?? "Projects"}</a>
      </p>
      <h1>Wishtree WishBridge</h1>
      <p className="muted">
        Migrate your data warehouse and the ETL that loads it to a new platform (Databricks or Snowflake, or a preview target chosen in Settings). Assess, convert, deploy, copy the data and prove it matches.
        <br />
        <b>{o.name}</b> · {PHASE_LABEL[o.phase]} · {o.source_label} · target {o.target_label && o.target_label !== "Databricks" ? o.target_label : o.target}
      </p>
      {(
        <>
          <div className="stepper">
            {order.map((k, i) => (
              <button key={k} className={`step ${k === current ? "active" : ""} ${done[k] ? "done" : ""}`} disabled={!reachable(k)} onClick={() => go(k)}>
                <span className="n">{done[k] ? "✓" : i + 1}</span>
                <span>{labels[k]}</span>
              </button>
            ))}
          </div>
          {running && <Help>🔒 A run is going in the background – the other steps open when it has finished.</Help>}
          <hr />
          {current === "settings" && <SettingsStep o={o} reload={reload} next={labels[nextOf("settings")]} onNext={() => advance("settings", { settingsDone: true })} />}
          {current === "code" && <CodeStep o={o} reload={reload} onNext={() => advance("code")} />}
          {current === "run" && <RunStep o={o} reload={reload} onNext={() => setStep("results")} />}
          {current === "data" && <DataStep o={o} reload={reload} onNext={() => setStep("results")} />}
          {current === "results" && <ReportView o={o} reload={reload} goStep={(k) => setStep(k as StepKey)} aiPanel={(problems, targets, page) => <AiProblemPanel name={o.name} page={page} problems={problems} targets={targets} onApplied={reload} />} />}
          {current === "download" && <DownloadsView o={o} />}
          {current === "fix" && (
            <>
              <FixPanel name={o.name} target={o.target_label || "Databricks"} />
              {nextOf("fix") !== "fix" && <Next label={`Next: ${labels[nextOf("fix")]} →`} onClick={() => advance("fix", { fixDone: true })} />}
            </>
          )}
          {current === "send" && <SharePanel name={o.name} onSent={() => setFlags((f) => (f.sent ? f : { ...f, sent: true }))} />}
        </>
      )}
    </>
  );
}
