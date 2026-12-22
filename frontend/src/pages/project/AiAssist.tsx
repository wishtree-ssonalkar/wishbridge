import { ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { ai, AiBatch, AiConn, AiProblem, AiQuestion } from "../../api/client";
import { Alert, Card, Help } from "../../components/ui";

const err = (e: unknown) => (e as Error).message;

/** Run `fn` every `ms` while `active`. */
function usePoll(active: boolean, fn: () => void, ms = 2000) {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    if (!active) return;
    const t = window.setInterval(() => ref.current(), ms);
    return () => window.clearInterval(t);
  }, [active, ms]);
}

/** The client's agreement + how the AI is connected (workspace model, Claude Code, API keys...). Shows `children` once ready. */
export function AiGate({ name, children, compact }: { name: string; children: (c: AiConn) => ReactNode; compact?: boolean }) {
  const [c, setC] = useState<AiConn | null>(null);
  const [agreed, setAgreed] = useState(false);
  const [error, setError] = useState("");
  const load = useCallback(() => ai.conn(name).then(setC).catch((e) => setError(err(e))), [name]);
  useEffect(() => { load(); }, [load]);
  if (error) return <Alert kind="bad">{error}</Alert>;
  if (!c) return <p className="muted">Loading…</p>;
  if (!c.allowed) {
    return (
      <>
        <Help>Off for this project: the AI only sees a client's code once the client has agreed.</Help>
        <label className="chk"><span><input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} /> The client agreed that their code and settings may be sent to the AI (code only, never data)</span></label>
        <button className="btn primary" style={{ marginTop: 10 }} disabled={!agreed} onClick={async () => { await ai.allow(name); load(); }}>Allow the AI for this project</button>
      </>
    );
  }
  return (
    <>
      <Connection name={name} c={c} onChange={setC} compact={compact} />
      {children(c)}
    </>
  );
}

