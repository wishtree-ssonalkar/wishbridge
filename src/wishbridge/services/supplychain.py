"""The Supply chain view of an open project as plain functions (no Streamlit, no web framework): assessment by business
area, the target supply chain model on Databricks, business checks, the logic to check, the report and the hand-off to
SupplyBridge / SupplyChain360, and the demo warehouse. Nothing here changes the client's code.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from wishbridge import hosting
from wishbridge.services import assessment as base
from wishbridge.services.assessment import ServiceError

SUITE_ENV = "SUPPLY_CHAIN_SUITE"  # set by the Supply Chain Suite, where both applications are one
SC360_URL_ENV = "SUPPLYCHAIN360_URL"


def _project(name: str):
    from wishbridge.scm.objects import Project

    folder = base._open(name)
    try:
        return Project.open(folder)
    except Exception as e:  # noqa: BLE001 - a settings file the warehouse cannot read
        raise ServiceError(f"This project's settings can't be read: {str(e).splitlines()[0]}") from None


def _assessed(p):
    from wishbridge.scm import assess

    a = assess.load(p)
    if not a:
        raise ServiceError("Assess the supply chain first (first tab).")
    return a


# ----------------------------------------------------------------- assessment

def areas() -> list[dict[str, Any]]:
    from wishbridge.scm import knowledge

    return [{"key": k, "title": a.title, "icon": a.icon} for k, a in knowledge.AREAS.items()]


def assessment(name: str) -> dict[str, Any]:
    from wishbridge.scm import assess

    p = _project(name)
    a = assess.load(p)
    return {"assessed": bool(a), "result": a, "areas": areas(), "phase": p.cfg.phase}


def run_assessment(name: str) -> dict[str, Any]:
    from wishbridge.scm import assess

    p = _project(name)
    try:
        assess.run(p)
    except Exception as e:  # noqa: BLE001 - nothing analysed yet
        raise ServiceError(f"The supply chain assessment could not run: {str(e).splitlines()[0]}") from None
    base._save(p.folder)
    return assessment(name)


def set_area(name: str, obj: str, area: str) -> dict[str, Any]:
    from wishbridge.scm import assess, knowledge

    if area not in knowledge.AREAS:
        raise ServiceError("Unknown business area.")
    p = _project(name)
    _assessed(p)
    assess.set_area(p, obj, area)
    return assessment(name)


# ----------------------------------------------------------------- target model

def _entities():
    from wishbridge.scm import rules, target
    from wishbridge.scm.model import TABLES

    return target, rules, TABLES


def target_model(name: str) -> dict[str, Any]:
    target, rules, TABLES = _entities()
    p = _project(name)
    a = _assessed(p)
    model = target.load(p)
    out: dict[str, Any] = {"model": model, "phase": p.cfg.phase,
                           "tables": sorted(o["name"] for o in a["objects"] if o["kind"] == "table"),
                           "transforms": [{"key": k, "label": v} for k, v in rules.TRANSFORMS.items()],
                           "entities": []}
    if not model:
        return out
    sqls = target.view_sql(p, model)
    for e in target.ENTITIES:
        spec = model["entities"].get(e)
        t = TABLES[e]
        cols = []
        for col in t.columns:
            c = (spec or {}).get("columns", {}).get(col.name, {})
            cols.append({"column": col.name, "required": col.required, "meaning": col.description,
                         "alias": (c.get("alias", spec.get("alias", "s")) if spec else "s") if "sql" not in c else "",
                         "source": c.get("col", "") if "sql" not in c else "(custom SQL)",
                         "transform": c.get("transform", "")})
        out["entities"].append({
            "key": e, "title": t.title, "from": spec["from"] if spec else "", "origin": spec.get("source", "") if spec else "",
            "problems": target.problems(e, spec) if spec else ["no source table yet"], "columns": cols if spec else [],
            "definition": json.dumps({k: spec.get(k) for k in ("joins", "where", "aggregate")}, indent=1) if spec else "",
            "sql": sqls.get(f"sc_{e}", "")})
    last = p.state().get("scm_target")
    out["last"] = last
    return out


def suggest(name: str) -> dict[str, Any]:
    target, _, _ = _entities()
    p = _project(name)
    target.save(p, target.suggest(p, _assessed(p)))
    return target_model(name)


def set_schema(name: str, schema: str) -> dict[str, Any]:
    target, _, _ = _entities()
    p = _project(name)
    model = target.load(p)
    if not model:
        raise ServiceError("Suggest the model first.")
    if schema.count(".") != 1 or not all(schema.split(".")):
        raise ServiceError("Give the views' place as catalog.schema.")
    model["schema"] = schema.strip()
    target.save(p, model)
    return target_model(name)


def use_table(name: str, entity: str, table: str) -> dict[str, Any]:
    from wishbridge.scm.objects import collect

    target, _, _ = _entities()
    p = _project(name)
    model = target.load(p)
    if not model or entity not in target.ENTITIES:
        raise ServiceError("Unknown table of the model.")
    cols = next((o.columns for o in collect(p) if o.name == table), [])
    model["entities"][entity] = {"from": table, "alias": "s", "joins": [], "source": "chosen by hand",
                                 "columns": {k: {"alias": "s", **v} for k, v in target.match_columns(entity, cols).items()}}
    target.save(p, model)
    return target_model(name)


def save_columns(name: str, entity: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    target, _, _ = _entities()
    p = _project(name)
    model = target.load(p)
    spec = (model or {}).get("entities", {}).get(entity)
    if not spec:
        raise ServiceError("That table of the model has no source table yet.")
    for r in rows:
        old = spec["columns"].get(r["column"], {})
        if r.get("source") == "(custom SQL)":
            if (r.get("transform") or "") != old.get("transform", ""):
                old["transform"] = r.get("transform") or ""
            continue
        if not r.get("source"):
            spec["columns"].pop(r["column"], None)
            continue
        spec["columns"][r["column"]] = {"alias": r.get("alias") or spec.get("alias", "s"), "col": r["source"],
                                        "transform": r.get("transform") or ""}
    target.save(p, model)
    return target_model(name)


def save_definition(name: str, entity: str, text: str) -> dict[str, Any]:
    target, _, _ = _entities()
    p = _project(name)
    model = target.load(p)
    spec = (model or {}).get("entities", {}).get(entity)
    if not spec:
        raise ServiceError("That table of the model has no source table yet.")
    try:
        spec.update(json.loads(text))
    except json.JSONDecodeError as e:
        raise ServiceError(f"Not valid JSON: {e}") from None
    target.save(p, model)
    return target_model(name)


def views_sql(name: str) -> str:
    target, _, _ = _entities()
    p = _project(name)
    model = target.load(p)
    if not model:
        raise ServiceError("Suggest the model first.")
    sqls = target.write_scripts(p, model)
    return "\n\n".join(s + ";" for s in sqls.values())


def deploy(name: str) -> dict[str, Any]:
    target, _, _ = _entities()
    p = _project(name)
    if p.cfg.phase == "assessment":
        raise ServiceError("In the assessment phase nothing is sent to Databricks.")
    model = target.load(p)
    if not model:
        raise ServiceError("Suggest the model first.")
    try:
        target.deploy(p, model)
    except Exception as e:  # noqa: BLE001 - login, warehouse, permission
        raise ServiceError(str(e).splitlines()[0][:400]) from None
    return target_model(name)


# ----------------------------------------------------------------- business checks

def checks_state(name: str) -> dict[str, Any]:
    from wishbridge.scm import checks, target

    p = _project(name)
    side = checks.source_side(p)
    note = {"federation": f"Source read through the federation catalog {getattr(p.cfg, 'source_catalog', '')}.",
            "tsql": f"Source read from {(p.cfg.local_db or {}).get('database')} on this computer."}.get(
        side or "", "No source connection in this project's data settings: only the Databricks side is counted.")
    return {"side": side, "note": note, "phase": p.cfg.phase, "has_model": bool(target.load(p)), "result": checks.load(p)}


def run_checks(name: str) -> dict[str, Any]:
    from wishbridge.scm import checks, target

    p = _project(name)
    if p.cfg.phase == "assessment" or not target.load(p):
        raise ServiceError("Needs the target model and a phase after the assessment.")
    try:
        checks.run(p)
    except Exception as e:  # noqa: BLE001
        raise ServiceError(str(e).splitlines()[0][:400]) from None
    return checks_state(name)


# ----------------------------------------------------------------- logic to check

def hotspots(name: str) -> dict[str, Any]:
    from wishbridge.scm import rules

    p = _project(name)
    a = _assessed(p)
    return {"spots": a["hotspots"] + a.get("converted_hotspots", []),
            "kinds": [{"title": h.title, "check": h.check} for h in rules.HOTSPOTS]}


# ----------------------------------------------------------------- report and hand-off

def report_html(name: str) -> str:
    from wishbridge.scm import report

    p = _project(name)
    _assessed(p)
    return report.build(p)


def save_report(name: str) -> dict[str, Any]:
    from wishbridge.scm import report

    p = _project(name)
    _assessed(p)
    return {"message": f"Saved: {report.write(p)}"}


def handoff_state(name: str) -> dict[str, Any]:
    from wishbridge import modules
    from wishbridge.scm import handoff

    p = _project(name)
    _assessed(p)
    out: dict[str, Any] = {"supplybridge": True, "supplybridge_note": "", "sc360": None}
    try:
        handoff.supplybridge_zip(p)
    except ValueError as e:
        out.update(supplybridge=False, supplybridge_note=str(e))
    if "insights" in modules.for_session():
        sc: dict[str, Any] = {"url": os.environ.get(SC360_URL_ENV, "http://127.0.0.1:8360"), "suite": bool(os.environ.get(SUITE_ENV)),
                              "laptop": not hosting.is_app(), "home": os.environ.get(handoff.SC360_HOME_ENV, "")}
        try:
            tid, text = handoff.supplychain360_tenant(p)
            sc.update(tenant=tid, text=text, warehouse_missing=not getattr(p.cfg, "warehouse_id", ""))
        except ValueError as e:
            sc["note"] = str(e)
        out["sc360"] = sc
    return out


def supplybridge_zip(name: str) -> bytes:
    from wishbridge.scm import handoff

    p = _project(name)
    _assessed(p)
    try:
        return handoff.supplybridge_zip(p)
    except ValueError as e:
        raise ServiceError(str(e)) from None


def sc360_tenant_text(name: str) -> str:
    from wishbridge.scm import handoff

    p = _project(name)
    try:
        return handoff.supplychain360_tenant(p)[1]
    except ValueError as e:
        raise ServiceError(str(e)) from None


def sc360_add(name: str, home: str = "") -> dict[str, Any]:
    from wishbridge.scm import handoff

    p = _project(name)
    if not os.environ.get(SUITE_ENV):
        if hosting.is_app():
            raise ServiceError(f"{hosting.LAPTOP_ONLY}: add it from a computer that has SupplyChain360.")
    try:
        tid = handoff.supplychain360_tenant(p)[0]
        where = handoff.install_supplychain360(p, os.environ.get(handoff.SC360_HOME_ENV, "") if os.environ.get(SUITE_ENV) else home)
    except ValueError as e:
        raise ServiceError(str(e)) from None
    return {"message": f"Added as {tid} ({where}). Open SupplyChain360, choose {tid} and click Refresh data.", "tenant": tid}


# ----------------------------------------------------------------- demo warehouse

def demo_write(folder: str = "") -> dict[str, Any]:
    from wishbridge.scm import demo

    dest = folder.strip() or str(Path.home() / "WishBridge" / "demo_supply_chain_dw")
    if hosting.is_app():
        dest = str(base.root() / "demo_supply_chain_dw")
    demo.write_code(dest)
    return {"message": f"Written to {dest}. Open that folder as a new SQL Server project, then come back here.", "folder": dest}


def demo_database(server: str, database: str = "") -> dict[str, Any]:
    from wishbridge.scm import demo

    if hosting.is_app():
        raise ServiceError(f"{hosting.LAPTOP_ONLY}: creating the demo database works on a laptop with SQL Server.")
    db = database.strip() or demo.DATABASE
    try:
        counts = demo.load_database(server.strip(), db)
    except Exception as e:  # noqa: BLE001 - driver, login, permission
        raise ServiceError(str(e).splitlines()[0][:400]) from None
    return {"message": f"{db} is ready: " + ", ".join(f"{k} {v:,}" for k, v in counts.items())}


def demo_defaults() -> dict[str, Any]:
    from wishbridge.scm import demo

    return {"folder": str(Path.home() / "WishBridge" / "demo_supply_chain_dw"), "server": r".\SQLEXPRESS",
            "database": demo.DATABASE, "app": hosting.is_app()}
