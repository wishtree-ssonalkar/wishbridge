"""The AI helper as plain functions (no Streamlit, no web framework): how the AI is connected (Databricks workspace model,
Claude Code, an API key...), fixing many files at once, asking questions, and explaining a problem on a settings or data
screen with fixes the person can tick. The AI only ever sees code, settings and names - never data or passwords.
"""

from __future__ import annotations

import copy
import difflib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml

from wishbridge import hosting
from wishbridge.services import assessment as base
from wishbridge.services import fixing
from wishbridge.services.assessment import ServiceError
from wishbridge.services.migration import _load, _mod
from wishbridge.ui import helpers as h

_JOBS: dict[str, dict[str, Any]] = {}      # "<project>|problem:<page>" and "<project>|question"
_BATCHES: dict[str, dict[str, Any]] = {}   # project -> fix-all run
_SCOPES = {"fix": ("needs-fix",), "fix+review": ("needs-fix", "review")}
_HISTORY: dict[str, list[dict[str, Any]]] = {}


def _ai(raw):
    return _mod(raw, "ai")


def _save_autofix(name: str, **changes: Any) -> None:
    folder, raw, _ = _load(name)
    new = dict(raw)
    new["autofix"] = {**(raw.get("autofix") or {}), **changes}
    h.save_raw(folder, new)
    base._save(folder)


def _model(cfg) -> str:
    return "claude-sonnet-5-5" if cfg.assist_speed == "fast" else cfg.ai_model


# ----------------------------------------------------------------- the connection

def connection(name: str) -> dict[str, Any]:
    """Everything the 'connect with' panel shows."""
    import os

    folder, raw, cfg = _load(name)
    ai = _ai(raw)
    via = cfg.assist_via if cfg.assist_via in ai.VIA else "databricks"
    in_app = hosting.is_app()
    if in_app and via in ("claude-code", "auto", "codex", "gemini-cli"):
        keyed = next((v for v, k in hosting.AI_KEYS.items() if os.environ.get(k.env)), None)
        via = keyed or "databricks"
    backend, how = (ai.assist_backend(via, cfg.profile, cfg.assist_endpoint) if cfg.assist_enabled else (None, "not allowed"))
    keys = {v: {"name": k.name, "help": k.help, "prefix": k.prefix, "env": k.env, "set": bool(os.environ.get(k.env))}
            for v, k in hosting.AI_KEYS.items()}
    return {"allowed": bool(cfg.assist_enabled), "ready": backend is not None, "how": how, "via": via,
            "vias": [{"key": k, "label": v} for k, v in ai.VIA.items()], "endpoint": cfg.assist_endpoint,
            "speed": cfg.assist_speed if cfg.assist_speed in ("fast", "thorough") else "fast", "profile": cfg.profile,
            "app": in_app, "keys": keys, "laptop_only_note": hosting.LAPTOP_ONLY}


def set_connection(name: str, via: str | None = None, endpoint: str | None = None, speed: str | None = None) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    if via is not None:
        changes["via"] = via
    if endpoint is not None:
        changes["endpoint"] = endpoint
    if speed is not None:
        if speed not in ("fast", "thorough"):
            raise ServiceError("Speed is fast or thorough.")
        changes["speed"] = speed
    _save_autofix(name, **changes)
    return connection(name)


def find_models(name: str) -> dict[str, Any]:
    _, raw, cfg = _load(name)
    ai = _ai(raw)
    try:
        found = ai.databricks_claude_endpoints(cfg.profile)
    except ai.AssistError as e:
        raise ServiceError(str(e)) from None
    return {"models": found}


def claude_code_status(name: str, test: bool = False) -> dict[str, Any]:
    if hosting.is_app():
        raise ServiceError(f"{hosting.LAPTOP_ONLY}: Claude Code is signed in on a person's computer.")
    _, raw, cfg = _load(name)
    ai = _ai(raw)
    ok, msg = ai.claude_code_status()
    out: dict[str, Any] = {"signed_in": ok, "message": msg, "tested": None}
    if ok and test:
        works, said = ai.test_claude_code(_model(cfg))
        out["tested"] = {"ok": works, "message": said}
    return out


