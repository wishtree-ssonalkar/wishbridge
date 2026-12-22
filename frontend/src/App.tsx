import { useState } from "react";
import { api } from "./api/client";
import { Layout } from "./components/Layout";
import { Alert } from "./components/ui";
import { useLoad, useRoute } from "./hooks";
import { Admin } from "./pages/Admin";
import { Home } from "./pages/Home";
import { LoginPage } from "./pages/Login";
import { ProjectPage } from "./pages/ProjectPage";
import { Goal, Scm } from "./pages/Scm";

const PHASES = ["assessment", "code-migration", "data-migration"];

// Which page: the server hands this one app out at /login, /setup, /admin and /app/. The first three are told apart by
// the address; inside /app/ the part after # picks the screen (so the server needs no extra routes).
export default function App() {
  const hash = useRoute();
  const path = window.location.pathname.replace(/\/+$/, "") || "/";
  if (path === "/login" || path === "/setup") return <LoginPage setupPage={path === "/setup"} />;
  return <Signed path={path} hash={hash} />;
}

function Signed({ path, hash }: { path: string; hash: string }) {
  const { data: me, error } = useLoad(() => api.me());
  const [projectPhase, setProjectPhase] = useState("home");
  let here = "home";
  let page = <Home me={me} />;
  if (path === "/admin") (here = "admin"), (page = <Admin />);
  else if (hash.startsWith("/migrate")) {
    const goal = (hash.split("/")[2] ?? "") as Goal | "" | "system";
    (here = goal || "home"), (page = <Scm goal={goal} />);
  } else if (hash.startsWith("/project/")) {
    (here = projectPhase), (page = <ProjectPage name={decodeURIComponent(hash.slice("/project/".length))} onPhase={setProjectPhase} />);
  }
  if (path !== "/admin" && me && !me.modules.some((m) => PHASES.includes(m))) page = <Alert kind="bad">WishBridge is not available to you. Ask the administrator.</Alert>;
  return <Layout me={me} here={here}>{error ? <Alert kind="bad">{error}</Alert> : page}</Layout>;
}
