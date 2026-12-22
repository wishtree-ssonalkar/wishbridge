"""The code step as plain functions (no Streamlit, no web framework): the code files of a project (add, choose which are
converted, read them), and fixing the converted code (the original next to the Databricks version, manual fixes, find and
replace across files, a suggestion from the AI for one file).
"""

from __future__ import annotations

import difflib
import re
import threading
import time
from pathlib import Path
from typing import Any

from wishbridge.services import assessment as base
from wishbridge.services.assessment import ServiceError
from wishbridge.services.migration import _load, _mod
from wishbridge.ui import helpers as h

CODE_TYPES = {".sql", ".ddl", ".prc", ".pls", ".pks", ".pkb", ".bteq", ".btq", ".xml", ".dsx", ".isx", ".dtsx"}
MAX_PREVIEW = 20000
_ORDER = {"needs-fix": 0, "review": 1, "ready": 2}
_JOBS: dict[str, dict[str, Any]] = {}  # AI requests running in the background: "<project>|<file>" -> job


# ----------------------------------------------------------------- the code files

def _h(raw: dict):
    """The warehouse's own file helpers (its ui/helpers.py has no Streamlit in it)."""
    return _mod(raw, "ui.helpers")


def _rel(cfg, path: Path) -> str:
    return path.relative_to(cfg.input_dir).as_posix()


def code_overview(name: str) -> dict[str, Any]:
    """What Analyze found (file, line and object counts), the files of the project and which of them are converted."""
    folder, raw, cfg = _load(name)
    staging = _mod(raw, "staging")
    state = _mod(raw, "state").load_state(cfg)
    files = _h(raw).input_files(folder, raw.get("input", "input"))
    code = [p.as_posix() for p in staging.candidate_files(cfg)]
    left_out = set(cfg.exclude) & set(code)
    other = [p for p in files if _rel(cfg, p) not in set(code)]
    return {
        "overview": state.get("overview"),
        "code": [{"file": f, "size_kb": round((cfg.input_dir / f).stat().st_size / 1024, 1), "process": f not in left_out} for f in code],
        "other": [{"file": _rel(cfg, p), "size_kb": round(p.stat().st_size / 1024, 1)} for p in other],
    }


def set_selection(name: str, process: list[str]) -> dict[str, Any]:
    """Which code files are analysed and converted: exactly the ones in `process`."""
    folder, raw, cfg = _load(name)
    code = [p.as_posix() for p in _mod(raw, "staging").candidate_files(cfg)]
    unknown = set(process) - set(code)
    if unknown:
        raise ServiceError(f"Not a code file of this project: {', '.join(sorted(unknown)[:3])}.")
    _h(raw).set_excluded(folder, [f for f in code if f not in set(process)])
    base._save(folder)
    return code_overview(name)


def read_file(name: str, rel: str) -> dict[str, str]:
    """The text of one file of the project (the first 20,000 characters)."""
    folder, raw, cfg = _load(name)
    path = (cfg.input_dir / rel).resolve()
    if cfg.input_dir.resolve() not in path.parents or not path.is_file():
        raise ServiceError("That file is not in the project.")
    text = _mod(raw, "staging").read_source(path)
    return {"file": rel, "text": text[:MAX_PREVIEW], "truncated": "yes" if len(text) > MAX_PREVIEW else "",
            "language": "sql" if path.suffix.lower() in CODE_TYPES else ""}


def add_files(name: str, uploads: list[tuple[str, bytes]]) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    if not uploads:
        raise ServiceError("Choose at least one file.")
    for filename, content in uploads:
        try:
            _h(raw).save_upload(folder, filename, content, raw.get("input", "input"))
        except ValueError as e:
            raise ServiceError(str(e)) from None
    base._save(folder)
    return code_overview(name)


# ----------------------------------------------------------------- fixing the converted code

def _convert(raw, cfg) -> dict[str, Any] | None:
    return _mod(raw, "state").load_state(cfg).get("convert")


def fix_files(name: str) -> dict[str, Any]:
    """Every converted file with its status (files that need a fix first) and the failed deployments."""
    folder, raw, cfg = _load(name)
    state = _mod(raw, "state").load_state(cfg)
    conv = state.get("convert")
    if not conv:
        return {"converted": False, "files": [], "failed": []}
    ovr_dir = raw.get("overrides", "overrides")
    ovr_of = lambda f: _h(raw).override_path(folder, f["file"], ovr_dir).exists()  # noqa: E731
    # files with a saved fix are dealt with: they go after the ones that still need attention
    files = sorted(conv["files"], key=lambda f: (_ORDER.get(f["status"], 3) if not ovr_of(f) else 2.5, f["file"]))
    deploy = state.get("deploy") or {}
    failed = [d["file"] for d in deploy.get("files", []) if not d.get("ok")]
    return {"converted": True, "failed": failed, "errors": _error_groups(deploy), "files": [
        {"file": f["file"], "status": f["status"], "open": sum(1 for x in f["findings"] if not x["fixed"] and x["severity"] != "info"),
         "manual": ovr_of(f),
         # a fix was saved for a file that only needed a look (notebooks always stay "review" in the conversion result)
         "reviewed": ovr_of(f) and f["status"] == "review"} for f in files]}


