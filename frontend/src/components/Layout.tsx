import { ReactNode, useEffect, useLayoutEffect, useState } from "react";
import { Me, suite } from "../api/client";

// The name and logo of the product: change them here to re-brand the app.
export const PRODUCT = { first: "Wishtree", second: "WishBridge" };

function applyTheme(t: string) {
  if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
  else document.documentElement.removeAttribute("data-theme");
}
applyTheme(localStorage.getItem("theme") || "auto");

/** The frame of every page: the same header (modules menu, sections, light/dark) and teal/navy look as the Supply Chain Suite
 *  (the look itself is html.sc360 in theme.css; charts read their colours from the same page). */
export function Layout({ me, children, here = "" }: { me: Me | null; children: ReactNode; here?: string }) {
  const has = (m: string) => !me || me.modules.includes(m);
  const [menu, setMenu] = useState(false);
  // The menu closes by itself when a page is chosen (the page changes only the address after #, so nothing else would close it) or on Esc.
  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(false);
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    window.addEventListener("hashchange", close);
    window.addEventListener("keydown", esc);
    return () => { window.removeEventListener("hashchange", close); window.removeEventListener("keydown", esc); };
  }, [menu]);
  const [theme, setTheme] = useState(localStorage.getItem("theme") || "auto");
  const pick = (t: string) => { localStorage.setItem("theme", t); setTheme(t); applyTheme(t); };
  useLayoutEffect(() => {
    document.documentElement.classList.add("sc360");
    return () => document.documentElement.classList.remove("sc360");
  }, []);
  async function signOut() {
    await suite.logout();
    window.location.href = "/login";
  }
  const nav: [string, string, string, boolean][] = [
    ["home", "Home", "/app/#/", true],
    ["assessment", "Assessment", "/app/#/migrate/assessment", has("assessment")],
    ["code-migration", "Code migration", "/app/#/migrate/code-migration", has("code-migration")],
    ["data-migration", "Data migration", "/app/#/migrate/data-migration", has("data-migration")],
    ["system", "System check", "/app/#/migrate/system", true],
    ["admin", "Admin", "/admin", !!me?.admin],
  ];
  const dark = theme === "dark" || (theme === "auto" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  const initials = (me?.person ?? "?").split("@")[0].split(/[._-]/).map((p) => p[0]?.toUpperCase() ?? "").slice(0, 2).join("") || "?";
  const name = (me?.person ?? "").split("@")[0].split(/[._-]/).map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join(" ");
  return (
    <div className="shell sc-shell">
      <header className="sc-bar">
        <div className="sc-menu-wrap">
          <button type="button" className="sc-burger" aria-label="Open menu" aria-expanded={menu} onClick={() => setMenu(!menu)}><span /><span /><span /></button>
          {menu && (
            <>
              <div className="sc-menu-back" onClick={() => setMenu(false)} />
              <div className="sc-menu" role="menu" onClick={() => setMenu(false)}>
                <div className="sc-menu-title">Menu</div>
                {nav.filter((n) => n[3]).map(([k, label, href]) => <a key={k} href={href} role="menuitem" className={here === k ? "on" : ""}>{label}</a>)}
                <hr />
                {me?.person && <div className="sc-profile"><span className="sc-avatar">{initials}</span><span><b>{name}</b><small>Profile</small></span></div>}
                {me?.person && <button type="button" onClick={signOut}>Sign out</button>}
              </div>
            </>
          )}
        </div>
        <a className="sc-brand" href="/app/#/" title="Home">
          <span className="sc-logo" aria-hidden>W</span>
          <span><b>{PRODUCT.first}</b><small>{PRODUCT.second}</small></span>
        </a>
        <nav className="sc-nav" aria-label="Main">
          {nav.filter((n) => n[3]).map(([k, label, href]) => <a key={k} className={here === k ? "active" : ""} href={href}>{label}</a>)}
        </nav>
        <div className="sc-right">
          <button type="button" className="sc-theme" aria-label={dark ? "Switch to light mode" : "Switch to dark mode"} title={dark ? "Light mode" : "Dark mode"} onClick={() => pick(dark ? "light" : "dark")}>{dark ? "☀" : "☾"}</button>
        </div>
      </header>
      <div className="content"><main className="page sc-page">{children}</main></div>
    </div>
  );
}