function Connection({ name, c, onChange, compact }: { name: string; c: AiConn; onChange: (c: AiConn) => void; compact?: boolean }) {
  const [open, setOpen] = useState(!c.ready);
  const [models, setModels] = useState<string[] | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [cc, setCc] = useState<{ signed_in: boolean; message: string; tested: { ok: boolean; message: string } | null } | null>(null);
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const set = async (b: { via?: string; endpoint?: string; speed?: string }) => {
    try { onChange(await ai.setConn(name, b)); setMsg(null); } catch (e) { setMsg({ ok: false, text: err(e) }); }
  };
  const run = async (job: () => Promise<{ ok?: boolean; message: string }>, onDone?: () => void) => {
    setBusy(true);
    try { const r = await job(); setMsg({ ok: r.ok ?? true, text: r.message }); onDone?.(); } catch (e) { setMsg({ ok: false, text: err(e) }); }
    setBusy(false);
  };
  useEffect(() => {
    if (c.via === "claude-code" && !c.app) ai.claudeCode(name).then(setCc).catch(() => setCc(null));
  }, [c.via, c.app, name]);
  const refresh = () => ai.conn(name).then(onChange);
  const keyInfo = c.keys[c.via];
  return (
    <div style={{ marginBottom: 12 }}>
      <div className="row" style={{ alignItems: "center" }}>
        <span className={c.ready ? "pill ok" : "pill warn"}>{c.ready ? `Connected: ${c.how}` : `Not connected: ${c.how}`}</span>
        <button className="btn" onClick={() => setOpen(!open)}>{open ? "Hide connection" : "Change connection"}</button>
      </div>
      {open && (
        <div style={{ marginTop: 10 }}>
          <label>Connect with</label>
          <div className="row" style={{ flexWrap: "wrap" }}>
            {c.vias.map((v) => (
              <label key={v.key} className="chk"><span><input type="radio" name="ai-via" checked={c.via === v.key} onChange={() => set({ via: v.key })} /> {v.label}</span></label>
            ))}
          </div>
          {c.via === "databricks" && (
            <div style={{ marginTop: 8 }}>
              <p className="muted">{c.app ? "The app's own Databricks identity." : <>Login <b>{c.profile || "(none yet: set it in Settings)"}</b>, the one this project deploys with.</>}</p>
              <button className="btn" disabled={busy} onClick={async () => { setBusy(true); try { setModels((await ai.models(name)).models); setMsg(null); } catch (e) { setMsg({ ok: false, text: err(e) }); } setBusy(false); }}>🔎 Find AI models</button>
              {models && models.length === 0 && <Alert>This workspace serves no chat model. In Databricks open <b>Serving</b> and check the foundation models, or choose another connection.</Alert>}
              {(models?.length || c.endpoint) ? (
                <>
                  <label htmlFor="ai-endpoint" style={{ marginTop: 8 }}>Model in the workspace (Claude models first)</label>
                  <select id="ai-endpoint" value={c.endpoint} onChange={(e) => set({ endpoint: e.target.value })}>
                    {!c.endpoint && <option value="">(choose)</option>}
                    {Array.from(new Set([...(models ?? []), ...(c.endpoint ? [c.endpoint] : [])])).map((m) => <option key={m} value={m}>{m}</option>)}
                  </select>
                </>
              ) : null}
            </div>
          )}
          {c.via !== "databricks" && (
            <div style={{ marginTop: 8 }}>
              <label>Speed</label>
              <div className="row">
                <label className="chk"><span><input type="radio" name="ai-speed" checked={c.speed === "fast"} onChange={() => set({ speed: "fast" })} /> Fast: Claude Sonnet (usually under a minute)</span></label>
                <label className="chk"><span><input type="radio" name="ai-speed" checked={c.speed === "thorough"} onChange={() => set({ speed: "thorough" })} /> Most thorough: Claude Opus (slower)</span></label>
              </div>
            </div>
          )}
          {c.via === "claude-code" && c.app && <Alert>{c.laptop_only_note}: Claude Code is signed in on a person's computer. In the Databricks app use the Databricks workspace model or an API key.</Alert>}
          {c.via === "claude-code" && !c.app && cc && (
            <div style={{ marginTop: 8 }}>
              <p className="muted">{cc.message}</p>
              {cc.tested && <Alert kind={cc.tested.ok ? "ok" : "bad"}>{cc.tested.message}</Alert>}
              <div className="row">
                {cc.signed_in && <button className="btn primary" disabled={busy} onClick={async () => { setBusy(true); try { setCc(await ai.claudeCode(name, true)); await refresh(); } catch (e) { setMsg({ ok: false, text: err(e) }); } setBusy(false); }}>🔌 Test connection</button>}
                {!cc.signed_in && <button className="btn primary" disabled={busy} onClick={() => run(() => ai.signIn(name))}>Open the sign-in window</button>}
              </div>
              {!cc.signed_in && <Help>Install Claude Code once on this computer (needs Node.js: <code>npm install -g @anthropic-ai/claude-code</code>), sign in, then test the connection. If it says 401 Invalid access token, sign out first (<code>claude auth logout</code>), update (<code>claude update</code>) and sign in again (<code>claude auth login</code>).</Help>}
            </div>
          )}
          {keyInfo && (
            <div style={{ marginTop: 8 }}>
              <label htmlFor="ai-key">🔑 {keyInfo.name} API key{keyInfo.set ? " (set: test or replace it here)" : " (paste it here)"}</label>
              <pre style={{ whiteSpace: "pre-wrap", fontFamily: "inherit" }} className="muted">{keyInfo.help.replace(/\*\*/g, "").replace(/\[([^\]]+)\]\(([^)]+)\)/g, "$1 ($2)")}</pre>
              <Help>Never saved in the project. {c.app ? "Kept in the workspace's Databricks secret." : `Used until WishBridge closes (set ${keyInfo.env} to keep it).`}</Help>
              <input id="ai-key" type="password" value={key} placeholder={keyInfo.prefix ? `${keyInfo.prefix}…` : ""} onChange={(e) => setKey(e.target.value)} />
              <div className="row" style={{ marginTop: 8 }}>
                <button className="btn" disabled={busy} onClick={() => run(() => ai.key(name, c.via, key, false))}>🔌 Test the key</button>
                <button className="btn primary" disabled={busy || !key.trim()} onClick={() => run(() => ai.key(name, c.via, key, true), () => { setKey(""); refresh(); })}>Use this key</button>
              </div>
            </div>
          )}
          {msg && <Alert kind={msg.ok ? "ok" : "bad"}>{msg.text}</Alert>}
          {!compact && <Help>The AI never receives data or passwords: only code, settings, table and column names.</Help>}
        </div>
      )}
    </div>
  );
}

