import { useEffect, useState } from "react";
import { api, code, ShareInfo } from "../../api/client";
import { Alert, Card, Help } from "../../components/ui";

const split = (s: string) => s.split(/[,;\s]+/).map((x) => x.trim()).filter(Boolean);

/** Share the assessment zip with Wishtree. WishBridge never sends it itself: the person shares it the way they prefer. */
export function SharePanel({ name, onSent }: { name: string; onSent?: () => void }) {
  const [d, setD] = useState<ShareInfo | null>(null);
  const [to, setTo] = useState("");
  const [cc, setCc] = useState("");
  const [link, setLink] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [copied, setCopied] = useState(false);

  const accept = (x: ShareInfo) => { setD(x); setTo(x.to.join(", ")); setCc(x.cc.join(", ")); };
  useEffect(() => {
    code.share(name).then(accept).catch((e) => setMsg({ ok: false, text: e.message }));
  }, [name]);
  useEffect(() => {
    if (!d?.too_big) return;
    code.share(name, link).then((x) => setD((old) => (old ? { ...old, subject: x.subject, body: x.body } : x))).catch(() => undefined);
  }, [link]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { if (d?.has_zip) onSent?.(); }, [d?.has_zip]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!d) return msg ? <Alert kind="bad">{msg.text}</Alert> : <p className="muted">Loading…</p>;
  if (!d.has_zip) return <Alert>No zip yet: run the assessment first, it saves everything in one zip.</Alert>;

  const act = async (job: () => Promise<{ message: string } | ShareInfo>, okText?: string) => {
    try {
      const r = await job();
      setMsg({ ok: true, text: okText ?? ("message" in r ? r.message : "Saved.") });
    } catch (e) {
      setMsg({ ok: false, text: (e as Error).message });
    }
  };
  const handover = `To: ${to || "<Wishtree e-mail>"}${cc ? `\nCC: ${cc}` : ""}\nSubject: ${d.subject}${d.too_big ? "" : `\nAttach: ${d.file}`}\n\n${d.body}`;
  const linkOk = link.toLowerCase().startsWith("https://");
  return (
    <>
      <Card>
        <h2>Share the zip</h2>
        <Help>Everything from this visit is in <b>one zip file</b>. WishBridge does not send it anywhere: the client's team shares it with Wishtree the way they prefer (e-mail, OneDrive, SharePoint…).</Help>
        <p><b>File:</b> {d.file} · {d.size_mb} MB{d.location ? <><br /><b>Location:</b> <code>{d.location}</code></> : null}</p>
        <div className="row">{d.laptop && <button className="btn" onClick={() => act(() => code.showZip(name))}>📂 Show the zip in its folder</button>}<a className="btn primary" href={api.packageUrl(name)}>⬇ Download the zip</a></div>
        <h2 style={{ fontSize: 15, marginTop: 18 }}>What is inside</h2>
        <table><tbody>{d.contents.map((c) => <tr key={c.item}><td><b>{c.item}</b></td><td style={{ whiteSpace: "normal" }}>{c.what}</td></tr>)}</tbody></table>
      </Card>

      <Card>
        <h2>Who to send it to</h2>
        <div className="form-grid">
          <div><label>Send to (Wishtree)</label><input type="text" placeholder="you@wishtreetech.com" value={to} onChange={(e) => setTo(e.target.value)} /></div>
          <div><label>CC (optional)</label><input type="text" placeholder="name@client.com" value={cc} onChange={(e) => setCc(e.target.value)} /></div>
        </div>
        <div className="row" style={{ marginTop: 10 }}>
          <button className="btn" onClick={() => act(async () => { const x = await code.saveRecipients(name, split(to), split(cc)); accept(x); return x; }, "Remembered for this project.")}>Remember these addresses</button>
        </div>
        {d.too_big && (
          <>
            <Alert>The zip is {d.size_mb} MB: too big for e-mail (the usual limit is {d.max_mb} MB). Share it through OneDrive and send the link instead.</Alert>
            {d.laptop && d.onedrive && <button className="btn" onClick={() => act(() => code.toOneDrive(name))}>☁ Put the zip in OneDrive</button>}
            {(!d.laptop || !d.onedrive) && <Help>Upload the zip to OneDrive or SharePoint (<a href="https://www.office.com/launch/onedrive" target="_blank" rel="noreferrer">open OneDrive</a>), choose Share → Copy link and paste the link below.</Help>}
            <label htmlFor="od-link" style={{ marginTop: 10 }}>OneDrive link to the zip</label>
            <input id="od-link" type="text" placeholder="https://…sharepoint.com/… or https://1drv.ms/…" value={link} onChange={(e) => setLink(e.target.value.trim())} />
            {link && !linkOk && <Alert kind="bad">The link should start with https://</Alert>}
          </>
        )}
      </Card>

      <Card>
        <h2>Ready-made message for the client's team</h2>
        <pre className="sql">{handover}</pre>
        <div className="row">
          <button className="btn" onClick={() => navigator.clipboard.writeText(handover).then(() => { setCopied(true); window.setTimeout(() => setCopied(false), 2000); })}>{copied ? "Copied ✓" : "Copy the message"}</button>
          {d.laptop && (
            <button className="btn primary" disabled={!to || (d.too_big && !linkOk)}
              title="Opens a new e-mail with the message and the zip attached. Nothing is sent until you press Send in your mail program."
              onClick={() => act(() => code.openMail(name, split(to), split(cc), link))}>📧 {d.too_big ? "Open mail with the OneDrive link" : "Open mail with the zip attached"}</button>
          )}
        </div>
        {!d.laptop && <Help>In the Databricks app, download the zip and send the message from your own mail program.</Help>}
        {msg && <Alert kind={msg.ok ? "ok" : "bad"}>{msg.text}</Alert>}
      </Card>
    </>
  );
}
