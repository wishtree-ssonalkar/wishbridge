"""The assessment flow as plain functions: bring in the client's code, make a project, run the assessment, read the
results. No Streamlit and no web framework in here: any user interface (the Streamlit screens, the React app, a script)
calls these, so the screens can be replaced without touching the logic.

Every function takes and returns plain data (dicts, lists, paths) and raises ServiceError with a message a person can
read. Projects live in one working folder (on the laptop: C:/WishBridge/Assessments; in a Databricks App: the app's
working folder, kept on the volume).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from wishbridge import discover, hosting
from wishbridge.config import SOURCES
from wishbridge.ui import helpers as h


class ServiceError(Exception):
    """Something a person can fix (wrong name, nothing to open, a run already going). The message is shown as is."""


NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


# ----------------------------------------------------------------- where things live

def root() -> Path:
    base = hosting.local_root() if hosting.is_app() else Path(h.default_parent("assessment"))
    base.mkdir(parents=True, exist_ok=True)
    return base


def _code_root() -> Path:
    return root() / ".wishbridge-code"


def _check_name(name: str) -> str:
    name = (name or "").strip()
    if not NAME_RE.fullmatch(name):
        raise ServiceError("A project name uses letters, numbers, dot, dash or underscore (up to 64).")
    return name


def source_choices() -> list[dict[str, str]]:
    return [{"key": k, "label": s.label} for k, s in SOURCES.items()]


# ----------------------------------------------------------------- code in

def _describe(folder: Path) -> dict[str, Any]:
    try:
        info = discover.inspect(folder)
    except ValueError as e:
        raise ServiceError(str(e)) from None
    try:
        code_id = folder.resolve().relative_to(_code_root().resolve()).as_posix()
    except ValueError:  # a folder opened in place on the laptop
        code_id = f"folder:{folder.resolve()}"
    return {"code_id": code_id, "name": folder.name, "files": info.files, "sql_files": info.sql_files,
            "source": info.detection.source, "confidence": info.detection.confidence, "reason": info.detection.reason,
            "suggested_name": discover.suggested_name(info.path, root()),
            "databases": [{"name": n, "files": c} for n, _, c in info.databases]}


def code_from_zip(filename: str, data: bytes) -> dict[str, Any]:
    """Unpack an uploaded zip of the client's code and say what is in it."""
    try:
        folder = h.unpack_code_zip(filename, data, root())
    except ValueError as e:
        raise ServiceError(str(e)) from None
    return _describe(folder)


def code_from_git(url: str, branch: str = "", token: str = "") -> dict[str, Any]:
    """Fetch the client's code from a Git repository (https) and say what is in it. The token is not kept."""
    try:
        folder = h.fetch_code_repo(url, branch, token, root())
    except ValueError as e:
        raise ServiceError(str(e)) from None
    return _describe(folder)


LAPTOP_ONLY = "This works on the laptop only: the app runs in Databricks and cannot see your computer's folders."


def pick_folder(start: str = "") -> dict[str, Any]:
    """The folder window of this computer (laptop only). Returns the chosen path, or a note when there is none."""
    if hosting.is_app():
        raise ServiceError(LAPTOP_ONLY)
    chosen, note = h.pick_folder(start or default_folder(), "Choose the client's code folder or a WishBridge project")
    return {"path": chosen or "", "note": note}


def default_folder() -> str:
    return str(root())


def volume_info() -> dict[str, Any]:
    """In the Databricks app: the volume the code folders can be put in, and the ones already there."""
    if not hosting.is_app() or not hosting.projects_volume():
        return {"volume": "", "folders": []}
    try:
        return {"volume": hosting.projects_volume(), "folders": hosting.code_folders()}
    except Exception as e:  # noqa: BLE001 - listing failed: still show where
        return {"volume": hosting.projects_volume(), "folders": [], "note": str(e).splitlines()[0][:200]}


def open_volume_folder(path: str) -> dict[str, Any]:
    """Code kept in a Unity Catalog volume (a full /Volumes/... path, or a folder of the projects volume): copied into the
    app's working folder and looked at, ready for a project."""
    if not hosting.is_app():
        raise ServiceError("Opening code from a volume works in the Databricks app; on the laptop use a folder.")
    try:
        folder = hosting.fetch_code_folder(path, root())
    except ValueError as e:
        raise ServiceError(str(e)) from None
    return _describe(folder)


def open_folder(path: str) -> dict[str, Any]:
    """A WishBridge project folder opens as a project; any other folder of code is looked at, ready for a project."""
    if hosting.is_app():
        raise ServiceError(LAPTOP_ONLY)
    folder = Path((path or "").strip().strip('"')).expanduser()
    if not str(folder).strip() or not folder.is_dir():
        raise ServiceError(f"Folder not found: {folder}")
    folder = folder.resolve()
    if h.project_file(folder).exists():
        name = folder.name
        if folder.parent != root().resolve():  # a project kept elsewhere: bring a copy into the working folder
            import shutil

            name = discover.suggested_name(folder, root())
            if not _NAME_OK(name):
                name = "project"
            if (root() / name).exists():
                name = f"{name}-2"
            try:
                shutil.copytree(folder, root() / name)
            except OSError as e:
                raise ServiceError(str(e)) from None
            _save(root() / name)
        return {"kind": "project", "project": summary(name)}
    return {"kind": "code", "code": _describe(folder)}


