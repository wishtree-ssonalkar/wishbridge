import { FormEvent, KeyboardEvent, ReactNode, useEffect, useLayoutEffect, useState } from "react";
import { AuthState, suite } from "../api/client";
import { PRODUCT } from "../components/Layout";
import { Alert } from "../components/ui";

type View = "signin" | "signup" | "reset" | "setup";

const SAFE = (path: string | null) => (path && path.startsWith("/") && !path.startsWith("//") ? path : "/");

const Icon = ({ d, extra }: { d: string; extra?: string }) => (
  <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
    <path d={d} />
    {extra && <path d={extra} />}
  </svg>
);
const MAIL = "M4 6h16v12H4z";
const LOCK = "M6 11h12v9H6z";

/** How strong a password looks, 0 to 3: length first, then a mix of letters, digits and symbols. */
function strength(pw: string, min: number): number {
  if (pw.length < min) return pw ? 1 : 0;
  const kinds = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((r) => r.test(pw)).length;
  return pw.length >= 12 && kinds >= 3 ? 3 : kinds >= 2 || pw.length >= 12 ? 2 : 1;
}

function Field({ id, label, icon, children, hint }: { id: string; label: string; icon: ReactNode; children: ReactNode; hint?: ReactNode }) {
  return (
    <div className="auth-field">
      <label htmlFor={id}>{label}</label>
      <div className="auth-input">
        <span className="auth-ico">{icon}</span>
        {children}
      </div>
      {hint && <div className="auth-hint">{hint}</div>}
    </div>
  );
}

