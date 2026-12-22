import { FormEvent, ReactNode, useEffect, useState } from "react";
import { AdminData, AdminSettings, suite } from "../api/client";
import { Alert, Card, Help, Pill } from "../components/ui";

type User = AdminData["users"][string];

function Modal({ title, sub, onClose, children }: { title: ReactNode; sub?: ReactNode; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    const key = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [onClose]);
  return (
    <div className="dialog-back" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="dialog admin-dialog" role="dialog" aria-label={typeof title === "string" ? title : "Person"}>
        <div className="row" style={{ justifyContent: "space-between", alignItems: "flex-start", gap: 12 }}>
          <div>
            <h2 style={{ margin: 0 }}>{title}</h2>
            {sub && <div className="muted" style={{ marginTop: 4 }}>{sub}</div>}
          </div>
          <button type="button" className="btn" onClick={onClose}>Done</button>
        </div>
        {children}
      </div>
    </div>
  );
}

function ModuleBoxes({ data, picked, onChange, disabled }: { data: AdminData; picked: string[]; onChange: (m: string[]) => void; disabled?: (m: string) => boolean }) {
  return (
    <div className="admin-modules">
      {data.modules.map((m) => (
        <label key={m} className="admin-check">
          <input
            type="checkbox"
            checked={picked.includes(m)}
            disabled={!data.offered.includes(m) || !!disabled?.(m)}
            onChange={(e) => onChange(e.target.checked ? [...picked, m] : picked.filter((x) => x !== m))}
          />
          <span>{data.labels[m]}</span>
        </label>
      ))}
    </div>
  );
}

/** Ready-made access, so most people are added with one click; "Choose" ticks modules by hand. */
const PRESETS: { key: string; label: string; hint: string; mods: string[] | null }[] = [
  { key: "full", label: "Full access", hint: "Every module", mods: [] },
  { key: "migrate", label: "Migration team", hint: "Assessment, code and data migration", mods: ["assessment", "code-migration", "data-migration"] },
  { key: "assess", label: "Assessment only", hint: "Just the first step", mods: ["assessment"] },
  { key: "custom", label: "Choose…", hint: "Tick the modules yourself", mods: null },
];

const initial = (email: string) => (email.trim()[0] || "?").toUpperCase();

