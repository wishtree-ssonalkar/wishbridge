"""Step 3 - Deploy & validate: run converted DDL in a dev schema and EXPLAIN every query/DML.

DML is only planned (EXPLAIN), never executed, unless --execute-dml is given,
so validation does not change data. Re-running keeps objects that already exist;
--recreate rebuilds them with CREATE OR REPLACE.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import targets as _targets
from .config import ProjectConfig, looks_like_prod
from .dbx import SqlError, Warehouse
from .sqltext import split_statements, statement_kind
from .state import load_state, save_step


_ALREADY_EXISTS = re.compile(r"\b(TABLE_OR_VIEW|ROUTINE|FUNCTION|SCHEMA)_ALREADY_EXISTS\b")
_CREATE = re.compile(
    r"^(\s*(?:--[^\n]*\n\s*)*)CREATE\s+(?!OR\s+REPLACE\b)(?!TEMP(?:ORARY)?\b)(TABLE|VIEW|PROCEDURE|FUNCTION)\b",
    re.IGNORECASE,
)


def _first_line(msg: str) -> str:
    return (msg or "").strip().splitlines()[0][:400] if msg else ""


def or_replace(stmt: str) -> str:
    """CREATE TABLE|VIEW|PROCEDURE|FUNCTION -> CREATE OR REPLACE ... (leading comments allowed)."""
    return _CREATE.sub(lambda m: f"{m.group(1)}CREATE OR REPLACE {m.group(2)}", stmt, count=1)


NOTEBOOK_HEADER = "# Databricks notebook source"


def with_target_schema(text: str, cfg: ProjectConfig) -> str:
    """Make the notebook's first cell select the project's target catalog and schema."""
    rest = text.lstrip().removeprefix(NOTEBOOK_HEADER).lstrip("\r\n")
    cell = (f"# Added by WishBridge: run in the project's target schema\n"
            f"spark.sql(\"USE CATALOG `{cfg.catalog}`\")\n"
            f"spark.sql(\"USE SCHEMA `{cfg.schema}`\")\n")
    return f"{NOTEBOOK_HEADER}\n{cell}\n# COMMAND ----------\n\n{rest}"


_NOT_SCHEMAS = {"sys", "information_schema", "master", "msdb", "tempdb", "model", "inserted", "deleted"}
_SCHEMA_USE = re.compile(
    r"(?:\bCREATE\s+SCHEMA\s+(?:IF\s+NOT\s+EXISTS\s+)?\[?(\w+)\]?"
    r"|\bSCHEMA_ID\(\s*'(\w+)'\s*\)"
    r"|\b(?:CREATE|ALTER)\s+(?:OR\s+ALTER\s+)?(?:TABLE|VIEW|PROC(?:EDURE)?|FUNCTION)\s+\[?(\w+)\]?\.\[?\w+"
    r"|\b(?:FROM|JOIN|INTO|UPDATE|EXEC(?:UTE)?|TRUNCATE\s+TABLE|MERGE|REFERENCES)\s+\[?(\w+)\]?\.\[?\w+(?!\w)\]?(?!\s*\.))",
    re.IGNORECASE)


def code_schemas(text: str) -> set[str]:
    """Schemas a piece of SQL creates or uses (`dw.Orders`, CREATE SCHEMA etl): a table's alias (`o.Amount`) never follows
    these keywords, so it is not taken for one."""
    text = re.sub(r"--[^\n]*|/\*.*?\*/", " ", text, flags=re.DOTALL)
    found = {g for m in _SCHEMA_USE.finditer(text) for g in m.groups() if g}
    return {n for n in found if n.lower() not in _NOT_SCHEMAS}


def source_schemas(cfg: ProjectConfig) -> set[str]:
    """The schemas of the client's warehouse: from the tables and the code read from its database, and from the
    schemas the code files themselves create or use (a folder of scripts has no database to ask)."""
    inv = load_state(cfg).get("inventory") or {}
    names = {t["schema"] for t in inv.get("tables", []) if t.get("schema")}
    code = cfg.path.parent / "database_code"
    if code.is_dir():
        names |= {p.name for p in code.iterdir() if p.is_dir()}
    from .staging import read_source, source_files

    for rel in source_files(cfg):
        if rel.suffix.lower() in (".sql", ".ddl", ".prc"):
            try:
                names |= code_schemas(read_source(cfg.input_dir / rel))
            except OSError:
                pass
    return names


def deploy_schema_map(cfg: ProjectConfig) -> dict[str, str]:
    """Where each source schema goes in Databricks: the mapping in Settings, else the project's target schema - so
    `dw.FactDailySales` is created and used as `<catalog>.<schema>.FactDailySales`, whatever catalog is chosen now."""
    explicit = {k.lower() for k in cfg.schema_map}
    mapping = {s: cfg.target_schema for s in sorted(source_schemas(cfg)) if s.lower() not in explicit}
    mapping.update(cfg.schema_map)
    return mapping


def workspace_folder(wh: Warehouse, cfg: ProjectConfig) -> str:
    from wishbridge.hosting import is_app

    if is_app():  # the app's own folder is hidden from people: deploy where the team can open the notebooks
        return f"/Workspace/Shared/wishbridge/{cfg.name}"
    user = wh.w.current_user.me().user_name
    return f"/Workspace/Users/{user}/wishbridge/{cfg.name}"


def deployable_file(cfg: ProjectConfig, f: dict[str, Any]) -> Path | None:
    """The file to deploy: the hand fix (overrides/) when there is one - so fixes reach Databricks without
    converting again - else the converted file."""
    if cfg.overrides_dir:
        fixed = cfg.overrides_dir / f["file"]
        if fixed.is_file():
            return fixed
    final = Path(f["final"]) if f.get("final") else None
    return final if final is not None and final.is_file() else None


def _upload(wh: Warehouse, cfg: ProjectConfig, f: dict[str, Any], schema_map: dict[str, str] | None = None
            ) -> dict[str, Any]:
    """Upload a converted notebook or helper module to the workspace (notebooks run with `wishbridge execute`)."""
    from databricks.sdk.service.workspace import ImportFormat

    src = deployable_file(cfg, f)
    if src is None:
        return {"file": f["file"], "statements": 1, "passed": 0, "ok": False, "results": [
            {"n": 1, "kind": f["kind"], "action": "skip", "ok": False, "error": "Not converted - nothing to upload"}]}
    text = src.read_text(encoding="utf-8-sig")
    renamed = 0
    if f["kind"] == "notebook":
        from .rules import map_schemas_in_notebook_counted

        text, renamed = map_schemas_in_notebook_counted(text, schema_map or {})
        text = with_target_schema(text, cfg)
    folder = workspace_folder(wh, cfg)
    name = f["file"].replace("\\", "/")
    path = f"{folder}/{name}"
    result: dict[str, Any] = {"n": 1, "kind": f["kind"], "action": "upload"}
    try:
        wh.w.workspace.mkdirs(path.rsplit("/", 1)[0])
        # AUTO: a file with the notebook header becomes a notebook (".py" dropped), anything else a workspace file
        wh.w.workspace.upload(path, text.encode("utf-8"), format=ImportFormat.AUTO, overwrite=True)
        result.update(ok=True, path=path.removesuffix(".py") if f["kind"] == "notebook" else path)
    except Exception as e:  # the SDK raises several error types; report the message
        result.update(ok=False, error=_first_line(str(e)))
    return {"file": f["file"], "statements": 1, "passed": int(result["ok"]), "ok": result["ok"], "results": [result],
            "renamed": renamed}


def run_deploy(cfg: ProjectConfig, execute_dml: bool = False, allow_prod: bool = False, recreate: bool = False,
               wh: Warehouse | None = None) -> dict[str, Any]:
    if not _targets.is_databricks(cfg):
        return _targets.run_deploy_target(cfg, execute_dml, recreate)
    if looks_like_prod(cfg.target_schema) and not allow_prod:
        raise SqlError(f"Target {cfg.target_schema} looks like production. Deploy to a dev schema or pass --allow-prod.")
    convert = load_state(cfg).get("convert")
    if not convert:
        raise SqlError("Nothing to deploy - run `wishbridge convert` first.")

    wh = wh or Warehouse(cfg)
    wh.run(f"CREATE SCHEMA IF NOT EXISTS {cfg.target_schema}")
    from dataclasses import replace

    from .fit import excluded_files
    from .rules import map_schemas_counted

    # The table scripts are rebuilt for today's target (the catalog may have changed since the assessment), and the
    # warehouse's own schemas (dw, stg, ...) are mapped to the target in every statement.
    smap = deploy_schema_map(cfg)
    for target in sorted({t for t in smap.values() if t.count(".") == 1} - {cfg.target_schema}):
        # schemas named in Settings (e.g. sap -> main.sap_raw) are created too, with the same production guard
        if looks_like_prod(target) and not allow_prod:
            raise SqlError(f"Target {target} (schema_map) looks like production. Map it to a dev schema or pass "
                           f"--allow-prod.")
        wh.run(f"CREATE SCHEMA IF NOT EXISTS {target}")
    fresh: dict[str, Path] = {}
    rebuilt: dict[str, int] = {}
    if (load_state(cfg).get("inventory") or {}).get("tables"):
        from .schema import build_scripts

        try:
            built = build_scripts(replace(cfg, schema_map=smap))["files"]
            fresh = {s["file"]: Path(s["path"]) for s in built}
            rebuilt = {s["file"]: s["tables"] for s in built}
        except ValueError:
            fresh = {}

    left_out = excluded_files(cfg, load_state(cfg).get("fit"))

    files: list[dict[str, Any]] = []
    for f in convert["files"]:
        if f["file"] in left_out:
            files.append({"file": f["file"], "statements": 0, "passed": 0, "ok": True, "results": [
                {"n": 1, "kind": "file", "action": "left-out", "ok": True,
                 "note": f"Not deployed - fit check: {left_out[f['file']]} (scope: recommended)"}]})
            continue
        if f.get("kind", "sql") != "sql":
            files.append(_upload(wh, cfg, f, smap))
            continue
        src = deployable_file(cfg, f)
        if src is None:
            files.append({"file": f["file"], "statements": 1, "passed": 0, "ok": False, "results": [
                {"n": 1, "kind": "file", "action": "skip", "ok": False,
                 "error": "Not converted - nothing to deploy (see the convert results)"}]})
            continue
        hand_fixed = bool(cfg.overrides_dir) and (cfg.overrides_dir / f["file"]).is_file()
        if f["file"] in fresh and not hand_fixed:
            src = fresh[f["file"]]
        sql, renamed = map_schemas_counted(src.read_text(encoding="utf-8-sig"), smap)
        results = []
        for i, stmt in enumerate(split_statements(sql), 1):
            kind = statement_kind(stmt)
            action = "execute" if kind in ("ddl", "other") or (kind == "dml" and execute_dml) else "explain"
            try:
                if action == "explain":
                    res = wh.run(f"EXPLAIN {stmt}", cfg.catalog, cfg.schema)
                    plan = str(res.rows[0][0]) if res.rows and res.rows[0] else ""
                    if plan.startswith("Error occurred during query planning") or "AnalysisException" in plan:
                        detail = plan.removeprefix("Error occurred during query planning:")
                        raise SqlError(" ".join(detail.split()) or plan)
                else:
                    wh.run(or_replace(stmt) if recreate and kind == "ddl" else stmt, cfg.catalog, cfg.schema)
                results.append({"n": i, "kind": kind, "action": action, "ok": True})
            except SqlError as e:
                if action == "execute" and _ALREADY_EXISTS.search(str(e)):
                    results.append({"n": i, "kind": kind, "action": "exists", "ok": True,
                                    "note": "already existed - kept (use --recreate to rebuild)"})
                    continue
                results.append({"n": i, "kind": kind, "action": action, "ok": False, "error": _first_line(str(e)),
                                "statement": stmt[:300]})
        passed = sum(r["ok"] for r in results)
        files.append({"file": f["file"], "statements": len(results), "passed": passed,
                      "ok": passed == len(results), "results": results, "renamed": renamed,
                      "rebuilt": f["file"] in fresh and not hand_fixed})

    summary = {
        "target": cfg.target_schema,
        "warehouse_id": wh.warehouse_id,
        "files": len(files),
        "files_ok": sum(f["ok"] for f in files),
        "statements": sum(f["statements"] for f in files),
        "statements_ok": sum(f["passed"] for f in files),
        "kept_existing": sum(1 for f in files for r in f["results"] if r["action"] == "exists"),
        "left_out": len(left_out),
    }
    auto_fixed = {"target": cfg.target_schema, "schema_map": smap, "scripts_rebuilt": rebuilt,
                  "renamed": {f["file"]: f["renamed"] for f in files if f.get("renamed")}}
    result = {"summary": summary, "files": files, "auto_fixed": auto_fixed}
    save_step(cfg, "deploy", result)
    return result