def claude_code_sign_in(name: str) -> dict[str, Any]:
    if hosting.is_app():
        raise ServiceError(f"{hosting.LAPTOP_ONLY}.")
    _, raw, _ = _load(name)
    problem = _ai(raw).open_claude_sign_in()
    if problem:
        raise ServiceError(problem)
    return {"message": "A sign-in window opened. Finish the sign-in in the browser, then test the connection."}


def api_key(name: str, via: str, value: str, use: bool) -> dict[str, Any]:
    """Test a pasted API key (or the one in use); with `use`, keep it for this run. It is never written to a project."""
    if via not in hosting.AI_KEYS:
        raise ServiceError("Unknown connection.")
    ok, msg = hosting.test_key(via, value)
    if use and value.strip() and (ok or "credits" in msg or "billing" in msg):
        problem = hosting.save_key(via, value.strip())
        msg = f"Key in use. {msg}" + (f" ({problem})" if problem else "")
    return {"ok": ok, "message": msg}


# ----------------------------------------------------------------- fix many files at once

def _has_fix(folder, raw, f: dict[str, Any]) -> bool:
    """A manual fix is saved for this file (by hand or from the AI): it counts as dealt with."""
    try:
        return fixing._h(raw).override_path(folder, f["file"], raw.get("overrides", "overrides")).exists()
    except ValueError:
        return False


def _files(folder, cfg, raw, scope: str) -> list[dict[str, Any]]:
    """The files the AI should still work on: the ones in this scope that have no saved fix yet."""
    if scope not in _SCOPES:
        raise ServiceError("Choose which files the AI should fix.")
    conv = _mod(raw, "state").load_state(cfg).get("convert") or {}
    return [f for f in conv.get("files", []) if f.get("status") in _SCOPES[scope] and not _has_fix(folder, raw, f)]


def scope_counts(name: str) -> dict[str, int]:
    """How many files each scope still holds, and (saved) how many files already have a saved fix."""
    folder, raw, cfg = _load(name)
    out = {s: len(_files(folder, cfg, raw, s)) for s in _SCOPES}
    conv = _mod(raw, "state").load_state(cfg).get("convert") or {}
    out["saved"] = sum(1 for f in conv.get("files", []) if f.get("status") in _SCOPES["fix+review"] and _has_fix(folder, raw, f))
    return out


def _file_request(folder, raw, cfg, f: dict[str, Any], details: str) -> dict[str, Any] | None:
    ai = _ai(raw)
    cur, _manual = fixing._current(folder, raw, f)
    if cur is None:
        return None
    original, _ = fixing._original(raw, cfg, f)
    issues = [f"line {x['line']} [{x['severity']}]: {x['message']}" for x in f.get("findings", [])
              if not x.get("fixed") and x.get("severity") != "info"]
    via = cfg.assist_via if cfg.assist_via in ai.VIA else "databricks"
    return {"file": f["file"], "status": f.get("status", ""), "source": cfg.source.label, "kind": f.get("kind", "sql"),
            "original": original or "(no original file: made from the table definitions read from the database)",
            "current": cur, "issues": issues, "details": details, "model": _model(cfg), "via": via,
            "profile": cfg.profile, "endpoint": cfg.assist_endpoint, "fast": cfg.assist_speed == "fast",
            "context": ai.project_context(cfg, original, cur)}