/** What the AI should do on the Fix code step: fix this file (handled by the caller), fix many files, or answer a question. */
export function AiBatchPanel({ name, ready, onSaved }: { name: string; ready: boolean; onSaved: () => void }) {
  const [scopes, setScopes] = useState<Record<string, number>>({});
  const [scope, setScope] = useState("fix");
  const [details, setDetails] = useState("");
  const [b, setB] = useState<AiBatch>({ state: "none" });
  const [picked, setPicked] = useState<Record<string, boolean>>({});
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const load = useCallback(() => ai.batch(name).then(setB).catch((e) => setMsg({ ok: false, text: err(e) })), [name]);
  useEffect(() => { ai.scopes(name).then(setScopes).catch(() => undefined); load(); }, [name, load]);
  usePoll(b.state === "running", load);
  useEffect(() => {
    if (b.state === "done") setPicked(Object.fromEntries(b.changed.map((c) => [c.file, true])));
  }, [b.state]); // eslint-disable-line react-hooks/exhaustive-deps
  const act = async (job: () => Promise<unknown>) => { setMsg(null); try { await job(); } catch (e) { setMsg({ ok: false, text: err(e) }); } }; // a message the job sets must stay
  return (
    <div>
      {msg && <Alert kind={msg.ok ? "ok" : "bad"}>{msg.text}</Alert>}
      {b.state === "none" && (
        <>
          {(scopes.saved ?? 0) > 0 && <Alert kind="ok">{scopes.saved} file{scopes.saved === 1 ? " has" : "s have"} a saved fix already, so {scopes.saved === 1 ? "it is" : "they are"} not counted below. {scopes.fix === 0 && scopes["fix+review"] === 0 ? "Nothing is left for the AI to fix." : ""}</Alert>}
          <label>Which files?</label>
          <div className="row">
            <label className="chk"><span><input type="radio" checked={scope === "fix"} onChange={() => setScope("fix")} /> Fix all files that need a fix ({scopes.fix ?? 0})</span></label>
            <label className="chk"><span><input type="radio" checked={scope === "fix+review"} onChange={() => setScope("fix+review")} /> Fix all files that need a fix or a review ({scopes["fix+review"] ?? 0})</span></label>
          </div>
          <label htmlFor="batch-details" style={{ marginTop: 8 }}>Extra details for the AI (optional)</label>
          <input id="batch-details" type="text" value={details} placeholder="e.g. a catalog or schema name to use" onChange={(e) => setDetails(e.target.value)} />
          <Help>The AI reviews and fixes every file in the list, 3 at a time. You then see one list with each file's changes, tick the ones to keep and save them in one go: nothing is saved before that.</Help>
          <button className="btn primary" disabled={!ready || !(scopes[scope] ?? 0)} onClick={() => act(async () => setB(await ai.batchStart(name, scope, details)))}>✨ Review and fix {scopes[scope] ?? 0} file{scopes[scope] === 1 ? "" : "s"}</button>
        </>
      )}
      {b.state === "running" && (
        <>
          <p>⏳ The AI is reviewing and fixing {b.total} files, 3 at a time… {b.done} done ({b.seconds} s)</p>
          <progress value={b.done} max={Math.max(b.total, 1)} style={{ width: "100%" }} />
          <button className="btn" onClick={() => act(async () => setB(await ai.batchCancel(name)))}>✖ Cancel</button>
        </>
      )}
      {b.state === "done" && (
        <>
          {b.error ? (
            <>
              <Alert kind="bad">{b.error}</Alert>
              <Help>Ask the AI about one file first (it repairs the connection), then come back and fix all files.</Help>
              <button className="btn" onClick={() => act(async () => { await ai.batchDiscard(name); setB({ state: "none" }); })}>Close</button>
            </>
          ) : (
            <>
              <Alert kind="ok">The AI reviewed {b.reviewed} of {b.total} files in {b.seconds} s: <b>{b.changed.length} with fixes</b>, {b.same.length} need no change, {b.failed.length} could not be done. Untick any fix you don't want, then save them all at once.</Alert>
              {b.changed.map((c) => (
                <div key={c.file} style={{ border: "1px solid var(--border)", borderRadius: 8, padding: 10, margin: "8px 0" }}>
                  <label className="chk"><span><input type="checkbox" checked={!!picked[c.file]} onChange={(e) => setPicked({ ...picked, [c.file]: e.target.checked })} /> <b>{c.file}</b> · {c.status} · {c.seconds} s</span></label>
                  {c.notes && <p style={{ whiteSpace: "pre-wrap" }}>{c.notes}</p>}
                  <details><summary>Show the changes</summary><pre className="sql" style={{ maxHeight: 320, overflow: "auto" }}>{c.diff}</pre></details>
                </div>
              ))}
              {b.same.length > 0 && <p className="muted">No change needed: {b.same.join(", ")}</p>}
              {b.failed.map((f) => <Alert key={f.file} kind="bad"><b>{f.file}</b>: {f.notes}</Alert>)}
              <div className="row">
                <button className="btn primary" disabled={!Object.values(picked).some(Boolean)} onClick={() => act(async () => { const r = await ai.batchSave(name, Object.keys(picked).filter((k) => picked[k])); setB({ state: "none" }); setMsg({ ok: true, text: `${r.message} ${r.saved.join(", ")}` }); ai.scopes(name).then(setScopes).catch(() => undefined); onSaved(); })}>💾 Save selected ({Object.values(picked).filter(Boolean).length})</button>
                <button className="btn" onClick={() => act(async () => { await ai.batchDiscard(name); setB({ state: "none" }); })}>🗑 Discard all</button>
              </div>
            </>
          )}
        </>
      )}
    </div>
  );
}

