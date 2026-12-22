"""The Code step's database part as plain functions: read the tables (and code) from the client's database, or from
the DBA's CSV; the Databricks table scripts; which code is assessed (the files or the code read from the database)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from wishbridge import hosting
from wishbridge.services import assessment as base
from wishbridge.services.assessment import ServiceError
from wishbridge.services.migration import _load, _mod


def _ui(raw: dict):
    return _mod(raw, "ui.helpers")


def _screens(raw: dict, cfg=None):
    """The screens of this project's source system (ui/screens/<source>.py, default.py when nothing differs)."""
    mod = _mod(raw, "ui.screens")
    return mod.warehouse_ui(cfg) if cfg is not None else mod


def _folder_name(raw: dict) -> str:
    return str(raw.get("input") or "input")


def _code_files_input(raw: dict) -> str:
    """The folder of the client's code files (not the code read from the database)."""
    folder = _mod(raw, "dbcode").FOLDER
    current = _folder_name(raw)
    return raw.get("code_files_input", "input") if current == folder else current


def _has_code_files(folder: Path, raw: dict) -> bool:
    return bool(_ui(raw).input_files(folder, _code_files_input(raw)))


def _use_database_code(folder: Path, raw: dict, on: bool) -> dict:
    """Assess the code read from the database (on) or the client's code files; the table scripts follow."""
    dbcode = _mod(raw, "dbcode")
    new = json.loads(json.dumps(raw))
    current = new.get("input", "input")
    if on and current != dbcode.FOLDER:
        new["code_files_input"], new["input"] = current, dbcode.FOLDER
    elif not on and current == dbcode.FOLDER:
        new["input"] = new.pop("code_files_input", "input")
    else:
        return raw
    _ui(raw).save_raw(folder, new)
    _, fresh_raw, fresh = _load(folder.name)
    if _mod(fresh_raw, "state").load_state(fresh).get("inventory"):
        _mod(fresh_raw, "schema").build_scripts(fresh)
    return fresh_raw


def info(name: str) -> dict[str, Any]:
    """What the database section shows: the texts, what was read, the code compared, the table scripts."""
    folder, raw, cfg = _load(name)
    state_mod = _mod(raw, "state")
    st = state_mod.load_state(cfg)
    ui = _screens(raw, cfg)
    inv_mod = _mod(raw, "inventory")
    dbcode = _mod(raw, "dbcode")
    inv = st.get("inventory")
    has_files = _has_code_files(folder, raw)
    from_db = raw.get("code_from") == "database" or not has_files
    if from_db:
        title = "Read the tables and code from the database"
        intro = ("This project starts from the client's database: WishBridge reads the list of tables, columns and data types "
                 "and the procedures, views, functions and triggers stored in it - no data is read or copied. It writes a "
                 "Databricks CREATE TABLE script for every table.")
    else:
        title, intro = ui.database_text()
        intro = intro.replace("**", "")
    out: dict[str, Any] = {
        "title": title, "intro": intro, "from_db": from_db, "has_code_files": has_files,
        "open": from_db or bool(st.get("dbcode")) or bool(ui.open_database_section(inv)),
        "read_code_default": bool(from_db or ui.READ_CODE_DEFAULT), "assess_together": bool(ui.ASSESS_TOGETHER),
        "in_app": hosting.is_app(), "laptop_only": hosting.LAPTOP_ONLY,
        "live_types": list(inv_mod.LIVE_DATABASES), "dba_types": list(inv_mod.QUERIES),
        "default_dba_type": (cfg.source_db or {}).get("type") or inv_mod.DEFAULT_DB.get(cfg.source.key, "sqlserver"),
        "phase": cfg.phase, "source_label": cfg.source.label,
        "inventory": None, "dbcode": None, "compare": None, "code_source": "database" if _folder_name(raw) == dbcode.FOLDER else "files",
        "scripts": None, "dependencies": [],
    }
    try:
        out["dependencies"] = _mod(raw, "companion").dependencies(cfg)
    except Exception:  # noqa: BLE001 - not an ETL source, or nothing to check yet
        out["dependencies"] = []
    if inv:
        out["inventory"] = {"summary": inv["summary"], "read_from": inv.get("read_from", "the DBA CSV"),
                            "imported_at": str(inv.get("imported_at", "")).replace("T", " "),
                            "tables": [{"table": f"{t['schema']}.{t['table']}", "rows": t["rows"], "size_mb": t["size_mb"],
                                        "columns": len(t["columns"])} for t in inv["tables"]]}
    dc = st.get("dbcode")
    if dc:
        out["dbcode"] = {"counts": dc["counts"], "read_from": dc["read_from"], "read_at": str(dc["read_at"]).replace("T", " "),
                         "encrypted": dc.get("encrypted") or [], "unreadable": dc.get("unreadable") or []}
    out["compare"] = st.get("dbcode_compare")
    if inv:
        sch = st.get("schema")
        if not sch:
            try:
                sch = _mod(raw, "schema").build_scripts(cfg, inv)
            except ValueError as e:
                out["scripts"] = {"error": str(e)}
                sch = None
        if sch:
            files = [f for f in sch["files"] if Path(f["path"]).is_file()]
            out["scripts"] = {"tables": sch["tables"], "files": [f["file"] for f in files], "skipped": len(sch.get("skipped") or []),
                              "unknown_types": {t: list(c) for t, c in list((sch.get("unknown_types") or {}).items())[:5]}}
    return out