def batch_start(name: str, scope: str, details: str = "", workers: int = 3) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    if not cfg.assist_enabled:
        raise ServiceError("The AI is off for this project: the client has to agree that the code may be sent to it.")
    ai = _ai(raw)
    cur = _BATCHES.get(folder.name)
    if cur is not None and not cur["done"]:
        raise ServiceError("The AI is already working on the files.")
    reqs = [r for r in (_file_request(folder, raw, cfg, f, details) for f in _files(folder, cfg, raw, scope)) if r]
    if not reqs:
        raise ServiceError("There are no files to fix.")
    via = reqs[0]["via"]
    backend, how = ai.assist_backend(via, cfg.profile, cfg.assist_endpoint)
    if backend is None:
        raise ServiceError(f"The AI connection is {how}. Set it up above first.")
    batch: dict[str, Any] = {"started": time.time(), "finished": None, "total": len(reqs), "results": [], "done": False,
                             "cancel": False, "procs": [], "error": ""}

    def one(req):
        if batch["cancel"]:
            return None
        try:
            s = ai.ask_claude(req["source"], req["kind"], req["original"], req["current"], req["issues"], req["details"],
                              req["model"], req["via"], req["profile"], req["endpoint"], fast=req["fast"],
                              context=req["context"], on_start=batch["procs"].append)
        except Exception as e:  # noqa: BLE001 - one file failing must not stop the others
            s = ai.Suggestion(None, f"Asking the AI failed: {e}", "failed")
        batch["results"].append((req, s))
        return s

    def run():
        try:
            first = one(reqs[0])
            if first is not None and first.status == "signin":
                batch["error"] = first.notes
            elif len(reqs) > 1:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    list(pool.map(one, reqs[1:]))
        finally:
            batch["finished"] = time.time()
            batch["done"] = True

    _BATCHES[folder.name] = batch
    threading.Thread(target=run, daemon=True).start()
    return batch_status(name)


def batch_status(name: str) -> dict[str, Any]:
    folder, _, _ = _load(name)
    b = _BATCHES.get(folder.name)
    if b is None:
        return {"state": "none"}
    secs = round((b["finished"] or time.time()) - b["started"])
    if not b["done"]:
        return {"state": "running", "total": b["total"], "done": len(b["results"]), "seconds": secs}
    order = {"needs-fix": 0, "review": 1}
    rows = sorted(b["results"], key=lambda rs: (order.get(rs[0]["status"], 2), rs[0]["file"]))
    changed = [{"file": r["file"], "status": r["status"], "seconds": round(s.seconds or 0), "notes": s.notes or "",
                "diff": "".join(difflib.unified_diff(r["current"].splitlines(keepends=True), s.sql.splitlines(keepends=True),
                                                     "current", "AI fix"))}
               for r, s in rows if s.status == "ok" and s.sql and s.sql != r["current"]]
    same = [r["file"] for r, s in rows if s.status == "ok" and (not s.sql or s.sql == r["current"])]
    failed = [{"file": r["file"], "notes": s.notes} for r, s in rows if s.status != "ok"]
    return {"state": "done", "error": b["error"], "total": b["total"], "reviewed": len(rows), "seconds": secs,
            "changed": changed, "same": same, "failed": failed}


def batch_cancel(name: str) -> dict[str, Any]:
    folder, _, _ = _load(name)
    b = _BATCHES.get(folder.name)
    if b is not None and not b["done"]:
        b["cancel"] = True
        for proc in list(b["procs"]):
            if proc.poll() is None:
                proc.kill()
        b["finished"], b["done"] = time.time(), True
    return batch_status(name)


def batch_save(name: str, files: list[str]) -> dict[str, Any]:
    folder, raw, _ = _load(name)
    b = _BATCHES.get(folder.name)
    if b is None or not b["done"]:
        raise ServiceError("There is no finished AI run to save.")
    ovr_dir = raw.get("overrides", "overrides")
    saved = []
    for r, s in b["results"]:
        if r["file"] in files and s.status == "ok" and s.sql:
            ovr = fixing._h(raw).override_path(folder, r["file"], ovr_dir)
            ovr.parent.mkdir(parents=True, exist_ok=True)
            ovr.write_text(s.sql, encoding="utf-8")
            saved.append(r["file"])
    _BATCHES.pop(folder.name, None)
    return {"saved": saved, "message": f"Saved {len(saved)} fix{'es' if len(saved) != 1 else ''} as manual fixes. These files now count as fixed and every later conversion uses them; run Convert (or Deploy) again to see them in the converted files."}


def batch_discard(name: str) -> None:
    folder, _, _ = _load(name)
    b = _BATCHES.get(folder.name)
    if b is not None and not b["done"]:
        batch_cancel(name)
    _BATCHES.pop(folder.name, None)


