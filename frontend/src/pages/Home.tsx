import { Me } from "../api/client";
import { Help } from "../components/ui";

const PHASES = [
  { key: "assessment", icon: "🔍", title: "Assessment", who: "Read the client's code and size the work",
    points: ["Open the code from a folder, a zip or a Git repository", "See what converts by itself and what needs a person", "Share one zip with Wishtree"] },
  { key: "code-migration", icon: "🧩", title: "Code migration", who: "Convert and deploy the code to Databricks",
    points: ["Convert SQL and ETL to Databricks", "Deploy it, fix what is left (with AI help if allowed)", "Run the converted ETL on a timetable"] },
  { key: "data-migration", icon: "🚚", title: "Data migration", who: "Copy the data and prove it matches",
    points: ["Map the source tables to Databricks tables", "Copy the data", "Compare row counts and column checks"] },
];

export function Home({ me }: { me: Me | null }) {
  const has = (m: string) => !me || me.modules.includes(m);
  return (
    <>
      <p className="eyebrow">Wishtree</p>
      <h1 style={{ fontSize: 32 }}>WishBridge</h1>
      <Help>Move a data warehouse and the ETL that loads it to a new platform: assess, convert, deploy, copy the data and prove it matches. Databricks and Snowflake are fully supported; Microsoft Fabric, BigQuery and Redshift as targets are in preview. Choose where you are.</Help>
      <div className="tiles">
        {PHASES.filter((p) => has(p.key)).map((p, i) => (
          <a key={p.key} className="tile" href={`/app/#/migrate/${p.key}`}>
            <span className="eyebrow">{i + 1} · {p.title}</span>
            <h2>{p.icon} {p.title}</h2>
            <p className="muted" style={{ margin: 0 }}>{p.who}</p>
            <ul>{p.points.map((t) => <li key={t}>{t}</li>)}</ul>
            <div className="go"><span className="open">Open →</span></div>
          </a>
        ))}
      </div>
      <p style={{ marginTop: 18 }}><a href="/app/#/migrate/system">🩺 System check</a> <span className="muted">– is everything WishBridge needs installed and signed in?</span></p>
    </>
  );
}
