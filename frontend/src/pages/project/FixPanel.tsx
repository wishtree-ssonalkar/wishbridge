import { useEffect, useState } from "react";
import { AiResult, code, FixFile, FixList, ReplaceResult } from "../../api/client";
import { Alert, Card, Pill, Tabs, Help } from "../../components/ui";
import { AiAsk, AiBatchPanel, AiGate } from "./AiAssist";

const ICON: Record<string, string> = { ready: "✅", review: "🟡", "needs-fix": "🔴" };

/** Fix the converted code: the original next to the Databricks version, manual fixes, find and replace, the AI. */
export function FixPanel({ name, target = "Databricks" }: { name: string; target?: string }) {
  const [list, setList] = useState<FixList | null>(null);
  const [pick, setPick] = useState("");
  const [error, setError] = useState("");
  const [tab, setTab] = useState<"edit" | "ai" | "replace">("edit");
  const loadList = () => code.fixList(name).then((l) => (setList(l), setPick((p) => p || l.files[0]?.file || ""))).catch((e) => setError(e.message));
  useEffect(() => {
    loadList();
  }, [name]); // eslint-disable-line react-hooks/exhaustive-deps

  if (error) return <Alert kind="bad">{error}</Alert>;
  if (!list) return <p className="muted">Loading…</p>;
  if (!list.converted) return <Alert>Nothing to fix yet: run the conversion first (the assessment does it).</Alert>;
  if (list.files.length === 0) return <Alert>Nothing to fix: the conversion produced no files.</Alert>;
  return (
    <>
      <Card>
        <h2>Fix the code</h2>
        <Help>
          Some files cannot be converted completely by a tool. Pick a file: files that need a fix come first, and the boxes say what to change and on which line. The client's <b>original</b> is on the left, the <b>{target} version</b> on the right: edit the right side and <b>Save as manual fix</b>. A manual fix is kept and used by every later run, so a new conversion never overwrites it.
        </Help>
        <label htmlFor="fix-file">File</label>
        <select id="fix-file" value={pick} onChange={(e) => setPick(e.target.value)}>
          {list.files.map((f) => (
            <option key={f.file} value={f.file}>{f.reviewed ? "✅" : ICON[f.status] ?? ""} {f.file}{f.open ? ` (${f.open} open)` : ""}{f.reviewed ? " · fixed: manual fix saved" : f.manual ? " · manual fix" : ""}</option>
          ))}
        </select>
      </Card>
      <Tabs tabs={{ edit: "✏️ Edit the file", ai: "✨ Ask the AI", replace: "🔎 Change many files" }} value={tab} onChange={setTab} />
      {pick && <FileEditor key={pick} target={target} name={name} file={pick} tab={tab} onSaved={loadList} />}
      {tab === "replace" && <ReplacePanel name={name} list={list} onApplied={loadList} />}
    </>
  );
}