# ----------------------------------------------------------------- questions and problems (one background job each)

def _overview(cfg, raw) -> str:
    conv = _mod(raw, "state").load_state(cfg).get("convert") or {}
    lines = []
    for f in conv.get("files", [])[:300]:
        todo = [x for x in f.get("findings", []) if not x.get("fixed") and x.get("severity") != "info"]
        first = f"; e.g. line {todo[0]['line']}: {todo[0]['message'][:160]}" if todo else ""
        lines.append(f"- {f['file']} [{f.get('status', '')}]: {len(todo)} open issues{first}")
    return "\n".join(lines)


def _backend(cfg, raw):
    ai = _ai(raw)
    if not cfg.assist_enabled:
        raise ServiceError("The AI is off for this project: the client has to agree that the code may be sent to it.")
    via = cfg.assist_via if cfg.assist_via in ai.VIA else "databricks"
    backend, how = ai.assist_backend(via, cfg.profile, cfg.assist_endpoint)
    if backend is None:
        raise ServiceError(f"The AI connection is {how}. Set it up above first.")
    return ai, via


def _start(key: str, work) -> None:
    cur = _JOBS.get(key)
    if cur is not None and not cur["done"]:
        raise ServiceError("The AI is already working on this.")
    job: dict[str, Any] = {"started": time.time(), "done": False, "result": None, "proc": None, "extra": {}}
    _JOBS[key] = job

    def run():
        try:
            job["result"] = work(job)
        except Exception as e:  # noqa: BLE001 - shown to the person
            job["result"] = ("failed", f"Asking the AI failed: {e}")
        job["done"] = True

    threading.Thread(target=run, daemon=True).start()


def ask_question(name: str, question: str, rel: str = "") -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    if not question.strip():
        raise ServiceError("Type a question first.")
    ai, via = _backend(cfg, raw)
    original = current = ""
    kind, issues = "sql", []
    if rel:
        f = fixing._entry(raw, cfg, rel)
        original, _ = fixing._original(raw, cfg, f)
        current = fixing._current(folder, raw, f)[0] or ""
        kind = f.get("kind", "sql")
        issues = [f"line {x['line']} [{x['severity']}]: {x['message']}" for x in f["findings"]
                  if not x["fixed"] and x["severity"] != "info"]
    hist = _HISTORY.get(folder.name, [])
    history = [(i["q"], i["answer"]) for i in reversed(hist[:3]) if i["status"] == "ok"]
    q = question.strip()

    def work(job):
        s = ai.ask_question(q, cfg.source.label, kind, original, current, issues, _overview(cfg, raw),
                            ai.project_context(cfg, original, current), _model(cfg), via, cfg.profile, cfg.assist_endpoint,
                            fast=cfg.assist_speed == "fast", history=history, file=rel,
                            on_start=lambda p: job.__setitem__("proc", p))
        _HISTORY.setdefault(folder.name, []).insert(0, {
            "id": str(time.time()), "q": q, "file": rel, "current": current, "answer": s.notes, "sql": s.sql or "",
            "status": s.status, "seconds": round(s.seconds or 0)})
        return ("ok", "")

    _start(f"{folder.name}|question", work)
    return question_state(name)


def question_state(name: str) -> dict[str, Any]:
    folder, _, _ = _load(name)
    job = _JOBS.get(f"{folder.name}|question")
    running = job is not None and not job["done"]
    items = []
    for i in _HISTORY.get(folder.name, [])[:10]:
        diff = ""
        if i["sql"]:
            diff = "".join(difflib.unified_diff(i["current"].splitlines(keepends=True), i["sql"].splitlines(keepends=True),
                                                "current", "AI change"))
        items.append({"id": i["id"], "q": i["q"], "file": i["file"], "answer": i["answer"], "status": i["status"],
                      "seconds": i["seconds"], "diff": diff, "can_use": bool(i["sql"] and i["file"])})
    return {"running": running, "seconds": round(time.time() - job["started"]) if running else 0, "items": items}


