"""Logic behind the UI that does not need Streamlit, so it can be tested on its own."""

from __future__ import annotations

import configparser
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ..config import SOURCES, TRANSPILER_DIRS, load_config, render_template

INPUT_EXTENSIONS = ["sql", "txt", "ddl", "xml", "dsx", "isx", "dtsx", "bteq", "btq", "pls", "pkb", "pks", "prc"]


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    fix: str = ""


# ------------------------------------------------------------------ projects

PHASE_FOLDERS = {"assessment": "Assessments", "code-migration": "Migrations", "data-migration": "Migrations",
                 "migration": "Migrations"}


def projects_root() -> Path:
    """Where WishBridge keeps its projects: C:\\WishBridge on Windows, ~/WishBridge elsewhere."""
    return Path("C:/WishBridge") if os.name == "nt" else Path.home() / "WishBridge"


_FOLDER_DIALOG = (
    "import sys, tkinter\n"
    "from tkinter import filedialog\n"
    "root = tkinter.Tk(); root.withdraw(); root.attributes('-topmost', True)\n"
    "path = filedialog.askdirectory(initialdir=sys.argv[1] or None, title=sys.argv[2], mustexist=True, parent=root)\n"
    "root.destroy(); sys.stdout.write(path or '')\n"
)


def _existing_folder(start: str) -> str:
    """The folder to open the window at: the given one, else the nearest folder above it that exists, else ''."""
    try:
        p = Path(start).expanduser() if start.strip() else None
        while p and not p.is_dir():
            p = p.parent if p.parent != p else None
        return str(p) if p else ""
    except (OSError, ValueError):
        return ""