def read_live(name: str, p: dict[str, Any]) -> dict[str, Any]:
    """Read the tables (and code) from the database, read-only. The password is used once and not kept."""
    folder, raw, cfg = _load(name)
    inv_mod = _mod(raw, "inventory")
    ui = _screens(raw, cfg)
    login = p.get("login", "windows")
    server, database = str(p.get("server", "")).strip(), str(p.get("database", "")).strip()
    user, password = str(p.get("user", "")).strip(), str(p.get("password", ""))
    if not server or not database:
        raise ServiceError("Fill in the server and the database.")
    if login in ("sql", "entra-password") and not (user and password):
        raise ServiceError("Fill in the user and the password.")
    with_code = bool(p.get("with_code"))
    try:
        inv_mod.read_live(cfg, server, database, login == "windows", user, password, bool(p.get("trust")),
                          p.get("kind") or "sqlserver", with_code=with_code, auth=login)
    except (RuntimeError, ValueError) as e:
        raise ServiceError(str(e)) from None
    if with_code and not (ui.ASSESS_TOGETHER and _has_code_files(folder, raw)):
        if _has_code_files(folder, raw):
            _mod(raw, "dbcode").compare(cfg, folder / _code_files_input(raw))
        else:
            _use_database_code(folder, raw, True)  # nothing else to assess: use what was read
    base._save(folder)
    return info(name)


def dba_script(name: str, db: str) -> tuple[str, str]:
    _, raw, cfg = _load(name)
    try:
        return _mod(raw, "inventory").script(cfg, db)
    except ValueError as e:
        raise ServiceError(str(e)) from None


def import_csv(name: str, db: str, filename: str, data: bytes) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    tmp = cfg.out("inventory", "upload_" + Path(filename).name)
    tmp.write_bytes(data)
    try:
        _mod(raw, "inventory").import_file(cfg, tmp, db)
    except ValueError as e:
        raise ServiceError(str(e)) from None
    base._save(folder)
    return info(name)


def set_code_source(name: str, source: str) -> dict[str, Any]:
    folder, raw, _ = _load(name)
    if source not in ("files", "database"):
        raise ServiceError("Choose the code files or the code from the database.")
    _use_database_code(folder, raw, source == "database")
    base._save(folder)
    return info(name)


def script_text(name: str, file: str) -> tuple[str, str]:
    _, raw, cfg = _load(name)
    sch = _mod(raw, "state").load_state(cfg).get("schema") or {}
    for f in sch.get("files", []):
        if f["file"] == file and Path(f["path"]).is_file():
            p = Path(f["path"])
            return p.name, p.read_text(encoding="utf-8")
    raise ServiceError("That script is not there: make the scripts again.")


def rebuild_scripts(name: str) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    try:
        _mod(raw, "schema").build_scripts(cfg)
    except ValueError as e:
        raise ServiceError(str(e)) from None
    base._save(folder)
    return info(name)


def use_tables_for_copy(name: str) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    inv = _mod(raw, "state").load_state(cfg).get("inventory")
    if not inv:
        raise ServiceError("Read the tables first.")
    new = json.loads(json.dumps(raw))
    new.setdefault("data", {})["tables"] = _mod(raw, "inventory").table_list(inv)
    _ui(raw).save_raw(folder, new)
    base._save(folder)
    return {"message": "Saved to the data settings. Check the mapping in Map the data."}


def overview_file(name: str) -> Path:
    _, raw, cfg = _load(name)
    ov = (_mod(raw, "state").load_state(cfg).get("overview") or {}).get("file")
    if not ov or not Path(ov).is_file():
        raise ServiceError("The code overview is made by the analysis: run it first.")
    return Path(ov)