def use_answer(name: str, item_id: str) -> dict[str, Any]:
    folder, raw, _ = _load(name)
    for i in _HISTORY.get(folder.name, []):
        if i["id"] == item_id and i["sql"] and i["file"]:
            ovr = fixing._h(raw).override_path(folder, i["file"], raw.get("overrides", "overrides"))
            ovr.parent.mkdir(parents=True, exist_ok=True)
            ovr.write_text(i["sql"], encoding="utf-8")
            i["sql"] = ""
            return {"message": f"Saved as a manual fix for {i['file']}. Run Convert (or Deploy) again to apply it."}
    raise ServiceError("That answer has no change to use.")


def clear_questions(name: str) -> None:
    folder, _, _ = _load(name)
    _HISTORY.pop(folder.name, None)


def cancel_job(name: str, key: str) -> None:
    folder, _, _ = _load(name)
    job = _JOBS.pop(f"{folder.name}|{key}", None)
    proc = (job or {}).get("proc")
    if proc is not None and proc.poll() is None:
        proc.kill()


# ---- problems on settings / data screens

def _settings_text(raw: dict) -> str:
    keep = {"source": raw.get("source"), "phase": raw.get("phase"),
            "databricks": {k: v for k, v in (raw.get("databricks") or {}).items()
                           if k in ("profile", "host", "catalog", "schema", "warehouse_id")},
            "schema_map": raw.get("schema_map") or {},
            "data": {k: v for k, v in (raw.get("data") or {}).items() if k != "tables"},
            "source_db": {k: v for k, v in (raw.get("source_db") or {}).items() if "pass" not in k.lower()}}
    return yaml.safe_dump(keep, sort_keys=False, allow_unicode=True)


def _tables_text(cfg, raw, targets: list[str]) -> str:
    lines = ["Mapping (source -> Databricks table, column mapping, filter):"]
    for t in cfg.tables:
        lines.append(f"- {t.source} -> {t.target}" + (f"; columns {t.columns}" if t.columns else "")
                     + (f"; only rows where {t.where}" if t.where else "") + ("" if t.load else "; compare only"))
    inv = (_mod(raw, "state").load_state(cfg).get("inventory") or {}).get("tables") or []
    wanted = {x.lower() for x in targets}
    sources = {t.source.lower() for t in cfg.tables if t.target.lower() in wanted}
    for t in inv:
        nm = f"{t.get('schema')}.{t.get('table')}"
        if nm.lower() in sources:
            lines.append(f"Source {nm}: " + ", ".join(f"{c['name']} {c['type']}" for c in t.get("columns", [])))
    if targets:
        try:
            wh = _mod(raw, "dbx").Warehouse(cfg)
            columns = _mod(raw, "reconcile")._columns
            for target in targets[:6]:
                try:
                    lines.append(f"Databricks {target}: " + ", ".join(f"{c} {t}" for c, t in columns(wh, target).items()))
                except Exception as e:  # noqa: BLE001 - a missing table is part of the problem
                    lines.append(f"Databricks {target}: could not be read ({str(e).splitlines()[0][:160]})")
        except Exception:  # noqa: BLE001 - no workspace: the AI still has the rest
            pass
    return "\n".join(lines)


def ask_problem(name: str, page: str, problems: list[str], targets: list[str] | None = None, details: str = "") -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    problems = [p for p in problems if p]
    if not problems:
        raise ServiceError("There is no problem to explain.")
    ai, via = _backend(cfg, raw)
    settings, tables = _settings_text(raw), _tables_text(cfg, raw, targets or [])

    def work(job):
        s = ai.ask_problem(page, problems, settings, tables, details, ai.project_context(cfg, "\n".join(problems)),
                           _model(cfg), via, cfg.profile, cfg.assist_endpoint, fast=cfg.assist_speed == "fast",
                           on_start=lambda p: job.__setitem__("proc", p))
        job["extra"] = {"status": s.status, "notes": s.notes, "seconds": round(s.seconds or 0), "actions": s.actions}
        return ("ok", "")

    _start(f"{folder.name}|problem:{page}", work)
    return problem_state(name, page)