def _error_groups(deploy: dict[str, Any]) -> list[dict[str, Any]]:
    groups: dict[str, set[str]] = {}
    for d in deploy.get("files", []):
        for r in d.get("results", []):
            if not r.get("ok"):
                groups.setdefault((r.get("error") or "")[:160], set()).add(d["file"])
    return [{"error": e, "files": len(fs)} for e, fs in sorted(groups.items(), key=lambda x: -len(x[1]))]


def _entry(raw, cfg, rel: str) -> dict[str, Any]:
    conv = _convert(raw, cfg)
    entry = next((f for f in (conv or {}).get("files", []) if f["file"] == rel), None)
    if entry is None:
        raise ServiceError("That file was not converted. Run the conversion first.")
    return entry


def _original(raw, cfg, f: dict[str, Any]) -> tuple[str, str]:
    """(text, note) of the client's original for a converted file."""
    if f.get("converter") == "database":
        return "", "Made from the table definitions read from the database: there is no original file."
    orig = Path(f["input"]) if f.get("input") else None
    if orig is None or not orig.is_file():
        orig = _mod(raw, "convert").original_file(cfg, f["file"])
    if orig is None or not orig.is_file():
        return "", f"The original of {f['file']} is not in this project's input folder."
    return _mod(raw, "staging").read_source(orig), (_rel(cfg, orig) if orig.is_relative_to(cfg.input_dir) else str(orig))


def _current(folder, raw, f: dict[str, Any]) -> tuple[str | None, bool]:
    """(text, is a manual fix) of the Databricks version as it stands."""
    ovr = _h(raw).override_path(folder, f["file"], raw.get("overrides", "overrides"))
    if ovr.is_file():
        return ovr.read_text(encoding="utf-8-sig"), True
    final = Path(f["final"])
    if final.is_file():
        return final.read_text(encoding="utf-8-sig"), False
    return None, False


def fix_file(name: str, rel: str) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    f = _entry(raw, cfg, rel)
    original, note = _original(raw, cfg, f)
    current, manual = _current(folder, raw, f)
    return {"file": rel, "status": f["status"], "kind": f.get("kind", "sql"), "original": original, "original_note": note,
            "current": current, "manual": manual,
            "findings": [{"line": x["line"], "severity": x["severity"], "message": x["message"]}
                         for x in f["findings"] if not x["fixed"] and x["severity"] != "info"]}


def save_fix(name: str, rel: str, text: str) -> dict[str, Any]:
    """Keep this version as a manual fix: every later conversion uses it instead of its own result."""
    folder, raw, cfg = _load(name)
    _entry(raw, cfg, rel)
    ovr = _override(folder, raw, rel)
    ovr.parent.mkdir(parents=True, exist_ok=True)
    ovr.write_text(text, encoding="utf-8")
    base._save(folder)
    return fix_file(name, rel)


def remove_fix(name: str, rel: str) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    _entry(raw, cfg, rel)
    ovr = _override(folder, raw, rel)
    if ovr.exists():
        ovr.unlink()
    base._save(folder)
    return fix_file(name, rel)


def _override(folder, raw, rel: str) -> Path:
    try:
        return _h(raw).override_path(folder, rel, raw.get("overrides", "overrides"))
    except ValueError as e:
        raise ServiceError(str(e)) from None


def replace_text(text: str, find: str, new: str, match_case: bool) -> tuple[str, int]:
    """Replace every occurrence of `find` (plain text, not a pattern); returns the new text and how many."""
    return re.subn(re.escape(find), lambda _m: new, text, flags=0 if match_case else re.IGNORECASE)


