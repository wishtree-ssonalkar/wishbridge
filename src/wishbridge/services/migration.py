"""Code migration and data migration as plain functions (no Streamlit, no web framework): open a project, read and change
its settings, deploy the converted code, map the data, check it and copy it. Projects are the same ones the assessment
makes (services.assessment); this file adds what happens after the assessment.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from wishbridge import hosting
from wishbridge.services import assessment as base
from wishbridge.services.assessment import ServiceError
from wishbridge.ui import helpers as h

PHASES = ("assessment", "code-migration", "data-migration")
LOAD_MODES = ("append", "overwrite", "upsert", "incremental")
DATA_METHODS = ("federation", "files", "local", "live")
FILE_FORMATS = ("PARQUET", "CSV", "JSON", "AVRO", "ORC")
SECRET_FREE = {"catalog", "schema", "schema_map", "warehouse_id", "data_method", "source_catalog", "files_root", "file_format", "load_mode", "ai"}


def _mod(raw: dict, name: str):
    from wishbridge.warehouses import module

    return module(str(raw.get("source", "")), name)


def _load(name: str):
    folder = base._open(name)
    raw, cfg = base._config(folder)
    return folder, raw, cfg


def _save(folder: Path) -> None:
    base._save(folder)


# ----------------------------------------------------------------- open

def open_assessment_zip(filename: str, data: bytes) -> dict[str, Any]:
    """Open the zip an assessment saved ("Assess and save everything") as a project here, ready to migrate."""
    import tempfile

    from wishbridge.open_package import MANIFEST, open_package

    parent = base.root()
    tmp = Path(tempfile.mkdtemp(prefix="incoming-", dir=parent)) / Path(filename).name
    try:
        tmp.write_bytes(data)
        import zipfile

        try:
            with zipfile.ZipFile(tmp) as z:
                original = json.loads(z.read(MANIFEST))["name"] if MANIFEST in z.namelist() else ""
        except zipfile.BadZipFile:
            raise ServiceError(f"{filename} is not a zip file.") from None
        if not original:
            raise ServiceError(f"{filename} is not a WishBridge package (made by Assess and save everything).")
        name = original
        n = 1
        while (parent / name).exists():
            n += 1
            name = f"{original}-{n}"
        try:
            dest = open_package(tmp, parent, name)
        except (ValueError, OSError) as e:
            raise ServiceError(str(e)) from None
    finally:
        import shutil

        shutil.rmtree(tmp.parent, ignore_errors=True)
    _save(dest)
    return overview(dest.name)


def set_phase(name: str, phase: str) -> dict[str, Any]:
    if phase not in PHASES:
        raise ServiceError(f"Unknown phase '{phase}'.")
    folder, raw, _ = _load(name)
    if raw.get("phase") != phase:
        raw["phase"] = phase
        h.save_raw(folder, raw, check=False)
        _save(folder)
    return overview(name)


# ----------------------------------------------------------------- overview and settings

def get_settings(name: str) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    return {"catalog": cfg.catalog, "schema": cfg.schema, "warehouse_id": (raw.get("databricks") or {}).get("warehouse_id", ""),
            "host": (raw.get("databricks") or {}).get("host", ""), "ai": bool(cfg.ai_enabled),
            "schema_map": dict(raw.get("schema_map") or {}),
            "data_method": cfg.data_method, "source_catalog": cfg.source_catalog, "files_root": cfg.files_root,
            "file_format": cfg.file_format, "load_mode": cfg.load_mode, "in_app": hosting.is_app(),
            "options": {"data_methods": list(DATA_METHODS), "file_formats": list(FILE_FORMATS), "load_modes": list(LOAD_MODES)}}


def save_settings(name: str, patch: dict[str, Any]) -> dict[str, Any]:
    """Change the settings people change on a screen; anything else in project.yml is kept as it is."""
    unknown = set(patch) - SECRET_FREE
    if unknown:
        raise ServiceError(f"Unknown setting: {', '.join(sorted(unknown))}.")
    folder, raw, _ = _load(name)
    new = json.loads(json.dumps(raw))  # a copy
    db, data, fix = new.setdefault("databricks", {}), new.setdefault("data", {}), new.setdefault("autofix", {})
    for key, target, field in (("catalog", db, "catalog"), ("schema", db, "schema"), ("warehouse_id", db, "warehouse_id"),
                               ("data_method", data, "method"), ("source_catalog", data, "source_catalog"),
                               ("files_root", data, "files_root"), ("file_format", data, "file_format"),
                               ("load_mode", data, "mode")):
        if key in patch:
            target[field] = str(patch[key]).strip()
    if "ai" in patch:
        fix["ai"] = bool(patch["ai"])
    old_target = (raw.get("databricks") or {}).get("catalog", ""), (raw.get("databricks") or {}).get("schema", "")
    if {"catalog", "schema"} & set(patch):
        catalog, schema = str(db.get("catalog", "")), str(db.get("schema", ""))
        if not re.fullmatch(r"[A-Za-z0-9_]+", catalog) or not re.fullmatch(r"[A-Za-z0-9_]+", schema):
            raise ServiceError("The catalog and the schema may only have letters, digits and underscores.")
        if _mod(raw, "config").looks_like_prod(f"{catalog}.{schema}"):
            raise ServiceError("This looks like a production schema: use a test schema. WishBridge will not deploy there.")
        old_cat = str(old_target[0] or "")
        if old_cat and catalog != old_cat:  # schema names made from the old catalog follow the new one
            new["schema_map"] = {k: (f"{catalog}.{v[len(old_cat) + 1:]}" if str(v).startswith(old_cat + ".") else v)
                                 for k, v in (raw.get("schema_map") or {}).items()}
    if "schema_map" in patch:
        rows = patch["schema_map"]
        if not isinstance(rows, dict):
            raise ServiceError("The schema names must be a list of source schema and target.")
        new["schema_map"] = {str(k).strip(): str(v).strip() for k, v in rows.items() if str(k).strip() and str(v).strip()}
        for target in new["schema_map"].values():
            if not re.fullmatch(r"[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)?", target):
                raise ServiceError(f"'{target}' is not a valid catalog.schema name.")
            if _mod(raw, "config").looks_like_prod(target):
                raise ServiceError(f"'{target}' looks like a production schema: use a test schema.")
    if data.get("method") not in DATA_METHODS:
        raise ServiceError("The data method must be federation, files or local.")
    if str(data.get("file_format", "PARQUET")).upper() not in FILE_FORMATS:
        raise ServiceError("The file format must be PARQUET, CSV, JSON, AVRO or ORC.")
    if data.get("mode", "append") not in LOAD_MODES:
        raise ServiceError("The copy mode must be append, overwrite, upsert or incremental.")
    try:
        h.save_raw(folder, new)
    except Exception as e:  # noqa: BLE001 - the warehouse's own check of project.yml
        raise ServiceError(f"These settings are not valid: {str(e).splitlines()[0]}") from None
    _save(folder)
    if (db.get("catalog", ""), db.get("schema", "")) != old_target or new.get("schema_map") != raw.get("schema_map"):
        _mark_retarget(name)
    return get_settings(name)


def _mark_retarget(name: str) -> None:
    """The converted code carries the old catalog and schema names: remember that it has to be converted again."""
    folder, raw, cfg = _load(name)
    state = _mod(raw, "state")
    if "convert" in state.load_state(cfg):
        state.save_step(cfg, "retarget", {"pending": True})


def overview(name: str) -> dict[str, Any]:
    """Everything a screen needs to draw a project: phase, which steps are done, the last results."""
    folder, raw, cfg = _load(name)
    st = _mod(raw, "state").load_state(cfg)
    runner = _mod(raw, "runner")
    status = base.status(name)
    deploy = (st.get("deploy") or {}).get("summary") or {}
    load = st.get("load") or {}
    rec = (st.get("reconcile") or {}).get("summary") or {}
    return {
        "name": folder.name, "source": str(raw.get("source", "")), "phase": str(raw.get("phase", "assessment")),
        "converted": "convert" in st, "analyzed": "analyze" in st, "deployed": "deploy" in st,
        "deploy": deploy, "load": {"executed": bool(load.get("executed")), "summary": load.get("summary") or {}},
        "reconcile": rec, "running": bool(runner.is_running(cfg)), "status": status,
        "report": bool(base._report_file(cfg)), "reconvert": bool((st.get("retarget") or {}).get("pending")), "package": base._package_file(name) is not None,
        "mapped": len(h.table_rows(raw)),
        "target": cfg.target_schema, "target_label": _mod(raw, "targets").TARGETS[cfg.target].label, "source_label": cfg.source.label,
        "from_package": (folder / "opened_from_package.json").exists(),
        "has_code": bool(_h_files(folder, raw)),
        "has_results": any(k in st for k in ("analyze", "convert", "fit", "deploy", "reconcile")),
        "ai_enabled": bool(cfg.ai_enabled), "auto_converter": bool(getattr(cfg, "auto_converter", False)),
        "code_from_database": str(raw.get("code_from", "")) == "database",
    }


def _h_files(folder: Path, raw: dict) -> list:
    return _mod(raw, "ui.helpers").input_files(folder, str(raw.get("input") or "input"))


# ----------------------------------------------------------------- run

RUNS = {  # what the buttons start
    "deploy": ["deploy", "report"],
    "reconvert-deploy": ["analyze", "convert", "deploy", "report"],
    "migrate": ["analyze", "convert", "deploy", "report"],
    "copy": ["load", "reconcile", "report"],
}


def start_run(name: str, what: str, recreate: bool = False, ai: bool = False, only: list[str] | None = None,
              steps: list[str] | None = None, password: str = "") -> dict[str, Any]:
    _local_password(password)
    if what == "custom":  # the steps the person ticked on the Run tab
        chosen = [x for x in (steps or []) if x in ("analyze", "convert", "deploy", "report")]
        if not chosen:
            raise ServiceError("Choose at least one step.")
        RUNS_NOW = chosen
    else:
        RUNS_NOW = None
    if what != "custom" and what not in RUNS:
        raise ServiceError(f"Unknown run '{what}'.")
    folder, raw, cfg = _load(name)
    runner = _mod(raw, "runner")
    if runner.is_running(cfg):
        raise ServiceError("A run is already going: wait for it to finish.")
    if what == "deploy" and RUNS_NOW is None and (_mod(raw, "state").load_state(cfg).get("retarget") or {}).get("pending"):
        what = "reconvert-deploy"  # the catalog or schema changed after the conversion: convert again first
    opts: dict[str, Any] = {"recreate": bool(recreate), "ai": bool(ai)}
    if what == "copy":
        opts = {"execute": True}
        if only:
            opts["only"] = list(only)
    run_steps = RUNS_NOW or RUNS[what]
    if "convert" in run_steps:
        _mod(raw, "state").save_step(cfg, "retarget", {"pending": False})
    runner.start(cfg, run_steps, opts, keep_going=False)
    return base.status(name) or {"state": "running", "steps": []}


# ----------------------------------------------------------------- map the data and copy it

def _mapping_mod(raw: dict):
    return _mod(raw, "mapping")


def _wh(cfg, raw):
    if cfg.target != "databricks":  # another platform: nothing to ask Databricks
        return None
    return _mod(raw, "dbx").Warehouse(cfg)


def _wrap(fn, *args):
    try:
        return fn(*args)
    except ServiceError:
        raise
    except Exception as e:  # noqa: BLE001 - SqlError, connection problems: shown as they are
        raise ServiceError(str(e).splitlines()[0][:300] if str(e) else type(e).__name__) from None


def saved_mapping(name: str) -> list[dict[str, Any]]:
    folder, raw, cfg = _load(name)
    ts = [t for t in (raw.get("data") or {}).get("tables") or [] if isinstance(t, dict)]
    wheres = {t["source"]: t.get("where", "") for t in ts}
    keys = {t["source"]: ", ".join([t["key"]] if isinstance(t.get("key"), str) else t.get("key") or []) for t in ts}
    sinces = {t["source"]: t.get("since", "") for t in ts}
    return [{"copy": True, "source": r["source"], "target": r["target"] or cfg.map_table(r["source"]), "filter": wheres.get(r["source"], ""),
             "key": keys.get(r["source"], ""), "since": sinces.get(r["source"], "")}
            for r in h.table_rows(raw)]


def map_info(name: str) -> dict[str, Any]:
    """What the Map the data screen needs to know about the project."""
    folder, raw, cfg = _load(name)
    m = _mapping_mod(raw)
    local = dict(cfg.local_db or {})
    tc = _mod(raw, "target_connections")
    secret_label = "" if cfg.target == "databricks" else tc.needs_secret(cfg.target, cfg.target_connection)
    if not secret_label and cfg.data_method == "live":  # the one password box serves the source when it needs one
        secret_label = tc.needs_secret(cfg.source.key, cfg.source_connection)
    return {"data_method": cfg.data_method, "source_catalog": cfg.source_catalog, "target_schema": cfg.target_schema,
            "catalog": cfg.catalog, "load_mode": cfg.load_mode, "rows_per_minute": getattr(m, "ROWS_PER_MINUTE", 0),
            "needs_password": (cfg.data_method == "local" and not local.get("windows_login", True)) or bool(secret_label),
            "password_label": secret_label,
            "target": cfg.target,
            "target_label": _mod(raw, "targets").TARGETS[cfg.target].label,
            "local_user": local.get("user", ""), "local_server": local.get("server", ""),
            "filters": cfg.data_method in ("federation", "local")}


def set_load_mode(name: str, mode: str) -> dict[str, Any]:
    if mode not in LOAD_MODES:
        raise ServiceError("The copy mode must be append, overwrite, upsert or incremental.")
    folder, raw, _ = _load(name)
    new = json.loads(json.dumps(raw))
    new["data"] = {**(new.get("data") or {}), "mode": mode}
    h.save_raw(folder, new)
    _save(folder)
    return map_info(name)


def save_columns(name: str, source: str, chosen: dict[str, str]) -> list[dict[str, Any]]:
    """The hand-made pairing of one table's columns (empty: keep the column NULL), then check again."""
    folder, raw, _ = _load(name)
    new = json.loads(json.dumps(raw))
    tables = [dict(t) if isinstance(t, dict) else {"source": t} for t in (new.get("data") or {}).get("tables") or []]
    for t in tables:
        if t["source"] == source:
            t["columns"] = {k: v for k, v in chosen.items() if v}
    new["data"] = {**(new.get("data") or {}), "tables": tables}
    try:
        h.save_raw(folder, new)
    except Exception as e:  # noqa: BLE001
        raise ServiceError(f"The columns are not valid: {str(e).splitlines()[0]}") from None
    _save(folder)
    return check_mapping(name)


