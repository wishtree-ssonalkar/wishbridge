import { useState } from "react";
import { api } from "./api/client";
import { Layout } from "./components/Layout";
import { Alert } from "./components/ui";
import { useLoad, useRoute } from "./hooks";
import { Home } from "./pages/Home";
import { ProjectPage } from "./pages/ProjectPage";
import { Goal, Scm } from "./pages/Scm";

// One app: the server hands it out at /app/, and the part after # picks the screen (so the server needs no extra routes).
export default function App() {
  const hash = useRoute();
  const { data: me, error } = useLoad(() => api.me());
  const [projectPhase, setProjectPhase] = useState("home");
  let here = "home";
  let page = <Home me={me} />;
  if (hash.startsWith("/migrate")) {
    const goal = (hash.split("/")[2] ?? "") as Goal | "" | "system";
    (here = goal || "home"), (page = <Scm goal={goal} />);
  } else if (hash.startsWith("/project/")) {
    (here = projectPhase), (page = <ProjectPage name={decodeURIComponent(hash.slice("/project/".length))} onPhase={setProjectPhase} />);
  }
  return <Layout me={me} here={here}>{error ? <Alert kind="bad">{error}</Alert> : page}</Layout>;
}