/** A small chat: any question about the project or the open file. */
export function AiAsk({ name, file, ready, onSaved }: { name: string; file: string; ready: boolean; onSaved: () => void }) {
  const [q, setQ] = useState("");
  const [s, setS] = useState<AiQuestion>({ running: false, seconds: 0, items: [] });
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const load = useCallback(() => ai.questions(name).then(setS).catch(() => undefined), [name]);
  useEffect(() => { load(); }, [load]);
  usePoll(s.running, load, 1500);
  const ask = async () => { try { setS(await ai.ask(name, q, file)); setQ(""); setMsg(null); } catch (e) { setMsg({ ok: false, text: err(e) }); } };
  return (
    <div>
      <label htmlFor="ai-q">Your question</label>
      <textarea id="ai-q" rows={3} value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask anything about this project or the open file, e.g. Which files use the Orders table? / Explain what this package does / Why does this file need a fix? / Change the target schema in this file to sales" />
      <Help>The AI sees the project background, the list of files with their status and open issues, the open file ({file || "none"}) and your last questions: code only, never data. Changes are shown first and saved only when you choose.</Help>
      <div className="row">
        <button className="btn primary" disabled={!ready || !q.trim() || s.running} onClick={ask}>{s.running ? `Working… ${s.seconds} s` : "💬 Ask"}</button>
        {s.running && <button className="btn" onClick={async () => { await ai.cancel(name, "question"); load(); }}>✖ Cancel</button>}
        {s.items.length > 0 && <button className="btn" onClick={async () => { await ai.clearQuestions(name); load(); }}>🗑 Clear the conversation</button>}
      </div>
      {msg && <Alert kind={msg.ok ? "ok" : "bad"}>{msg.text}</Alert>}
      {s.items.map((i) => (
        <div key={i.id} style={{ border: "1px solid var(--border)", borderRadius: 8, padding: 10, margin: "8px 0" }}>
          <p><b>You:</b> {i.q}</p>
          <p className="muted">About {i.file || "the project"} · {i.seconds} s</p>
          {i.status !== "ok" ? <Alert kind="bad">{i.answer}</Alert> : <p style={{ whiteSpace: "pre-wrap" }}>{i.answer}</p>}
          {i.diff && (
            <>
              <details open><summary>Changes the AI suggests for {i.file}</summary><pre className="sql" style={{ maxHeight: 320, overflow: "auto" }}>{i.diff}</pre></details>
              {i.can_use && <button className="btn" onClick={async () => { try { const r = await ai.useAnswer(name, i.id); setMsg({ ok: true, text: r.message }); load(); onSaved(); } catch (e) { setMsg({ ok: false, text: err(e) }); } }}>✅ Use these changes in {i.file}</button>}
            </>
          )}
        </div>
      ))}
    </div>
  );
}