def _local_password(password: str) -> None:
    """The password of a database on this computer: passed to the copy running in the background, never written anywhere."""
    if password:
        import os

        from wishbridge.warehouses import module as _module

        os.environ[_module("ssis", "localdb").PASSWORD_ENV] = password
        os.environ[_module("ssis", "target_connections").SECRET_ENV] = password  # the target platform's password or secret
        os.environ[_module("ssis", "target_connections").SOURCE_SECRET_ENV] = password  # or the source's, read live


def propose_mapping(name: str, propose: bool = True) -> dict[str, Any]:
    """Read the source tables and the Databricks tables and pair them by name (or only list them: map by hand)."""
    folder, raw, cfg = _load(name)
    m = _mapping_mod(raw)

    def go():
        wh = _wh(cfg, raw)
        targets, sources = m.target_tables(cfg, wh), m.source_tables(cfg, wh)
        rows = [{"copy": True, "source": r["source"], "target": r["target"], "filter": "", "exists": bool(r.get("exists", True))}
                for r in m.propose(cfg, sources, targets)] if propose else []
        return {"rows": rows, "sources": sources, "targets": targets}
    return _wrap(go)


def save_mapping(name: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Save the table pairs, then check the columns of both sides."""
    folder, raw, cfg = _load(name)
    picked = []
    for r in rows:
        src, tgt = str(r.get("source") or "").strip(), str(r.get("target") or "").strip()
        if not (src and tgt) or r.get("copy") is False:
            continue
        parts = tgt.split(".")
        tgt = f"{cfg.target_schema}.{tgt}" if len(parts) == 1 else f"{cfg.catalog}.{tgt}" if len(parts) == 2 else tgt
        picked.append({**r, "copy": True, "source": src, "target": tgt})
    if not picked:
        raise ServiceError("Pick at least one table to copy.")
    new = json.loads(json.dumps(raw))
    tables = h.rows_to_tables(picked, (raw.get("data") or {}).get("tables"))
    filters = {r["source"]: str(r.get("filter") or "").strip() for r in picked}
    keys = {r["source"]: [k.strip() for k in str(r.get("key") or "").split(",") if k.strip()] for r in picked}
    sinces = {r["source"]: str(r.get("since") or "").strip() for r in picked}
    for i, t in enumerate(tables):
        entry = dict(t) if isinstance(t, dict) else {"source": t}
        entry.pop("where", None)
        entry.pop("key", None)
        entry.pop("since", None)
        if keys.get(entry["source"]):
            entry["key"] = keys[entry["source"]]
        if sinces.get(entry["source"]):
            entry["since"] = sinces[entry["source"]]
        if filters.get(entry["source"]):
            entry["where"] = filters[entry["source"]]
        tables[i] = entry if len(entry) > 1 else entry["source"]
    new["data"] = {**(new.get("data") or {}), "tables": tables}
    try:
        h.save_raw(folder, new)
    except Exception as e:  # noqa: BLE001
        raise ServiceError(f"The mapping is not valid: {str(e).splitlines()[0]}") from None
    _save(folder)
    return check_mapping(name)


def check_mapping(name: str) -> list[dict[str, Any]]:
    folder, raw, cfg = _load(name)
    return _wrap(lambda: _json_safe(_mapping_mod(raw).check(cfg)))


def preflight(name: str, password: str = "") -> dict[str, Any]:
    """Before copying: the source is reachable, every Databricks table exists, how many rows there are."""
    folder, raw, cfg = _load(name)
    _local_password(password)
    return _wrap(lambda: _json_safe(_mapping_mod(raw).preflight(cfg)))


def copy_results(name: str) -> list[dict[str, Any]]:
    folder, raw, cfg = _load(name)
    ld = _mod(raw, "state").load_state(cfg).get("load") or {}
    return [{"source": t["source"], "target": t["target"], "status": t["status"], "rows": t.get("rows"), "error": t.get("error", "")}
            for t in ld.get("tables", [])] if ld.get("executed") else []


# ----------------------------------------------------------------- run the converted ETL on a timetable

def _schedule_info(name: str, runs: int = 5) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    sch = _mod(raw, "schedule")
    info = _json_safe(sch.status(cfg, runs))
    info["presets"] = [{"key": k, "cron": c, "label": label} for k, (c, label) in sch.PRESETS.items()]
    info["default_cron"], info["default_timezone"] = sch.DEFAULT_CRON, sch.DEFAULT_TIMEZONE
    return info


def load_behavior(name: str, refresh: bool = False) -> dict[str, Any]:
    """What the old ETL does with the data (full reload, append, upsert, incremental ...), read from the code."""
    folder, raw, cfg = _load(name)
    lb = _mod(raw, "loadbehavior")
    return _wrap(lambda: _json_safe(lb.analyze(cfg) if refresh or not lb.saved(cfg) else lb.saved(cfg)))


def load_behavior_save(name: str, changes: dict[str, dict[str, str]]) -> dict[str, Any]:
    """The person's corrections (pattern and key per file); kept when the code is analysed again."""
    folder, raw, cfg = _load(name)
    return _wrap(lambda: _json_safe(_mod(raw, "loadbehavior").confirm(cfg, changes)))


def schedule_status(name: str) -> dict[str, Any]:
    """The saved timetable of the converted notebooks and their latest runs (the runs are read from the workspace)."""
    return _wrap(_schedule_info, name)


def schedule_save(name: str, cron: str, timezone: str, enabled: bool, allow_prod: bool = False) -> dict[str, Any]:
    """Create the Databricks job (or change the one made before). It is paused unless the person switches it on."""
    folder, raw, cfg = _load(name)
    sch = _mod(raw, "schedule")
    _wrap(sch.run_schedule, cfg, cron or sch.DEFAULT_CRON, timezone or sch.DEFAULT_TIMEZONE, not enabled, allow_prod)
    return _wrap(_schedule_info, name)


def schedule_pause(name: str, paused: bool) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    _wrap(_mod(raw, "schedule").set_paused, cfg, paused)
    return _wrap(_schedule_info, name)


def schedule_run_now(name: str) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    return _wrap(_mod(raw, "schedule").run_now, cfg)


def failed_targets(name: str) -> list[str]:
    folder, raw, cfg = _load(name)
    return _mapping_mod(raw).again_targets(_mod(raw, "state").load_state(cfg))


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def test_source_connection(name: str, password: str = "") -> dict[str, Any]:
    """Settings, Test connection to the warehouse the data is read from (data.method: live)."""
    folder, raw, cfg = _load(name)
    return _mod(raw, "target_connections").test_source_connection(cfg, password or None)


def test_connection(name: str, password: str = "") -> dict[str, Any]:
    """Settings, Test connection: open the target platform's connection with the saved settings and this password."""
    folder, raw, cfg = _load(name)
    if cfg.target == "databricks":
        raise ServiceError("Databricks has its own workspace check (Settings, Databricks workspace).")
    c = _mod(raw, "target_connections")
    return c.test_connection(cfg, password or None)