def _NAME_OK(name: str) -> bool:
    return bool(NAME_RE.fullmatch(name))


def create_blank_project(name: str, source: str, goal: str = "assessment") -> dict[str, Any]:
    """"Start from the database" / "Create new": a project with no code yet. For an assessment its Code step then leads
    with reading the tables and code from the client's database."""
    name = _check_name(name)
    if source not in SOURCES:
        raise ServiceError(f"Unknown source system '{source}'.")
    if (root() / name / "project.yml").exists():
        raise ServiceError(f"A project called {name} already exists: choose another name.")
    try:
        folder = h.create_project(root(), name, source)
        raw = h.read_raw(folder)
        raw["phase"] = goal if goal in ("assessment", "code-migration", "data-migration") else "assessment"
        if goal == "assessment":
            raw["code_from"] = "database"
        h.save_raw(folder, raw, check=False)
    except (ValueError, OSError) as e:
        raise ServiceError(str(e)) from None
    _save(folder)
    return summary(name)


# ----------------------------------------------------------------- the computer

_install: dict[str, Any] = {"proc": None}


def system_state() -> dict[str, Any]:
    """Step 0. On the laptop: what WishBridge needs on this computer. In the app: its access to the workspace."""
    if hosting.is_app():
        rows = hosting.check_app()
        return {"app": True, "ready": all(r["ok"] for r in rows), "checked": True, "installing": "",
                "items": [{"key": r["name"], "name": r["name"], "ok": bool(r["ok"]), "detail": r.get("detail", ""),
                           "fix": r.get("fix", "")} for r in rows]}
    from wishbridge import system

    proc = _install["proc"]
    installing = ""
    if proc is not None and proc.poll() is None:
        rep = system.load_report(_STATUS_FILE) or {}
        installing = rep.get("current") or "starting…"
    elif proc is not None:
        _install["proc"] = None
        _install["items"] = system.check()
        system.save_report(system.report(_install["items"]))
    items = _install.get("items")
    if items is None:
        return {"app": False, "ready": False, "checked": False, "installing": installing, "items": []}
    return {"app": False, "ready": system.ready(items, any_target=True), "checked": True, "installing": installing,
            "items": [{"key": s.key, "name": s.name, "ok": bool(s.ok and s.compatible), "detail": s.why,
                       "version": s.version, "group": s.group, "fix": s.manual if not s.ok else
                       (f"Version {s.version} is older than the minimum {s.minimum}." if not s.compatible else "")}
                      for s in items]}


def system_check() -> dict[str, Any]:
    if hosting.is_app():
        return system_state()
    from wishbridge import system

    _install["items"] = system.check()
    system.save_report(system.report(_install["items"]))
    return system_state()


def system_install() -> dict[str, Any]:
    if hosting.is_app():
        raise ServiceError("Nothing to install here: the app sets itself up.")
    from wishbridge import system

    items = _install.get("items") or system.check()
    missing = {s.key for s in items if not (s.ok and s.compatible)}
    if not missing:
        return system_state()
    if _install["proc"] is not None and _install["proc"].poll() is None:
        return system_state()
    _install["proc"] = system.start_background_install(missing, _STATUS_FILE)
    return system_state()


_STATUS_FILE = Path.home() / ".wishbridge" / "setup_status.json"


def _code_folder(code_id: str) -> Path:
    if code_id.startswith("folder:"):  # a folder on this computer, read in place (laptop only)
        folder = Path(code_id[7:]).expanduser().resolve()
        if hosting.is_app() or not folder.is_dir():
            raise ServiceError("That folder is not available: open it again.")
        return folder
    base = _code_root().resolve()
    folder = (base / code_id).resolve()
    if base not in folder.parents or not folder.is_dir():
        raise ServiceError("That code is not here any more: bring it in again.")
    return folder


# ----------------------------------------------------------------- projects

def _project_dir(name: str) -> Path:
    return root() / _check_name(name)


def create_project(code_id: str, name: str, source: str) -> dict[str, Any]:
    """Make a project for code brought in with code_from_zip / code_from_git."""
    if source not in SOURCES:
        raise ServiceError(f"Unknown source system '{source}'.")
    folder = _code_folder(code_id)
    name = _check_name(name)
    if (root() / name / "project.yml").exists():
        raise ServiceError(f"A project called {name} already exists: choose another name.")
    try:
        dest = discover.create_project_for_code(folder, root(), name, source)
    except (ValueError, OSError) as e:
        raise ServiceError(str(e)) from None
    _save(dest)
    return summary(name)