/** "Ask the AI about this problem" for Settings, Map the data, the data report and deployment: explains, proposes fixes to tick. */
export function AiProblemPanel({ name, page, problems, targets = [], onApplied }: { name: string; page: string; problems: string[]; targets?: string[]; onApplied?: () => void }) {
  const [details, setDetails] = useState("");
  const [r, setR] = useState<AiProblem>({ state: "none" });
  const [picked, setPicked] = useState<Record<number, boolean>>({});
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const load = useCallback(() => ai.problemState(name, page).then(setR).catch(() => undefined), [name, page]);
  useEffect(() => { load(); }, [load]);
  usePoll(r.state === "running", load);
  useEffect(() => {
    if (r.state === "ok") setPicked(Object.fromEntries((r.actions ?? []).map((a, i) => [i, a.type !== "sql"])));
  }, [r.state]); // eslint-disable-line react-hooks/exhaustive-deps
  const list = problems.filter(Boolean);
  if (list.length === 0) return null;
  const ask = async () => { try { setR(await ai.problem(name, page, list, targets, details)); setMsg(null); } catch (e) { setMsg({ ok: false, text: err(e) }); } };
  const chosen = Object.keys(picked).filter((k) => picked[+k]).map(Number);
  return (
    <Card>
      <h2>✨ Ask the AI about this problem</h2>
      <AiGate name={name} compact>
        {(c) => (
          <>
            <Help>The AI gets the {list.length} problem(s) on this screen, the settings (no passwords), the mapping and the table definitions: never data. {c.ready ? `Uses ${c.how}.` : ""}</Help>
            <details><summary>Problems sent to the AI ({list.length})</summary><ul>{list.map((p, i) => <li key={i}>{p}</li>)}</ul></details>
            <label htmlFor={`pd-${page}`} style={{ marginTop: 8 }}>Anything to add? (optional)</label>
            <input id={`pd-${page}`} type="text" value={details} placeholder="e.g. the client's warehouse is reachable only through a VPN" onChange={(e) => setDetails(e.target.value)} />
            <div className="row" style={{ marginTop: 8 }}>
              <button className="btn primary" disabled={!c.ready || r.state === "running"} onClick={ask}>{r.state === "running" ? `Working… ${r.seconds ?? 0} s` : r.state === "none" ? "✨ Explain and fix" : "✨ Ask again"}</button>
              {r.state === "running" && <button className="btn" onClick={async () => { await ai.cancel(name, `problem:${page}`); setR({ state: "none" }); }}>✖ Cancel</button>}
            </div>
            {msg && <Alert kind={msg.ok ? "ok" : "bad"}>{msg.text}</Alert>}
            {(r.state === "failed" || r.state === "signin") && <Alert kind="bad">{r.notes}</Alert>}
            {r.state === "ok" && (
              <>
                <p style={{ whiteSpace: "pre-wrap" }}>{r.notes}</p>
                <p className="muted">Answered in {r.seconds} s.</p>
                {(r.actions ?? []).length === 0 ? <p className="muted">The AI proposed no change the app can apply: follow the steps above.</p> : (
                  <>
                    <p><b>Fixes WishBridge can apply</b>: tick the ones you want</p>
                    {(r.actions ?? []).map((a, i) => (
                      <label key={i} className="chk"><span><input type="checkbox" checked={!!picked[i]} onChange={(e) => setPicked({ ...picked, [i]: e.target.checked })} /> {a.text}{a.why ? `: ${a.why}` : ""}</span></label>
                    ))}
                    {(r.actions ?? []).some((a) => a.type === "sql") && <Help>SQL runs on your Databricks workspace only when ticked; only additive statements are allowed (never DROP, DELETE or TRUNCATE).</Help>}
                    <div className="row" style={{ marginTop: 8 }}>
                      <button className="btn primary" disabled={chosen.length === 0} onClick={async () => { try { const x = await ai.apply(name, page, chosen); setMsg({ ok: true, text: x.message }); setR({ state: "none" }); onApplied?.(); } catch (e) { setMsg({ ok: false, text: err(e) }); } }}>✅ Apply selected ({chosen.length})</button>
                      <button className="btn" onClick={() => setR({ state: "none" })}>🗑 Discard</button>
                    </div>
                  </>
                )}
              </>
            )}
          </>
        )}
      </AiGate>
    </Card>
  );
}