def replace_in_files(name: str, find: str, new: str, match_case: bool = False, only_failed: bool = False, apply: bool = False) -> dict[str, Any]:
    """One change for many files. Without `apply` it only says where the text is; with it, the changed files are saved as manual fixes."""
    if not find:
        raise ServiceError("Type the text to find.")
    folder, raw, cfg = _load(name)
    state = _mod(raw, "state").load_state(cfg)
    failed = {d["file"] for d in (state.get("deploy") or {}).get("files", []) if not d.get("ok")}
    hits: list[tuple[str, str, int]] = []
    for f in (state.get("convert") or {}).get("files", []):
        if only_failed and f["file"] not in failed:
            continue
        text, _ = _current(folder, raw, f)
        if text is None:
            continue
        after, n = replace_text(text, find, new, match_case)
        if n:
            hits.append((f["file"], after, n))
    if apply:
        for rel, after, _ in hits:
            ovr = _override(folder, raw, rel)
            ovr.parent.mkdir(parents=True, exist_ok=True)
            ovr.write_text(after, encoding="utf-8")
        base._save(folder)
    return {"applied": apply, "files": [{"file": rel, "places": n} for rel, _, n in hits], "places": sum(n for _, _, n in hits)}


# ----------------------------------------------------------------- the AI, for one file

def ai_status(name: str) -> dict[str, Any]:
    """Whether the AI may see this project's code, and whether its connection is ready."""
    folder, raw, cfg = _load(name)
    ai = _mod(raw, "ai")
    via = cfg.assist_via if cfg.assist_via in ai.VIA else "databricks"
    backend, how = (ai.assist_backend(via, cfg.profile, cfg.assist_endpoint) if cfg.assist_enabled else (None, "not allowed"))
    return {"allowed": bool(cfg.assist_enabled), "ready": backend is not None, "how": how, "via": via,
            "via_label": ai.VIA.get(via, via)}


def ai_allow(name: str) -> dict[str, Any]:
    """The client agreed that the code (never data) may be sent to the AI."""
    folder, raw, cfg = _load(name)
    new = dict(raw)
    fix = dict(raw.get("autofix") or {})
    fix["assist"] = True
    if cfg.assist_via == "auto":
        fix["via"] = "databricks"
    new["autofix"] = fix
    h.save_raw(folder, new)
    base._save(folder)
    return ai_status(name)


def ai_ask(name: str, rel: str, current: str, details: str = "") -> dict[str, Any]:
    """Ask the AI for a corrected version of one file, in the background; ai_result tells when it has answered."""
    folder, raw, cfg = _load(name)
    if not cfg.assist_enabled:
        raise ServiceError("The AI is off for this project: the client has to agree that the code may be sent to it.")
    ai = _mod(raw, "ai")
    f = _entry(raw, cfg, rel)
    key = f"{folder.name}|{rel}"
    if key in _JOBS and not _JOBS[key]["done"]:
        raise ServiceError("The AI is already working on this file.")
    via = cfg.assist_via if cfg.assist_via in ai.VIA else "databricks"
    backend, how = ai.assist_backend(via, cfg.profile, cfg.assist_endpoint)
    if backend is None:
        raise ServiceError(f"The AI connection is {how}. Set it up in the AI connection panel first.")
    original, _ = _original(raw, cfg, f)
    speed = cfg.assist_speed if cfg.assist_speed in ("fast", "thorough") else "fast"
    model = "claude-sonnet-5-5" if speed == "fast" else cfg.ai_model
    issues = [f"line {x['line']} [{x['severity']}]: {x['message']}" for x in f["findings"] if not x["fixed"] and x["severity"] != "info"]
    context = ai.project_context(cfg, original, current)
    job: dict[str, Any] = {"started": time.time(), "done": False, "result": None, "current": current}
    _JOBS[key] = job

    def work() -> None:
        try:
            job["result"] = ai.ask_claude(cfg.source.label, f.get("kind", "sql"),
                                          original or "(no original file: made from the table definitions read from the database)",
                                          current, issues, details, model, via, cfg.profile, cfg.assist_endpoint,
                                          fast=speed == "fast", context=context)
        except Exception as e:  # noqa: BLE001 - shown to the person
            job["result"] = ai.Suggestion(None, f"Asking the AI failed: {e}", "failed")
        job["done"] = True

    threading.Thread(target=work, daemon=True).start()
    return ai_result(name, rel)


def ai_result(name: str, rel: str) -> dict[str, Any]:
    folder, _, _ = _load(name)
    job = _JOBS.get(f"{folder.name}|{rel}")
    if job is None:
        return {"state": "none"}
    if not job["done"]:
        return {"state": "running", "seconds": round(time.time() - job["started"])}
    r = job["result"]
    ok = r.status == "ok"
    diff = "".join(difflib.unified_diff(job["current"].splitlines(keepends=True), (r.sql or "").splitlines(keepends=True),
                                        "current", "AI suggestion")) if ok else ""
    return {"state": "ok" if ok else "failed", "seconds": round(getattr(r, "seconds", 0) or 0), "notes": r.notes or "",
            "sql": r.sql if ok else "", "diff": diff, "status": r.status}


def ai_discard(name: str, rel: str) -> None:
    folder, _, _ = _load(name)
    _JOBS.pop(f"{folder.name}|{rel}", None)
