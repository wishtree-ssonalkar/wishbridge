import { ReactNode, useState } from "react";
import { Me } from "../api/client";

// The name and logo of the product: change them here to re-brand the app.
export const PRODUCT = { first: "Wishtree", second: "WishBridge" };

const THEMES: [string, string][] = [["auto", "Auto"], ["light", "Light"], ["dark", "Dark"]];
function applyTheme(t: string) {
  if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
  else document.documentElement.removeAttribute("data-theme");
}
applyTheme(localStorage.getItem("theme") || "auto");

type Nav = { href: string; label: string; show: boolean; active: boolean };

export function Layout({ me, children, here = "" }: { me: Me | null; children: ReactNode; here?: string }) {
  const has = (m: string) => !me || me.modules.includes(m);
  const items: Nav[] = [
    { href: "/app/#/", label: "Home", show: true, active: here === "home" },
    { href: "/app/#/migrate/assessment", label: "Assessment", show: has("assessment"), active: here === "assessment" },
    { href: "/app/#/migrate/code-migration", label: "Code migration", show: has("code-migration"), active: here === "code-migration" },
    { href: "/app/#/migrate/data-migration", label: "Data migration", show: has("data-migration"), active: here === "data-migration" },
    { href: "/app/#/migrate/system", label: "System check", show: true, active: here === "system" },
  ];
  const [theme, setTheme] = useState(localStorage.getItem("theme") || "auto");
  const pick = (t: string) => { localStorage.setItem("theme", t); setTheme(t); applyTheme(t); };
  return (
    <div className="shell">
      <header className="appbar">
        <a className="brand" href="/app/#/" title="Home">
          <span className="mark" aria-hidden>W</span>
          <span className="brand-text">{PRODUCT.first} <span>{PRODUCT.second}</span></span>
        </a>
        <nav className="appnav" aria-label="Main">
          {items.filter((i) => i.show).map((i) => <a key={i.label} className={i.active ? "active" : ""} href={i.href}>{i.label}</a>)}
        </nav>
        <div className="appbar-right">
          <div className="theme-pick" role="group" aria-label="Colour theme">
            {THEMES.map(([k, label]) => <button key={k} type="button" className={theme === k ? "on" : ""} onClick={() => pick(k)} title={k === "auto" ? "Follow the computer's setting" : `${label} theme`}>{label}</button>)}
          </div>
          {me?.person && <span className="who" title={me.person}>{me.person}</span>}
        </div>
      </header>
      <div className="content">
        <main className="page">{children}</main>
      </div>
    </div>
  );
}
