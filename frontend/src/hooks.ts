import { useEffect, useRef, useState } from "react";

/** The page address after the # (e.g. "/project/acme"): a hash router, so the server needs no extra routes. */
export function useRoute(): string {
  const read = () => window.location.hash.replace(/^#/, "") || "/";
  const [route, setRoute] = useState(read);
  useEffect(() => {
    const on = () => setRoute(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}

export const go = (route: string) => {
  window.location.hash = route;
};

/** Run an async call when the page opens (and when `deps` change); keeps loading and error state. */
export function useLoad<T>(load: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const seen = useRef(0);
  useEffect(() => {
    let live = true;
    if (seen.current === tick) setData(null); // a different thing is asked for: do not show the old answer meanwhile
    seen.current = tick;
    setLoading(true);
    load()
      .then((d) => live && (setData(d), setError("")))
      .catch((e) => live && setError(e.message))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  return { data, error, loading, reload: () => setTick((t) => t + 1) };
}

import { RunStatus, api } from "./api/client";

/** Follow the last run of a project: asks every 2 seconds while it is running, calls onChange when the state changes. */
export function useRunStatus(name: string, onChange?: () => void) {
  const [status, setStatus] = useState<RunStatus | null>(null);
  const [error, setError] = useState("");
  const [nudge, setNudge] = useState(0);
  const running = status?.state === "running";
  useEffect(() => {
    let live = true;
    let timer = 0;
    const poll = async () => {
      try {
        const s = await api.status(name);
        if (!live) return;
        setStatus((old) => {
          if (old && old.state !== s.state) window.setTimeout(() => onChange?.(), 0);
          return s;
        });
        if (s.state === "running") timer = window.setTimeout(poll, 2000);
      } catch (e) {
        if (live) setError((e as Error).message);
      }
    };
    timer = window.setTimeout(poll, 0);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [name, nudge, running]);
  return { status, setStatus: (s: RunStatus) => (setStatus(s), setNudge((n) => n + 1)), error };
}