function FileEditor({ name, file, tab, onSaved, target }: { name: string; target: string; file: string; tab: "edit" | "ai" | "replace"; onSaved: () => void }) {
  const [f, setF] = useState<FixFile | null>(null);
  const [text, setText] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const accept = (x: FixFile) => { setF(x); setText(x.current ?? ""); };
  useEffect(() => {
    code.fixFile(name, file).then(accept).catch((e) => setMsg({ ok: false, text: e.message }));
  }, [name, file]);

  if (!f) return msg ? <Alert kind="bad">{msg.text}</Alert> : <p className="muted">Loading…</p>;
  const changed = text !== (f.current ?? "");
  async function save() {
    setBusy(true);
    try {
      accept(await code.saveFix(name, file, text));
      setMsg({ ok: true, text: "Saved. Convert again to apply it, then deploy to check it on Databricks." });
      onSaved();
    } catch (e) {
      setMsg({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }
  async function remove() {
    setBusy(true);
    try {
      accept(await code.removeFix(name, file));
      setMsg({ ok: true, text: "Removed. The converted version will be used on the next run." });
      onSaved();
    } catch (e) {
      setMsg({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }
  const area: React.CSSProperties = { width: "100%", height: 420, fontFamily: "ui-monospace, Consolas, monospace", fontSize: 12.5, padding: 10, border: "1px solid var(--border)", borderRadius: 8, background: "var(--surface)", color: "var(--text)" };
  return (
    <>
      {tab === "edit" && (<>
      {f.findings.map((x, i) => <Alert key={i} kind={x.severity === "error" ? "bad" : "info"}>Line {x.line}: {x.message}</Alert>)}
      <div className="two">
        <Card>
          <h2>Original</h2>
          <p className="muted">{f.original_note}</p>
          {f.original && <textarea readOnly value={f.original} style={{ ...area, opacity: 0.9 }} />}
        </Card>
        <Card>
          <h2>{target} version {f.manual ? <Pill kind="ok">manual fix</Pill> : <Pill>converted: edit to fix</Pill>}</h2>
          {f.current === null ? (
            <Alert>The converted file is not on disk (a conversion may be running). Convert again, then come back.</Alert>
          ) : (
            <>
              <textarea value={text} onChange={(e) => setText(e.target.value)} style={area} spellCheck={false} />
              <div className="row" style={{ marginTop: 10 }}>
                <button className="btn primary" disabled={!changed || busy} onClick={save}>💾 Save as manual fix</button>
                {f.manual && <button className="btn" disabled={busy} onClick={remove}>🗑 Remove manual fix</button>}
              </div>
            </>
          )}
          {msg && <Alert kind={msg.ok ? "ok" : "bad"}>{msg.text}</Alert>}
        </Card>
      </div>
      </>)}
      {tab === "ai" && f.current !== null && <AiPanel target={target} name={name} file={file} current={text} onUse={async (sql) => { accept(await code.saveFix(name, file, sql)); setMsg({ ok: true, text: "Saved as a manual fix. Convert (or deploy) again to apply it." }); onSaved(); }} onSaved={() => { code.fixFile(name, file).then(accept).catch(() => undefined); onSaved(); }} />}
    </>
  );
}

function AiPanel({ target, name, file, current, onUse, onSaved }: { target: string; name: string; file: string; current: string; onUse: (sql: string) => Promise<void>; onSaved: () => void }) {
  const [scope, setScope] = useState<"file" | "batch" | "ask">("file");
  return (
    <Card>
      <h2>✨ Ask AI to fix this file</h2>
      <AiGate name={name}>
        {(c) => (
          <>
            <label>What do you want the AI to do?</label>
            <div className="row" style={{ flexWrap: "wrap" }}>
              <label className="chk"><span><input type="radio" checked={scope === "file"} onChange={() => setScope("file")} /> Fix this file ({file.split(/[\/]/).pop()})</span></label>
              <label className="chk"><span><input type="radio" checked={scope === "batch"} onChange={() => setScope("batch")} /> Fix many files at once</span></label>
              <label className="chk"><span><input type="radio" checked={scope === "ask"} onChange={() => setScope("ask")} /> 💬 Ask a question</span></label>
            </div>
            <div style={{ marginTop: 10 }}>
              {scope === "file" && <FileAsk target={target} name={name} file={file} current={current} ready={c.ready} how={c.how} onUse={onUse} />}
              {scope === "batch" && <AiBatchPanel name={name} ready={c.ready} onSaved={onSaved} />}
              {scope === "ask" && <AiAsk name={name} file={file} ready={c.ready} onSaved={onSaved} />}
            </div>
          </>
        )}
      </AiGate>
    </Card>
  );
}

function FileAsk({ target, name, file, current, ready, how, onUse }: { target: string; name: string; file: string; current: string; ready: boolean; how: string; onUse: (sql: string) => Promise<void> }) {
  const [res, setRes] = useState<AiResult>({ state: "none" });
  const [details, setDetails] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    code.aiResult(name, file).then(setRes).catch(() => undefined);
  }, [name, file]);
  useEffect(() => {
    if (res.state !== "running") return;
    const t = window.setTimeout(() => code.aiResult(name, file).then(setRes).catch((e) => setError(e.message)), 2000);
    return () => window.clearTimeout(t);
  }, [res, name, file]);
  async function ask() {
    setError("");
    try {
      setRes(await code.aiAsk(name, file, current, details));
    } catch (e) {
      setError((e as Error).message);
    }
  }
  return (
    <>
      {error && <Alert kind="bad">{error}</Alert>}
      <Help>Sends this file's original, the {target} version (with your unsaved edits) and the open issues, never data. {ready ? `Uses ${how}.` : "The AI is not connected yet: see above."}</Help>
      <label htmlFor="ai-details">Extra details for the AI (optional)</label>
      <textarea id="ai-details" rows={3} value={details} placeholder="e.g. a catalog or schema name to use, a call to remove, or how a step should behave." onChange={(e) => setDetails(e.target.value)} />
      <div className="row" style={{ marginTop: 10 }}>
        <button className="btn primary" disabled={!ready || res.state === "running"} onClick={ask}>{res.state === "running" ? `Working… ${res.seconds ?? 0} s` : res.state === "ok" || res.state === "failed" ? "✨ Ask again" : "✨ Ask AI"}</button>
      </div>
      {res.state === "failed" && <Alert kind="bad">{res.notes}</Alert>}
      {res.state === "ok" && (
        <div style={{ marginTop: 14 }}>
          <Alert kind="ok">The AI's suggestion{res.seconds ? ` (${res.seconds} s)` : ""} is below. Check it before using it: nothing is saved until you choose.</Alert>
          {res.notes && <p style={{ whiteSpace: "pre-wrap" }}>{res.notes}</p>}
          <pre className="sql" style={{ maxHeight: 360, overflow: "auto" }}>{res.diff || "(the AI suggests no changes)"}</pre>
          <div className="row">
            <button className="btn primary" disabled={!res.diff} onClick={async () => { await onUse(res.sql ?? ""); await code.aiDiscard(name, file); setRes({ state: "none" }); }}>✅ Use this fix</button>
            <button className="btn" onClick={async () => { await code.aiDiscard(name, file); setRes({ state: "none" }); }}>🗑 Discard</button>
          </div>
        </div>
      )}
    </>
  );
}

function ReplacePanel({ name, list, onApplied }: { name: string; list: FixList; onApplied: () => void }) {
  const [find, setFind] = useState("");
  const [replace, setReplace] = useState("");
  const [matchCase, setMatchCase] = useState(false);
  const [onlyFailed, setOnlyFailed] = useState(false);
  const [res, setRes] = useState<ReplaceResult | null>(null);
  const [error, setError] = useState("");
  const [done, setDone] = useState("");
  const body = (apply: boolean) => ({ find, replace, match_case: matchCase, only_failed: onlyFailed, apply });
  async function look() {
    setError("");
    setDone("");
    try {
      setRes(await code.replace(name, body(false)));
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function apply() {
    try {
      const r = await code.replace(name, body(true));
      setRes(null);
      setDone(`Saved ${r.files.length} manual fix(es). Deploy again to check them on Databricks.`);
      onApplied();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  return (
    <Card>
      <h2>🔎 Change many files at once</h2>
      {list.failed.length > 0 && (
        <>
          <Alert kind="bad">{list.failed.length} file(s) failed to deploy. The same error often repeats: fix it once here.</Alert>
          <table style={{ marginBottom: 12 }}><thead><tr><th>Error</th><th className="num">Files</th></tr></thead><tbody>{(list.errors ?? []).map((e) => <tr key={e.error}><td style={{ whiteSpace: "normal" }}>{e.error}</td><td className="num">{e.files}</td></tr>)}</tbody></table>
        </>
      )}
      <Help>Type the text to change (for example a schema such as <code>dw.</code> and what it should become, such as <code>main.sales.</code>). You see where it would change before anything is saved. Saved files become manual fixes.</Help>
      <div className="form-grid">
        <div><label>Find</label><input type="text" value={find} onChange={(e) => { setFind(e.target.value); setRes(null); }} /></div>
        <div><label>Replace with</label><input type="text" value={replace} onChange={(e) => { setReplace(e.target.value); setRes(null); }} /></div>
      </div>
      <div className="chk" style={{ margin: "10px 0" }}>
        <label><input type="checkbox" checked={matchCase} onChange={(e) => setMatchCase(e.target.checked)} /> Match upper/lower case</label>
        {list.failed.length > 0 && <label><input type="checkbox" checked={onlyFailed} onChange={(e) => setOnlyFailed(e.target.checked)} /> Only files that failed to deploy</label>}
      </div>
      <button className="btn" disabled={!find} onClick={look}>Show where it would change</button>
      {error && <Alert kind="bad">{error}</Alert>}
      {done && <Alert kind="ok">{done}</Alert>}
      {res && (
        res.files.length === 0 ? <Alert>That text is not in any of these files.</Alert> : (
          <>
            <Alert kind="ok">Found in {res.files.length} file(s), {res.places} place(s).</Alert>
            <table><tbody>{res.files.map((f) => <tr key={f.file}><td>{f.file}</td><td className="num">{f.places}</td></tr>)}</tbody></table>
            <button className="btn primary" style={{ marginTop: 10 }} onClick={apply}>💾 Change these {res.files.length} file(s) and save as manual fixes</button>
          </>
        )
      )}
    </Card>
  );
}