def _save(folder: Path) -> None:
    if hosting.is_app():  # keep it on the volume, so it survives a restart
        try:
            hosting.push(folder, force=True)
        except Exception:  # noqa: BLE001 - the next run saves it again
            pass


def list_projects() -> list[dict[str, Any]]:
    out, seen = [], set()
    for p in sorted(root().iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if p.is_dir() and (p / "project.yml").is_file():
            seen.add(p.name)
            try:
                raw = h.read_raw(p)
            except Exception:  # noqa: BLE001 - listed, flagged
                raw = {}
            out.append({"name": p.name, "source": str(raw.get("source", "")), "phase": str(raw.get("phase", "")),
                        "saved_only": False, "status": (status(p.name) or {}).get("state", "")})
    if hosting.is_app() and hosting.projects_volume():
        try:
            for s in hosting.saved_projects():
                if s.name not in seen:
                    out.append({"name": s.name, "source": "", "phase": "", "saved_only": True, "status": ""})
        except Exception:  # noqa: BLE001 - the volume is not readable: list what is here
            pass
    return out


def _open(name: str) -> Path:
    folder = _project_dir(name)
    if not (folder / "project.yml").is_file():
        if hosting.is_app():
            try:
                return hosting.pull(name)
            except Exception:  # noqa: BLE001
                pass
        raise ServiceError(f"There is no project called {name}.")
    return folder


def _config(folder: Path):
    from wishbridge.warehouses import module

    raw = h.read_raw(folder)
    try:
        return raw, module(str(raw.get("source", "")), "config").load_config(h.project_file(folder))
    except Exception as e:  # noqa: BLE001 - a settings file the warehouse cannot read
        raise ServiceError(f"This project's settings can't be read: {str(e).splitlines()[0]}") from None


def _runner(raw: dict):
    from wishbridge.warehouses import module

    return module(str(raw.get("source", "")), "runner")


def summary(name: str) -> dict[str, Any]:
    folder = _open(name)
    raw, cfg = _config(folder)
    files = [f for f in h.input_files(folder, str(raw.get("input") or "input")) if f.suffix.lower() in discover.CODE_EXTENSIONS]
    return {"name": folder.name, "source": str(raw.get("source", "")), "phase": str(raw.get("phase", "")),
            "code_files": len(files), "status": status(name), "report": bool(_report_file(cfg)),
            "package": _package_file(name) is not None}


# ----------------------------------------------------------------- running the assessment

def start_assessment(name: str) -> dict[str, Any]:
    folder = _open(name)
    raw, cfg = _config(folder)
    runner = _runner(raw)
    if runner.is_running(cfg):
        raise ServiceError("The assessment is already running.")
    runner.start(cfg, runner.ASSESSMENT_STEPS, {}, keep_going=True)
    return status(name) or {"state": "running", "steps": []}


def status(name: str) -> dict[str, Any] | None:
    """Progress of the last run: state (running/done/interrupted), the steps with their summaries, the last log lines."""
    folder = _project_dir(name)
    if not (folder / "project.yml").is_file():
        return None
    try:
        raw, cfg = _config(folder)
        runner = _runner(raw)
    except ServiceError:
        return None
    data = runner.read_status(cfg)
    if data is None:
        return None
    data = {k: v for k, v in data.items() if k != "pid"}
    if data.get("state") != "done":
        data["log"] = runner.log_tail(cfg, 8)
    return data


# ----------------------------------------------------------------- results

def _report_file(cfg) -> Path | None:
    return next(iter(sorted(Path(cfg.output_dir).rglob("report.html"))), None) if Path(cfg.output_dir).is_dir() else None


def report_html(name: str) -> str:
    folder = _open(name)
    _, cfg = _config(folder)
    f = _report_file(cfg)
    if f is None:
        raise ServiceError("There is no report yet: run the assessment first.")
    return f.read_text(encoding="utf-8", errors="replace")


def _package_file(name: str) -> Path | None:
    s = status(name) or {}
    p = s.get("package")
    return Path(p) if p and Path(p).is_file() else None


def package_path(name: str) -> Path:
    f = _package_file(name)
    if f is None:
        raise ServiceError("The zip is not ready yet: run the assessment first.")
    return f


def supply_chain(name: str) -> dict[str, Any]:
    """The supply chain assessment (business areas of the tables and routines), run if it was not yet."""
    from wishbridge.scm import assess
    from wishbridge.scm.objects import Project

    folder = _open(name)
    try:
        p = Project.open(folder)
        result = assess.load(p) or assess.run(p)
    except Exception as e:  # noqa: BLE001 - e.g. nothing analysed yet
        raise ServiceError(f"The supply chain view is not ready: {str(e).splitlines()[0]}") from None
    _save(folder)
    return {"summary": result.get("summary", {}), "areas": result.get("areas", []), "waves": result.get("waves", []),
            "objects": result.get("objects", [])}