def problem_state(name: str, page: str) -> dict[str, Any]:
    folder, _, _ = _load(name)
    job = _JOBS.get(f"{folder.name}|problem:{page}")
    if job is None:
        return {"state": "none"}
    if not job["done"]:
        return {"state": "running", "seconds": round(time.time() - job["started"])}
    r = job["extra"]
    if not r:
        return {"state": "failed", "notes": (job["result"] or ("", ""))[1]}
    return {"state": r["status"] if r["status"] != "ok" else "ok", "notes": r["notes"], "seconds": r["seconds"],
            "actions": [{**a, "text": _describe(a)} for a in r["actions"]]}


def _describe(a: dict) -> str:
    if a["type"] == "setting":
        return f"Change setting {a['key']} to {a['value']}"
    if a["type"] == "column":
        return f"{a['table']}: fill column {a['column']} from source column {a['source']}"
    if a["type"] == "filter":
        return f"{a['table']}: " + (f"copy only rows where {a['where']}" if str(a["where"]).strip() else "copy all rows")
    return f"Run on Databricks: {a['sql'].strip()}"


def _set_key(raw: dict, key: str, value: Any) -> None:
    node = raw
    *path, last = key.split(".")
    for p in path:
        node = node.setdefault(p, {})
    if last in ("trust", "windows_login"):
        value = str(value).strip().lower() in ("true", "1", "yes")
    node[last] = value


def _table_entry(raw: dict, table: str) -> dict | None:
    tables = raw.setdefault("data", {}).setdefault("tables", [])
    for i, t in enumerate(tables):
        target = t.get("target") if isinstance(t, dict) else None
        if target and target.lower() == table.lower():
            return t
        if isinstance(t, str) and t.split(".")[-1].lower() == table.split(".")[-1].lower():
            tables[i] = {"source": t, "target": table}
            return tables[i]
    return None


def apply_problem(name: str, page: str, picked: list[int]) -> dict[str, Any]:
    """Apply the fixes the person ticked: settings and mapping into project.yml, SQL on the workspace."""
    folder, raw, cfg = _load(name)
    job = _JOBS.get(f"{folder.name}|problem:{page}")
    actions = ((job or {}).get("extra") or {}).get("actions") or []
    chosen = [actions[i] for i in picked if 0 <= i < len(actions)]
    if not chosen:
        raise ServiceError("Tick at least one fix.")
    ai = _ai(raw)
    new, done, changed = copy.deepcopy(raw), [], False
    for a in chosen:
        kind = a["type"]
        if kind == "setting":
            _set_key(new, a["key"], a["value"])
            done.append(f"Setting {a['key']} = {a['value']}")
            changed = True
        elif kind in ("column", "filter"):
            entry = _table_entry(new, a["table"])
            if entry is None:
                done.append(f"Not applied: {a['table']} is not in the mapping")
                continue
            if kind == "column":
                entry.setdefault("columns", {})[a["column"]] = a["source"]
                done.append(f"{a['table']}: column {a['column']} <- {a['source']}")
            else:
                if str(a["where"]).strip():
                    entry["where"] = str(a["where"]).strip()
                else:
                    entry.pop("where", None)
                done.append(f"{a['table']}: " + (f"only rows where {a['where']}" if str(a["where"]).strip() else "all rows"))
            changed = True
        elif kind == "sql" and ai.safe_sql(a["sql"]):
            dbx = _mod(raw, "dbx")
            try:
                dbx.Warehouse(cfg).run(a["sql"].strip().rstrip(";"))
                done.append(f"Ran on Databricks: {a['sql'].strip()[:120]}")
            except dbx.SqlError as e:
                done.append(f"Databricks refused: {a['sql'].strip()[:80]} - {str(e).splitlines()[0][:200]}")
    if changed:
        h.save_raw(folder, new)
        base._save(folder)
    _JOBS.pop(f"{folder.name}|problem:{page}", None)
    return {"message": "Applied: " + "; ".join(done) + ". Check again or copy again.", "done": done}