export function LoginPage({ setupPage }: { setupPage: boolean }) {
  const [state, setState] = useState<AuthState | null>(null);
  const [view, setView] = useState<View>("signin");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [show, setShow] = useState(false);
  const [caps, setCaps] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useLayoutEffect(() => {
    document.documentElement.classList.add("sc360");
    return () => document.documentElement.classList.remove("sc360");
  }, []);
  const next = SAFE(new URLSearchParams(window.location.search).get("next"));

  useEffect(() => {
    suite
      .authState()
      .then((s) => {
        if (s.mode !== "password") return void (window.location.href = "/"); // Databricks signs people in
        if (s.person) return void (window.location.href = next);
        setState(s);
        // The first run: nobody can sign in yet, so the first person makes the administrator.
        if (!s.has_admin || (setupPage && !s.has_admin)) setView("setup");
      })
      .catch((e) => setError(e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // In the Databricks app the email is the one Databricks signed the person in with: it cannot be typed over
  const locked = !!state?.confirmed_email && view !== "signin";
  useEffect(() => {
    if (locked && state) setEmail(state.confirmed_email);
  }, [locked, state]);

  const go = (v: View) => {
    setView(v);
    setError("");
    setAgain("");
    setShow(false);
  };
  const min = state?.min_password ?? 8;
  const creating = view !== "signin";
  const score = strength(password, min);
  const matches = !!again && password === again;
  const canSubmit = !busy && !!email.trim() && !!password && (!creating || (password.length >= min && matches));

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError("");
    if (creating && password !== again) return setError("The two passwords are not the same.");
    setBusy(true);
    try {
      await suite[view === "signin" ? "login" : view](email, password);
      window.location.href = view === "setup" ? "/admin" : next;
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }
  const caret = (e: KeyboardEvent) => setCaps(e.getModifierState?.("CapsLock") ?? false);

  const text: Record<View, { title: string; sub: string; button: string }> = {
    signin: { title: "Welcome back", sub: "Sign in to continue to WishBridge.", button: "Sign in" },
    signup: { title: "Create your account", sub: "Choose a password. You start with the assessment, and an administrator can give you more.", button: "Create account" },
    reset: { title: "Reset your password", sub: "Choose a new password for your own account.", button: "Save new password" },
    setup: { title: "Set up the administrator", sub: "You are the first person here. This account adds people, decides who can use what, and changes the settings.", button: "Create administrator account" },
  };
  const t = text[view];
  // On a laptop nobody can confirm who is asking, so a forgotten password is the administrator's to reset
  const noReset = view === "reset" && !!state && !state.confirmed_email;
  const logo = <><span className="mark" aria-hidden>W</span><span><b>{PRODUCT.first}</b><small>{PRODUCT.second}</small></span></>;

  return (
    <div className="auth">
      <aside className="auth-brand">
        <div className="auth-logo">{logo}</div>
        <div className="auth-pitch">
          <h1>Move your supply chain warehouse to Databricks. Then run it.</h1>
          <ul>
            <li><span>1</span><div><b>Migrate</b>Assess the code, convert it, copy the data and prove it matches.</div></li>
            <li><span>2</span><div><b>Understand</b>Stock, orders, suppliers and forecasts on the data you migrated.</div></li>
            <li><span>3</span><div><b>Decide</b>What to order today, what may run out, and why demand is moving.</div></li>
          </ul>
        </div>
        <small className="auth-foot">Wishtree Technologies</small>
      </aside>

      <main className="auth-main">
        <div className="auth-card">
          <div className="auth-logo compact">{logo}</div>
          {view === "setup" && <span className="auth-badge">First time here</span>}
          <h2>{state ? t.title : "One moment…"}</h2>
          <p className="muted">{state ? (noReset ? "Your administrator can do this for you." : t.sub) : "Loading…"}</p>

          {state && noReset && (
            <>
              <Alert>We cannot confirm that this is you from here, so an administrator has to reset your password: ask them to open <b>Admin</b>, find your email and choose <b>Reset password</b>.</Alert>
              <button type="button" className="btn primary auth-submit" onClick={() => go("signin")}>Back to sign in</button>
            </>
          )}

          {state && !noReset && (
            <form onSubmit={submit} noValidate>
              {view === "setup" && state.named_admins && <Alert>Use the administrator email set up for this app.</Alert>}
              <Field id="email" label="Email" icon={<Icon d={MAIL} extra="M4 7l8 6 8-6" />}>
                <input id="email" type="email" inputMode="email" autoComplete="username" placeholder="you@company.com" required value={email} readOnly={locked}
                  onChange={(e) => setEmail(e.target.value)} autoFocus />
              </Field>
              <Field id="password" label="Password" icon={<Icon d={LOCK} extra="M8 11V8a4 4 0 0 1 8 0v3" />}
                hint={caps ? <span className="warn">Caps Lock is on</span> : creating ? `At least ${min} characters.` : undefined}>
                <input id="password" type={show ? "text" : "password"} autoComplete={creating ? "new-password" : "current-password"} placeholder={creating ? "Choose a password" : "Your password"} required
                  value={password} onChange={(e) => setPassword(e.target.value)} onKeyUp={caret} onKeyDown={caret} />
                <button type="button" className="auth-eye" aria-label={show ? "Hide password" : "Show password"} aria-pressed={show} onClick={() => setShow(!show)}>{show ? "Hide" : "Show"}</button>
              </Field>
              {creating && (
                <>
                  <div className="auth-meter" aria-label="Password strength" data-score={score}>
                    <i /><i /><i />
                    <span>{["", "Too weak", "Fair", "Strong"][score]}</span>
                  </div>
                  <Field id="again" label="Repeat the password" icon={<Icon d={LOCK} extra="M8 11V8a4 4 0 0 1 8 0v3" />}
                    hint={again ? (matches ? <span className="ok">The passwords match</span> : <span className="warn">The passwords do not match yet</span>) : undefined}>
                    <input id="again" type={show ? "text" : "password"} autoComplete="new-password" placeholder="Type it again" required value={again} onChange={(e) => setAgain(e.target.value)} />
                  </Field>
                </>
              )}
              {error && <Alert kind="bad">{error}</Alert>}
              <button className="btn primary auth-submit" disabled={!canSubmit}>
                {busy ? <><span className="auth-spin" aria-hidden /> Please wait…</> : t.button}
              </button>
            </form>
          )}

          {state && !noReset && (
            <div className="auth-links">
              {view === "signin" ? (
                <>
                  <button className="btn link" onClick={() => go("reset")}>Forgot password?</button>
                  <span>New here? <button className="btn link" onClick={() => go("signup")}>Create an account</button></span>
                </>
              ) : view === "setup" ? (
                state.has_admin ? <button className="btn link" onClick={() => go("signin")}>Back to sign in</button> : <span className="muted">After this you add everyone else on the Admin page.</span>
              ) : (
                <button className="btn link" onClick={() => go("signin")}>← Back to sign in</button>
              )}
            </div>
          )}
          {state && view === "signin" && <p className="auth-help">Need access to WishBridge? Ask your administrator.</p>}
          {!state && error && <Alert kind="bad">{error}</Alert>}
        </div>
      </main>
    </div>
  );
}