def pick_folder(start: str = "", title: str = "Choose the folder") -> tuple[str | None, str]:
    """Opens the operating system's folder window on this computer (the app runs here, so the person sees it).
    Returns (the chosen folder, "") or (None, a message): None with "" when the window was closed without choosing.
    The window runs in a separate process, so it cannot disturb the app."""
    import sys

    try:
        done = subprocess.run([sys.executable, "-c", _FOLDER_DIALOG, _existing_folder(start), title],
                              capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, "The folder window was not closed within 10 minutes."
    except OSError as e:
        return None, f"The folder window could not be opened ({e}). Type or paste the path instead."
    if done.returncode != 0:
        return None, "The folder window is not available on this computer. Type or paste the path instead."
    chosen = done.stdout.strip()
    return (str(Path(chosen)), "") if chosen else (None, "")


def default_parent(phase: str | None) -> str:
    """Assessments and migrations get their own folder, so they are easy to tell apart later."""
    from wishbridge.hosting import is_app, local_root

    if is_app():  # one working folder in the app; the projects themselves are kept on the volume
        return str(local_root())
    return str(projects_root() / PHASE_FOLDERS.get(phase or "", PHASE_FOLDERS["assessment"]))


def unpack_code_zip(filename: str, data: bytes, parent: str | Path) -> Path:
    """Unpack a zip of client code next to the projects (parent/.wishbridge-code/<name>) and return the code folder.
    A zip holding one top folder returns that folder. Paths that would leave the folder are refused."""
    import io
    import re
    import zipfile

    base = re.sub(r"[^A-Za-z0-9_.-]+", "-", Path(filename).stem).strip("-.") or "code"
    root = Path(parent).expanduser().resolve() / ".wishbridge-code"
    dest, n = root / base, 1
    while dest.exists():
        n += 1
        dest = root / f"{base}-{n}"
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ValueError(f"{filename} is not a zip file") from e
    with z:
        for name in z.namelist():
            if not (dest / name).resolve().is_relative_to(dest.resolve()):
                raise ValueError(f"Unsafe path in the zip: {name}")
        dest.mkdir(parents=True)
        z.extractall(dest)
    items = [p for p in dest.iterdir() if p.name not in ("__MACOSX",)]
    return items[0] if len(items) == 1 and items[0].is_dir() else dest


def parse_repo_url(url: str) -> tuple[str, str, str]:
    """(clean https URL, host, 'owner/repo' path) of a Git repository address. Only https: no local paths or ssh."""
    from urllib.parse import urlparse

    u = urlparse((url or "").strip())
    if u.scheme != "https" or not u.hostname:
        raise ValueError("Give the repository address as https://github.com/<owner>/<repo> (https only).")
    path = u.path.strip("/").removesuffix(".git")
    if path.count("/") < 1 or any(c in path for c in " \\;|&$`"):
        raise ValueError("The address should look like https://github.com/<owner>/<repo>.")
    host = u.hostname.lower()
    return f"https://{host}/{path}.git", host, path


def fetch_code_repo(url: str, branch: str, token: str, parent: str | Path) -> Path:
    """Get the client's code from a Git repository into parent/.wishbridge-code/<repo> and return that folder.

    Uses `git clone --depth 1` when git is installed; otherwise, for GitHub, downloads the branch as a zip.
    The token (private repositories) is sent in a header only: never put in the address, never stored."""
    import base64
    import io
    import urllib.error
    import urllib.request

    clean, host, path = parse_repo_url(url)
    branch = (branch or "").strip()
    if branch and not re.fullmatch(r"[A-Za-z0-9._/-]+", branch) or branch.startswith("-"):
        raise ValueError("The branch name has characters a branch cannot have.")
    token = (token or "").strip()
    repo = path.rsplit("/", 1)[-1]
    root = Path(parent).expanduser().resolve() / ".wishbridge-code"
    dest, n = root / repo, 1
    while dest.exists():
        n += 1
        dest = root / f"{repo}-{n}"
    if shutil.which("git"):
        root.mkdir(parents=True, exist_ok=True)
        cmd = ["git"]
        if token:
            basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            cmd += ["-c", f"http.extraHeader=Authorization: Basic {basic}"]
        cmd += ["clone", "--depth", "1", "--single-branch", "--no-tags"]
        cmd += (["--branch", branch] if branch else []) + [clean, str(dest)]
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=300, env=env)  # noqa: S603
        if done.returncode != 0:
            shutil.rmtree(dest, ignore_errors=True)
            why = (done.stderr or "").replace(token, "***") if token else (done.stderr or "")
            raise ValueError("Could not get the repository: " + (why.strip().splitlines() or ["git failed"])[-1][:300])
        shutil.rmtree(dest / ".git", ignore_errors=True)
        return dest
    if host != "github.com":
        raise ValueError("Git is not installed here, and only GitHub repositories can be fetched without it. "
                         "Upload the code as a zip instead.")
    req = urllib.request.Request(f"https://api.github.com/repos/{path}/zipball/{branch}" if branch
                                 else f"https://api.github.com/repos/{path}/zipball",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "wishbridge"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 - https, fixed host
            data = r.read()
    except urllib.error.HTTPError as e:
        hint = " (a private repository needs a token with read access)" if e.code in (401, 403, 404) and not token else ""
        raise ValueError(f"GitHub answered {e.code} for {path}{hint}.") from None
    except (urllib.error.URLError, OSError) as e:
        raise ValueError(f"Could not reach GitHub from here: {e}") from None
    return unpack_code_zip(f"{repo}.zip", io.BytesIO(data).getvalue(), parent)


def project_file(folder: str | Path) -> Path:
    return Path(folder).expanduser().resolve() / "project.yml"


def create_project(parent: str | Path, name: str, source: str) -> Path:
    if source not in SOURCES:
        raise ValueError(f"Unknown source '{source}'")
    name = name.strip()
    if not name or any(c in name for c in '\\/:*?"<>|'):
        raise ValueError("Project name must be a plain folder name")
    root = Path(parent).expanduser().resolve() / name
    if (root / "project.yml").exists():
        raise ValueError(f"{root} already has a project.yml")
    (root / "input").mkdir(parents=True, exist_ok=True)
    (root / "project.yml").write_text(render_template(name, source), encoding="utf-8")
    return root


def read_raw(folder: str | Path) -> dict[str, Any]:
    return yaml.safe_load(project_file(folder).read_text(encoding="utf-8-sig")) or {}


def save_raw(folder: str | Path, raw: dict[str, Any], check: bool = True) -> None:
    """Write project.yml from a settings dict, then load it once so a bad value is reported immediately.
    check=False: the shared main screen only changes the phase; the warehouse's own copy checks the file."""
    path = project_file(folder)
    text = "# WishBridge project file (saved from the WishBridge UI). Paths are relative to this file.\n"
    text += yaml.safe_dump(raw, sort_keys=False, allow_unicode=True)
    backup = path.read_text(encoding="utf-8-sig") if path.exists() else None
    path.write_text(text, encoding="utf-8")
    if not check:
        return
    try:
        _load = load_config
        source = str(raw.get("source") or "")
        if source:  # the warehouse's own checks (e.g. data.method 'local' only some warehouses know)
            try:
                from wishbridge.warehouses import module as _wh_module

                _load = _wh_module(source, "config").load_config
            except Exception:  # noqa: BLE001 - unknown source: the shared checks
                _load = load_config
        _load(path)
    except Exception:
        if backup is not None:
            path.write_text(backup, encoding="utf-8")
        raise


def schema_map_rows(raw: dict[str, Any]) -> list[dict[str, str]]:
    return [{"source_schema": k, "target": v} for k, v in (raw.get("schema_map") or {}).items()]


def rows_to_schema_map(rows: list[dict[str, Any]]) -> dict[str, str]:
    out = {}
    for r in rows:
        k, v = str(r.get("source_schema") or "").strip(), str(r.get("target") or "").strip()
        if k and v:
            out[k] = v
    return out


def table_rows(raw: dict[str, Any]) -> list[dict[str, str]]:
    rows = []
    for t in (raw.get("data") or {}).get("tables") or []:
        if isinstance(t, str):
            rows.append({"source": t, "target": ""})
        else:
            rows.append({"source": t.get("source", ""), "target": t.get("target", "") or ""})
    return rows


def rows_to_tables(rows: list[dict[str, Any]], previous: list[Any] | None = None) -> list[Any]:
    """data.tables from editor rows; settings saved earlier for the same source (column mapping, load) are kept."""
    extra = {t["source"]: {k: v for k, v in t.items() if k not in ("source", "target")}
             for t in previous or [] if isinstance(t, dict) and t.get("source")}
    tables: list[Any] = []
    for r in rows:
        src, tgt = str(r.get("source") or "").strip(), str(r.get("target") or "").strip()
        if src:
            entry = {"source": src, **({"target": tgt} if tgt else {}), **extra.get(src, {})}
            tables.append(entry if len(entry) > 1 else src)
    return tables


def input_files(folder: str | Path, input_dir: str = "input") -> list[Path]:
    d = Path(folder) / input_dir
    return sorted(p for p in d.rglob("*") if p.is_file()) if d.exists() else []


def save_upload(folder: str | Path, filename: str, content: bytes, input_dir: str = "input") -> Path:
    name = Path(filename).name  # never trust a path from the browser
    if not name:
        raise ValueError("Empty file name")
    dest = Path(folder) / input_dir / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(content)
    return dest


def override_path(folder: str | Path, rel: str, overrides_dir: str = "overrides") -> Path:
    p = (Path(folder) / overrides_dir / rel).resolve()
    if Path(folder).resolve() not in p.parents:
        raise ValueError("Override path escapes the project folder")
    return p


# --------------------------------------------------------------- environment

def check_environment(profile: str = "DEFAULT") -> list[Check]:
    checks: list[Check] = []
    cli = shutil.which("databricks")
    checks.append(Check("Databricks CLI", bool(cli), cli or "not found",
                        "winget install Databricks.DatabricksCLI"))
    java = shutil.which("java")
    checks.append(Check("Java", bool(java), java or "not found", "Install Java 11+ (adoptium.net)"))
    lb = Path.home() / ".databricks" / "labs" / "lakebridge"
    checks.append(Check("LakeBridge", lb.exists(), str(lb) if lb.exists() else "not installed",
                        "databricks labs install lakebridge"))
    for name, d in TRANSPILER_DIRS.items():
        cfg = Path.home() / ".databricks" / "labs" / "remorph-transpilers" / d / "lib" / "config.yml"
        checks.append(Check(f"Converter: {name}", cfg.exists(), "installed" if cfg.exists() else "not installed",
                            "databricks labs lakebridge install-transpile --interactive false"))
    checks.append(_login_check(profile, cli))
    return checks


def _login_check(profile: str, cli: str | None) -> Check:
    fix = f"databricks auth login --profile {profile}"
    if not cli:
        return Check(f"Databricks login ({profile})", False, "Databricks CLI missing", fix)
    try:
        proc = subprocess.run([cli, "auth", "profiles"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return Check(f"Databricks login ({profile})", False, str(e), fix)
    for line in proc.stdout.splitlines():
        parts = line.split()
        if parts and parts[0] == profile:
            ok = parts[-1].upper() == "YES"
            return Check(f"Databricks login ({profile})", ok, parts[1] if len(parts) > 2 else line, fix)
    return Check(f"Databricks login ({profile})", False, "profile not found", fix)


# ---------------------------------------------------------------- workspace

def databrickscfg_path() -> Path:
    return Path(os.environ.get("DATABRICKS_CONFIG_FILE") or Path.home() / ".databrickscfg")


def _validity() -> dict[str, bool]:
    """Profile name -> login still valid, from `databricks auth profiles`."""
    cli = shutil.which("databricks")
    if not cli:
        return {}
    try:
        out = subprocess.run([cli, "auth", "profiles"], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    result = {}
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            result[parts[0]] = parts[-1].upper() == "YES"
    return result


def list_profiles(check_validity: bool = True) -> list[dict[str, Any]]:
    """Saved Databricks logins on this computer: name, workspace URL and whether the login still works."""
    cp = configparser.ConfigParser(default_section="__wishbridge_none__", interpolation=None)
    path = databrickscfg_path()
    if path.exists():
        cp.read(path, encoding="utf-8")
    valid = _validity() if check_validity else {}
    profiles = []
    for name in cp.sections():
        host = cp.get(name, "host", fallback="")
        if name.startswith("__") or not host:
            continue
        profiles.append({"name": name, "host": host.rstrip("/"), "valid": valid.get(name)})
    return profiles


def sign_in(host: str, profile: str) -> tuple[bool, str]:
    """Run `databricks auth login` (opens a browser on this computer). Returns (ok, message)."""
    host = host.strip().rstrip("/")
    profile = profile.strip()
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?(/.*)?", host):
        return False, "Enter the workspace URL, e.g. https://dbc-1234.cloud.databricks.com"
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", profile):
        return False, "Profile name: letters, digits, '-', '_' or '.'"
    cli = shutil.which("databricks")
    if not cli:
        return False, "Databricks CLI not found"
    try:
        proc = subprocess.run([cli, "auth", "login", "--host", host, "--profile", profile],
                              capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return False, "Sign-in timed out - finish it in the browser within 5 minutes"
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout).strip().splitlines()[-1] if (proc.stderr or proc.stdout) else "Sign-in failed"
    return True, f"Signed in to {host} as profile '{profile}'"


def list_workspace(profile: str) -> dict[str, Any]:
    """Who we are, where, and the warehouses and catalogs visible - for the settings screen."""
    from wishbridge.hosting import workspace_client

    w = workspace_client(profile=profile)
    user = w.current_user.me().user_name
    warehouses = [{"id": wh.id, "name": wh.name, "state": str(wh.state.value if wh.state else "")}
                  for wh in w.warehouses.list()]
    catalogs = [{"name": c.name, "type": str(c.catalog_type.value if c.catalog_type else "")}
                for c in w.catalogs.list() if c.name]
    return {"profile": profile, "host": w.config.host.rstrip("/"), "user": user,
            "warehouses": warehouses, "catalogs": catalogs}
