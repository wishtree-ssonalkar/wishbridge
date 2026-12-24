"""The Settings step as plain functions: the same fields and checks as the original screen (phase, source system,
converter, schema names, Databricks workspace login, target, source data, AI and estimates). No Streamlit in here."""

from __future__ import annotations

import json
import re
from typing import Any

from wishbridge import hosting
from wishbridge.services import assessment as base
from wishbridge.services import migration as mig
from wishbridge.services.assessment import ServiceError
from wishbridge.services.migration import _load, _mod

PHASES = {"assessment": "Assessment - offline: analyze and convert the code",
          "code-migration": "Code migration - create the tables and code in the new platform",
          "data-migration": "Data migration - copy the data and check it matches"}
IDENT = re.compile(r"[A-Za-z0-9_]+")
METHODS = ("federation", "local", "files", "live")


def _ui(raw: dict):
    return _mod(raw, "ui.helpers")


def _wrap(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ServiceError:
        raise
    except Exception as e:  # noqa: BLE001 - SDK / SQL errors: shown as they are
        text = str(e).strip().splitlines()
        raise ServiceError((text[0] if text else type(e).__name__)[:300]) from None


def _db_types(raw: dict) -> dict[str, Any]:
    sd = _mod(raw, "source_db")
    out = {}
    for key, t in sd.DB_TYPES.items():
        out[key] = {"label": t.label, "port": t.port, "catalog_label": t.catalog_label,
                    "catalog_option": bool(t.catalog_option), "extra": [{"key": k, "label": l} for k, l in t.extra]}
    return out


def get(name: str) -> dict[str, Any]:
    """Everything the Settings screen shows: the values, and the choices each one offers."""
    folder, raw, cfg = _load(name)
    config = _mod(raw, "config")
    sd = _mod(raw, "source_db")
    dbx, data = raw.get("databricks") or {}, raw.get("data") or {}
    fix, est = raw.get("autofix") or {}, raw.get("estimate") or {}
    source = cfg.source.key
    transpiler = str(raw.get("transpiler") or "auto").lower()
    try:
        profiles = _ui(raw).list_profiles()
    except Exception:  # noqa: BLE001 - no Databricks login file: none listed
        profiles = []
    phase = config.normalise_phase(raw.get("phase"))
    return {
        "phase": phase if phase in PHASES else "code-migration", "phases": PHASES,
        "in_app": hosting.is_app(), "laptop_only": hosting.LAPTOP_ONLY,
        "app_profile": hosting.APP_PROFILE if hosting.is_app() else "",
        "source": source, "source_label": cfg.source.label,
        "target": cfg.target,
        "connection": dict(raw.get("target_connection") or {}),
        "source_connection": dict(raw.get("source_connection") or {}),
        "live_sources": sorted(_mod(raw, "target_connections").SOURCE_CONNECTORS),
        "connection_fields": _mod(raw, "target_connections").FIELDS,
        "connection_secret": {k: _mod(raw, "target_connections").NEEDS_SECRET.get(k, "") for k in _mod(raw, "target_connections").FIELDS},
        "targets": [{"key": k, "label": x.label, "status": x.status, "note": x.note} for k, x in _mod(raw, "targets").TARGETS.items()],
        "sources": [{"key": k, "label": s.label, "dialect": s.dialect} for k, s in config.SOURCES.items()],
        "converters": {k: list(v) for k, v in config.CONVERTER_DIALECTS.items()},
        "converter_summary": config.converter_summary(source),
        "transpiler": transpiler,
        "scope": str(raw.get("scope") or "all").lower(),
        "schema_map": [{"source_schema": k, "target": v} for k, v in (raw.get("schema_map") or {}).items()],
        "databricks": {"profile": dbx.get("profile", "DEFAULT"), "host": str(dbx.get("host") or ""),
                       "warehouse_id": str(dbx.get("warehouse_id") or ""), "catalog": dbx.get("catalog", "main"),
                       "schema": dbx.get("schema", "wishbridge")},
        "profiles": profiles,
        "data": {"method": data.get("method", "federation"), "source_catalog": data.get("source_catalog", ""),
                 "files_root": data.get("files_root", ""), "file_format": str(data.get("file_format", "PARQUET")).upper(),
                 "mode": data.get("mode", "append"), "local": dict(data.get("local") or {})},
        "source_db": {k: v for k, v in (raw.get("source_db") or {}).items() if k != "password"},
        "db_types": _db_types(raw), "default_db_type": sd.DEFAULT_FOR_SOURCE.get(source, "sqlserver") or "",
        "not_supported_hint": sd.NOT_SUPPORTED_HINT,
        "autofix": {"ai": bool(fix.get("ai", False)), "assist": bool(fix.get("assist", False)),
                    "model": fix.get("model", "claude-opus-5-5")},
        "hours_per_issue": float(est.get("hours_per_issue", 0.5)),
    }


# ----------------------------------------------------------------- the workspace

def profiles(name: str) -> list[dict[str, Any]]:
    _, raw, _ = _load(name)
    return _wrap(_ui(raw).list_profiles)


def workspace(name: str, profile: str) -> dict[str, Any]:
    """Who we are in that workspace and the warehouses and catalogs visible there."""
    _, raw, _ = _load(name)
    return _wrap(_ui(raw).list_workspace, profile)


def sign_in(name: str, host: str, profile: str) -> dict[str, Any]:
    if hosting.is_app():
        raise ServiceError(f"{hosting.LAPTOP_ONLY}")
    _, raw, _ = _load(name)
    ok, msg = _ui(raw).sign_in(host, profile)
    if not ok:
        raise ServiceError(msg)
    return {"message": msg, "profiles": _ui(raw).list_profiles()}


# ----------------------------------------------------------------- saving

def problems(body: dict[str, Any], raw: dict) -> list[str]:
    """What must be filled in before leaving Settings (the same list as the original screen)."""
    config = _mod(raw, "config")
    phase = body.get("phase")
    out = []
    if not body.get("source"):
        out.append("Source system")
    if phase == "assessment":
        return out
    db, data = body.get("databricks") or {}, body.get("data") or {}
    profile_list = {p["name"]: p for p in (body.get("profiles") or [])}
    login = profile_list.get(db.get("profile"))
    if not login:
        out.append("Workspace login: choose a saved login or sign in to the client's workspace")
    elif login.get("valid") is False:
        out.append("Workspace login has expired: sign in again")
    catalog, schema = str(db.get("catalog") or "").strip(), str(db.get("schema") or "").strip()
    if not catalog:
        out.append("Catalog")
    elif not IDENT.fullmatch(catalog):
        out.append("Catalog: letters, digits and _ only")
    if not schema:
        out.append("Test schema")
    elif not IDENT.fullmatch(schema):
        out.append("Test schema: letters, digits and _ only")
    elif config.looks_like_prod(f"{catalog}.{schema}"):
        out.append("Test schema: it looks like production - use a test schema")
    if phase != "data-migration":
        return out
    method = data.get("method")
    if method == "local":
        local = data.get("local") or {}
        if not (local.get("server") and local.get("database")):
            out.append("Data to copy: the server and the database on this computer")
    elif method == "files":
        if not str(data.get("files_root") or "").strip():
            out.append("Data to copy: the files folder (volume path) the exported tables are in")
    elif not str(data.get("source_catalog") or "").strip():
        out.append("Source database: create the connection (Source database section) or enter the source catalog")
    return out


def save(name: str, body: dict[str, Any], check_target: bool = False, create_catalog: bool = False) -> dict[str, Any]:
    """Save the values sent (a part of the settings is enough; the rest is kept). With check_target the workspace, catalog,
    schema and SQL warehouse are asked from Databricks first, and a new catalog or schema is created."""
    folder, raw, cfg = _load(name)
    config = _mod(raw, "config")
    new = json.loads(json.dumps(raw))
    phase = body.get("phase", config.normalise_phase(raw.get("phase")))
    if phase not in PHASES:
        raise ServiceError(f"Unknown phase '{phase}'.")
    if "phase" in body:
        new["phase"] = phase
    if "source" in body:
        if body["source"] not in config.SOURCES:
            raise ServiceError(f"Unknown source system '{body['source']}'.")
        new["source"] = body["source"]
    if "target" in body:
        try:
            new["target"] = _mod(raw, "targets").normalise(body["target"])
        except Exception as e:  # noqa: BLE001 - TargetError of this warehouse
            raise ServiceError(str(e)) from None
    if "connection" in body:  # where the data goes when the target is not Databricks (never a password)
        conn = body["connection"] if isinstance(body["connection"], dict) else {}
        allowed = {f["key"] for fields in _mod(raw, "target_connections").FIELDS.values() for f in fields}
        new["target_connection"] = {str(k): str(v).strip() for k, v in conn.items() if k in allowed and str(v).strip()}
    if "source_connection" in body:  # the warehouse the data is read from (never a password)
        conn = body["source_connection"] if isinstance(body["source_connection"], dict) else {}
        allowed = {f["key"] for fields in _mod(raw, "target_connections").FIELDS.values() for f in fields}
        new["source_connection"] = {str(k): str(v).strip() for k, v in conn.items() if k in allowed and str(v).strip()}
    if "transpiler" in body:
        t = str(body["transpiler"] or "auto").lower()
        if t == "auto":
            new.pop("transpiler", None)
        elif t in config.CONVERTER_DIALECTS:
            new["transpiler"] = t
        else:
            raise ServiceError(f"Unknown converter '{t}'.")
    if "scope" in body:
        if body["scope"] not in ("all", "recommended"):
            raise ServiceError("What to deploy: everything, or only what belongs on Databricks.")
        new["scope"] = body["scope"]
    if "schema_map" in body:
        rows = body["schema_map"]
        mapped = {str(r.get("source_schema", "")).strip(): str(r.get("target", "")).strip() for r in rows if isinstance(r, dict)}
        mapped = {k: v for k, v in mapped.items() if k and v}
        for target in mapped.values():
            if not re.fullmatch(r"[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)?", target):
                raise ServiceError(f"'{target}' is not a valid catalog.schema name.")
            if config.looks_like_prod(target):
                raise ServiceError(f"'{target}' looks like a production schema: use a test schema.")
        new["schema_map"] = mapped
    old_db = raw.get("databricks") or {}
    if "databricks" in body:
        db = {**old_db, **{k: (str(v).strip() if v is not None else "") for k, v in body["databricks"].items()
                          if k in ("profile", "host", "warehouse_id", "catalog", "schema")}}
        catalog, schema = str(db.get("catalog", "")), str(db.get("schema", ""))
        if phase != "assessment" and ("catalog" in body["databricks"] or "schema" in body["databricks"]):
            if not IDENT.fullmatch(catalog) or not IDENT.fullmatch(schema):
                raise ServiceError("The catalog and the schema may only have letters, digits and underscores.")
            if config.looks_like_prod(f"{catalog}.{schema}"):
                raise ServiceError("This looks like a production schema: use a test schema. WishBridge will not deploy there.")
        old_cat = str(old_db.get("catalog") or "")
        if old_cat and catalog != old_cat and "schema_map" not in body:  # schema names made from the old catalog follow it
            new["schema_map"] = {k: (f"{catalog}.{v[len(old_cat) + 1:]}" if str(v).startswith(old_cat + ".") else v)
                                 for k, v in (raw.get("schema_map") or {}).items()}
        new["databricks"] = db
        if check_target and phase != "assessment":
            errors = _wrap(_ui(raw).check_target, str(db.get("profile") or ""), catalog.strip(),
                           str(db.get("warehouse_id") or "").strip(), schema=schema.strip(), create_catalog=create_catalog)
            if errors:
                raise ServiceError("\n".join(errors))
    if "data" in body:
        d = {**(raw.get("data") or {}), **{k: v for k, v in body["data"].items() if k in
                                           ("method", "source_catalog", "files_root", "file_format", "mode", "local")}}
        if d.get("method") not in METHODS:
            raise ServiceError("The data method must be federation, files, local or live.")
        if str(d.get("file_format", "PARQUET")).upper() not in mig.FILE_FORMATS:
            raise ServiceError("The file format must be PARQUET, CSV, JSON, AVRO or ORC.")
        if d.get("mode", "append") not in mig.LOAD_MODES:
            raise ServiceError("The copy mode must be append or overwrite.")
        new["data"] = d
    if "autofix" in body:
        a = body["autofix"]
        new["autofix"] = {**(raw.get("autofix") or {}), "ai": bool(a.get("ai")), "assist": bool(a.get("assist")),
                          "model": str(a.get("model") or "claude-opus-5-5")}
    if "hours_per_issue" in body:
        try:
            new["estimate"] = {**(raw.get("estimate") or {}), "hours_per_issue": float(body["hours_per_issue"])}
        except (TypeError, ValueError):
            raise ServiceError("Hours per open item must be a number.") from None
    try:
        _ui(raw).save_raw(folder, new)
    except Exception as e:  # noqa: BLE001 - the warehouse's own check of project.yml
        raise ServiceError(f"These settings are not valid: {str(e).splitlines()[0]}") from None
    base._save(folder)
    nd = new.get("databricks") or {}
    if (nd.get("catalog"), nd.get("schema")) != (old_db.get("catalog"), old_db.get("schema")) or new.get("schema_map") != raw.get("schema_map"):
        mig._mark_retarget(name)
    return get(name)


# ----------------------------------------------------------------- the source database (Lakehouse Federation)

def source_db_create(name: str, settings: dict[str, Any], password: str) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    sd, dbx = _mod(raw, "source_db"), _mod(raw, "dbx")
    clean = {"type": settings.get("type"), "host": str(settings.get("host", "")).strip(),
             "port": int(settings.get("port") or 0), "database": str(settings.get("database", "")).strip(),
             "user": str(settings.get("user", "")).strip(), "options": dict(settings.get("options") or {})}
    if not (clean["host"] and clean["user"] and password):
        raise ServiceError("Fill in the server, the user and the password.")
    made = _wrap(sd.create_connection, cfg, clean, password, dbx.Warehouse(cfg))
    new = json.loads(json.dumps(raw))
    new["source_db"] = {**clean, "connection": made["connection"], "catalog": made["catalog"]}
    new["data"] = {**(raw.get("data") or {}), "method": "federation", "source_catalog": made["catalog"]}
    _ui(raw).save_raw(folder, new)
    base._save(folder)
    return {"message": f"Created connection `{made['connection']}` and catalog `{made['catalog']}`. Press Test connection to check "
                       "Databricks can reach the database.", "settings": get(name)}


def source_db_test(name: str) -> dict[str, Any]:
    _, raw, cfg = _load(name)
    sd, dbx = _mod(raw, "source_db"), _mod(raw, "dbx")
    catalog = (raw.get("source_db") or {}).get("catalog")
    if not catalog:
        raise ServiceError("Create the connection first.")
    schemas = _wrap(sd.test_connection, catalog, dbx.Warehouse(cfg))
    return {"message": f"Databricks reached the database: {len(schemas)} schema(s) found.", "schemas": list(schemas)}


def source_db_remove(name: str) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    sd, dbx = _mod(raw, "source_db"), _mod(raw, "dbx")
    _wrap(sd.remove_connection, cfg, dbx.Warehouse(cfg))
    new = json.loads(json.dumps(raw))
    new.pop("source_db", None)
    new["data"] = {**(raw.get("data") or {}), "source_catalog": ""}
    _ui(raw).save_raw(folder, new)
    base._save(folder)
    return {"message": "Connection, catalog and stored password removed from Databricks.", "settings": get(name)}


# ----------------------------------------------------------------- tests of the data source

def test_local(name: str, local_db: dict[str, Any], password: str = "") -> dict[str, Any]:
    if hosting.is_app():
        raise ServiceError(hosting.LAPTOP_ONLY)
    _, raw, _ = _load(name)
    ok, msg = _ui(raw).test_local_db(local_db, password)
    return {"ok": bool(ok), "message": msg}


def check_volume(name: str, files_root: str) -> dict[str, Any]:
    _, raw, cfg = _load(name)
    ok, msg = _ui(raw).check_volume((raw.get("databricks") or {}).get("profile") or cfg.profile, files_root.strip())
    return {"ok": bool(ok), "message": msg}


def check_files(name: str, files_root: str) -> dict[str, Any]:
    _, raw, cfg = _load(name)
    ok, msg = _ui(raw).check_files_folder((raw.get("databricks") or {}).get("profile") or cfg.profile, files_root.strip())
    return {"ok": bool(ok), "message": msg}