export function Admin() {
  const [data, setData] = useState<AdminData | null>(null);
  const [settings, setSettings] = useState<AdminSettings | null>(null);
  const [fatal, setFatal] = useState("");
  const [msg, setMsg] = useState<{ text: string; bad: boolean } | null>(null);
  const [managing, setManaging] = useState("");
  const [adding, setAdding] = useState(false);
  const [newEmail, setNewEmail] = useState("");
  const [newPw, setNewPw] = useState("");
  const [preset, setPreset] = useState("migrate");
  const [newMods, setNewMods] = useState<string[]>([]);
  const [newAdmin, setNewAdmin] = useState(false);
  const [resetPw, setResetPw] = useState("");
  const [def, setDef] = useState<string[]>([]);
  const [offered, setOffered] = useState<string[]>([]);

  async function load() {
    try {
      const d = await suite.admin.users();
      setData(d);
      setDef(d.default);
      const s = await suite.admin.settings();
      setSettings(s);
      setOffered(s.modules.length ? s.modules : s.all_modules);
    } catch (e) {
      setFatal((e as Error).message);
    }
  }
  useEffect(() => {
    load();
  }, []);

  async function act(text: string, fn: () => Promise<unknown>) {
    setMsg(null);
    try {
      await fn();
      setMsg({ text, bad: false });
    } catch (e) {
      setMsg({ text: (e as Error).message, bad: true });
    }
    load();
  }

  if (fatal) return <Alert kind="bad">{fatal}</Alert>;
  if (!data) return <p className="muted">Loading…</p>;
  const own = data.mode === "password";
  const boss = data.can_manage_admins;
  const people = Object.entries(data.users).sort(([a, x], [b, y]) => Number(y.superadmin) - Number(x.superadmin) || Number(y.admin) - Number(x.admin) || a.localeCompare(b));
  const everything = (u: User) => u.superadmin || (u.admin && !u.limited);
  const access = (u: User) => (everything(u) ? "Everything" : u.modules.length ? u.modules.map((m) => data.labels[m]).join(", ") : "No access yet");

  const presetModules = (key: string) => {
    const p = PRESETS.find((x) => x.key === key);
    if (!p || p.mods === null) return newMods;
    return (p.mods.length ? p.mods : data.modules).filter((m) => data.offered.includes(m));
  };

  const person = managing ? data.users[managing] : undefined;
  const self = managing === data.me;
  const locked = !!person && (person.superadmin || (person.admin && !boss)); // not this person's to change

  function add(e: FormEvent) {
    e.preventDefault();
    act(`Added ${newEmail}.`, async () => {
      await suite.admin.save({ email: newEmail, password: newPw || null, modules: presetModules(preset), admin: newAdmin });
      setAdding(false);
      setNewEmail("");
      setNewPw("");
      setPreset("migrate");
      setNewMods([]);
      setNewAdmin(false);
    });
  }

  return (
    <>
      <div className="head-row">
        <div>
          <h1>Admin</h1>
          <div className="muted">Signed in as {data.me}</div>
        </div>
        <button type="button" className="btn primary" onClick={() => setAdding(true)}>+ Add person</button>
      </div>
      {msg && !managing && !adding && <Alert kind={msg.bad ? "bad" : "ok"}>{msg.text}</Alert>}

      <Card>
        <h2>People · {people.length}</h2>
        <Help>
          {own
            ? "Pick what each person may use. A super administrator has everything and cannot be changed. Other administrators get only what the super administrator gives them."
            : "People sign in through Databricks, so there is no password here. Add their email and pick what they may use."}
        </Help>
        {people.length === 0 && <p className="muted">Nobody yet. Add the first person.</p>}
        <div className="people">
          {people.map(([email, u]) => (
            <div className="person" key={email}>
              <span className="avatar" aria-hidden>{initial(email)}</span>
              <div className="person-main">
                <div className="person-mail">
                  {email}
                  {email === data.me && <span className="muted"> (you)</span>}{" "}
                  {u.superadmin ? <Pill>Super admin</Pill> : u.admin ? <Pill>Administrator</Pill> : u.from_installer ? <Pill>Installer</Pill> : null}
                  {u.disabled && <Pill kind="bad">Disabled</Pill>}
                </div>
                <div className="person-sub">{access(u)}</div>
              </div>
              <button type="button" className="btn" onClick={() => { setManaging(email); setMsg(null); setResetPw(""); }}>Manage</button>
            </div>
          ))}
        </div>
      </Card>

      <Card>
        <details className="admin-settings">
          <summary>
            <h2>Settings</h2>
            <span className="muted"> · modules offered, new accounts</span>
          </summary>

          <h3>Modules this installation offers</h3>
          <p className="muted">Nobody can be given a module that is off here. Changes apply at once, for everyone.</p>
          <div className="admin-modules">
            {settings?.all_modules.map((m) => (
              <label key={m} className="admin-check">
                <input type="checkbox" checked={offered.includes(m)} onChange={(e) => setOffered(e.target.checked ? [...offered, m] : offered.filter((x) => x !== m))} />
                <span>{settings.labels[m]}</span>
              </label>
            ))}
          </div>

          <p><button className="btn primary" onClick={() => act("Settings saved.", () => suite.admin.saveSettings({ modules: offered, genie_space_id: settings?.genie_space_id ?? "" }))}>Save settings</button></p>

          <h3>People who are not listed</h3>
          <p className="muted">Someone who signs in but is not in the list gets only what is ticked here. Normally nothing.</p>
          <ModuleBoxes data={data} picked={def} onChange={setDef} />
          <p><button className="btn" onClick={() => act("Saved.", () => suite.admin.setDefault(def))}>Save</button></p>

          {settings && (
            <>
              <h3>About this installation</h3>
              <p className="muted">Fixed when the app was deployed; change it by deploying again.</p>
              <dl className="admin-about">
                {(
                  [
                    ["App", settings.installation.app],
                    ["Sign-in", settings.installation.login === "sso" ? "Databricks (single sign-on)" : settings.installation.login === "password" ? "WishBridge's own login" : "Off"],
                    ["Users and settings", settings.installation.state],
                    ["Projects", settings.installation.projects || "—"],
                    ["SQL warehouse", settings.installation.warehouse || "—"],
                    ["Modules set at deployment", settings.installation.modules_from_deploy],
                  ] as [string, string][]
                ).map(([k, v]) => (
                  <div key={k}><dt>{k}</dt><dd>{v}</dd></div>
                ))}
              </dl>
            </>
          )}
        </details>
      </Card>

      {adding && (
        <Modal title="Add a person" sub="They can sign in as soon as you add them." onClose={() => setAdding(false)}>
          {msg?.bad && <Alert kind="bad">{msg.text}</Alert>}
          <form onSubmit={add} className="admin-form">
            <label htmlFor="n-email">Email</label>
            <input id="n-email" type="email" required placeholder="name@company.com" value={newEmail} onChange={(e) => setNewEmail(e.target.value)} autoFocus />
            {own && (
              <>
                <label htmlFor="n-pw">Password <span className="muted">(they can use it to sign in; at least 8 characters)</span></label>
                <input id="n-pw" type="password" autoComplete="new-password" placeholder="Choose a password" value={newPw} onChange={(e) => setNewPw(e.target.value)} />
              </>
            )}
            <label>What can they use?</label>
            <div className="presets">
              {PRESETS.filter((p) => p.key !== "full" || data.offered.length > 0).map((p) => (
                <label key={p.key} className={`preset ${preset === p.key ? "on" : ""}`}>
                  <input type="radio" name="preset" checked={preset === p.key} onChange={() => { setPreset(p.key); if (p.mods === null) setNewMods(newMods); }} />
                  <b>{p.label}</b>
                  <span className="muted">{p.hint}</span>
                </label>
              ))}
            </div>
            {preset === "custom" && <ModuleBoxes data={data} picked={newMods} onChange={setNewMods} />}
            {boss && (
              <label className="admin-check" style={{ marginTop: 6 }}>
                <input type="checkbox" checked={newAdmin} onChange={(e) => setNewAdmin(e.target.checked)} />
                <span>Make them an administrator <span className="muted">(they can add people and see this page)</span></span>
              </label>
            )}
            <div className="row" style={{ marginTop: 16 }}>
              <button className="btn primary" disabled={!newEmail.trim()}>Add person</button>
              <button type="button" className="btn" onClick={() => setAdding(false)}>Cancel</button>
            </div>
          </form>
        </Modal>
      )}

      {managing && person && (
        <Modal
          title={managing}
          sub={<>{person.superadmin ? <Pill>Super admin</Pill> : person.admin ? <Pill>Administrator</Pill> : null}{self && <span> You</span>} {access(person)}</>}
          onClose={() => setManaging("")}
        >
          {msg && <Alert kind={msg.bad ? "bad" : "ok"}>{msg.text}</Alert>}
          {locked && <Alert>{person.superadmin ? "A super administrator has everything and cannot be changed." : "Only the super administrator can change another administrator."}</Alert>}

          <h3>What they can use</h3>
          <div className="admin-modules">
            {data.modules.map((m) => (
              <label key={m} className="admin-check">
                <input
                  type="checkbox"
                  checked={everything(person) || person.modules.includes(m)}
                  disabled={locked || !data.offered.includes(m) || (everything(person) && person.admin)}
                  onChange={(e) => {
                    const next = e.target.checked ? [...person.modules, m] : person.modules.filter((x) => x !== m);
                    act(`Saved ${managing}.`, () => suite.admin.save({ email: managing, modules: next }));
                  }}
                />
                <span>{data.labels[m]}</span>
              </label>
            ))}
          </div>

          <h3>Role and status</h3>
          <label className="admin-check">
            <input type="checkbox" checked={person.admin} disabled={person.superadmin || !boss} onChange={(e) => act(`Saved ${managing}.`, () => suite.admin.save({ email: managing, admin: e.target.checked }))} />
            <span>Administrator <span className="muted">(can add people and see this page)</span></span>
          </label>
          <label className="admin-check">
            <input type="checkbox" checked={!person.disabled} disabled={self || locked} onChange={(e) => act(`Saved ${managing}.`, () => suite.admin.save({ email: managing, disabled: !e.target.checked }))} />
            <span>Active <span className="muted">(untick to stop them signing in without deleting them)</span></span>
          </label>

          {own && (!person.admin || boss || self) && (
            <>
              <h3>Password</h3>
              <div className="row">
                <input type="password" autoComplete="new-password" placeholder="New password (at least 8 characters)" value={resetPw} onChange={(e) => setResetPw(e.target.value)} aria-label="New password" style={{ flex: 1 }} />
                <button type="button" className="btn" disabled={resetPw.length < 8}
                  onClick={() => act(`Password of ${managing} changed. Tell them the new one.`, async () => { await suite.admin.save({ email: managing, password: resetPw }); setResetPw(""); })}>
                  Set password
                </button>
              </div>
            </>
          )}

          {!(person.superadmin || self || (person.admin && !boss)) && (
            <>
              <h3>Remove</h3>
              <button type="button" className="btn danger"
                onClick={() => window.confirm(`Delete ${managing}? They lose all access.`) && act(`Deleted ${managing}.`, async () => { await suite.admin.remove(managing); setManaging(""); })}>
                Delete this person
              </button>
            </>
          )}
        </Modal>
      )}
    </>
  );
}
