"""Warehouse pipelines (Microsoft Fabric / Data Factory) read into a plain list of steps, and written as Snowflake tasks.

A Fabric pipeline is a JSON file: a list of activities, each with the activities it waits for. This file turns each
pipeline into the same neutral shape - steps, what each step does, what it waits for - and then writes a Snowflake
task graph from it: one task per step, `AFTER` its predecessors, the first one on the pipeline's schedule.

What is converted and what is listed for manual work:
  Script (SQL)                -> a task that runs the SQL, translated to Snowflake
  Stored procedure            -> a task that CALLs the procedure (the procedure itself is moved by hand)
  Copy, Notebook, Dataflow, ExecutePipeline, If / ForEach / Until / Switch, anything else
                              -> a placeholder task marked FIXME and an error finding, so nothing is lost silently
  Wait                        -> noted; Snowflake tasks have their own timing

The tasks are created suspended: nothing runs until the schedule is switched on (the last lines of the file).
The reader follows the pipeline JSON Fabric exports; check it against a real export before relying on it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .rules import ERROR, INFO, WARNING, Finding

SQL, CALL, MANUAL, WAIT, COPY, NOTEBOOK = "sql", "call", "manual", "wait", "copy", "notebook"

KINDS = {
    "script": SQL, "sqlserverstoredprocedure": CALL, "wait": WAIT,
    "copy": COPY, "tridentnotebook": NOTEBOOK, "notebook": NOTEBOOK, "refreshdataflow": MANUAL, "dataflow": MANUAL,
    "executepipeline": MANUAL, "ifcondition": MANUAL, "foreach": MANUAL, "until": MANUAL, "switch": MANUAL,
}
MANUAL_WHY = {
    "copy": "a Copy activity: load the data with COPY INTO from a stage, or use the data copy of WishBridge",
    "tridentnotebook": "a Fabric notebook (PySpark): rewrite it by hand, for example as a Snowpark procedure",
    "notebook": "a notebook (PySpark): rewrite it by hand, for example as a Snowpark procedure",
    "refreshdataflow": "a dataflow: rebuild its transformations as SQL",
    "dataflow": "a dataflow: rebuild its transformations as SQL",
    "executepipeline": "it starts another pipeline: convert that one and call its first task",
    "ifcondition": "a condition (If): Snowflake tasks have no branches; use a stored procedure with the logic",
    "foreach": "a loop (ForEach): use a stored procedure with a cursor or a set-based statement",
    "until": "a loop (Until): use a stored procedure",
    "switch": "a Switch: use a stored procedure with the logic",
}


@dataclass
class Step:
    name: str
    activity_type: str
    kind: str
    waits_for: list[str] = field(default_factory=list)
    sql: list[str] = field(default_factory=list)  # kind sql: the statements
    procedure: str = ""  # kind call: the stored procedure name
    arguments: list[str] = field(default_factory=list)
    note: str = ""
    copy: dict = field(default_factory=dict)  # kind copy: what is read and where it goes (see _copy_spec)
    notebook: str = ""  # kind notebook: the name the pipeline gives it, when it gives one


@dataclass
class Pipeline:
    name: str
    steps: list[Step]


class PipelineError(Exception):
    pass


def parse(text: str, name: str) -> Pipeline | None:
    """The pipeline in a JSON file, or None when the file is not a pipeline (some other JSON)."""
    try:
        doc = json.loads(text)
    except ValueError:
        return None
    props = doc.get("properties", doc) if isinstance(doc, dict) else None
    acts = props.get("activities") if isinstance(props, dict) else None
    if not isinstance(acts, list):
        return None
    steps = []
    for a in acts:
        if not isinstance(a, dict) or not a.get("name"):
            continue
        atype = str(a.get("type") or "")
        kind = KINDS.get(atype.lower(), MANUAL)
        tp = a.get("typeProperties") or {}
        waits = [str(d.get("activity")) for d in a.get("dependsOn") or [] if isinstance(d, dict) and d.get("activity")]
        step = Step(name=str(a["name"]), activity_type=atype, kind=kind, waits_for=waits)
        conds = {c for d in a.get("dependsOn") or [] if isinstance(d, dict) for c in d.get("dependencyConditions") or []}
        if conds - {"Succeeded"}:
            step.note = f"it also runs when the step before {', '.join(sorted(conds - {'Succeeded'}))}: tasks only follow a success"
        if kind == SQL:
            step.sql = [str(s.get("text", "")).strip() for s in tp.get("scripts") or [] if str(s.get("text", "")).strip()]
        elif kind == CALL:
            step.procedure = str(tp.get("storedProcedureName") or "").strip()
            params = tp.get("storedProcedureParameters") or {}
            step.arguments = [_literal(p.get("value") if isinstance(p, dict) else p, p.get("type") if isinstance(p, dict) else "")
                              for p in params.values()]
        elif kind == WAIT:
            step.note = f"waits {tp.get('waitTimeInSeconds', '?')} seconds"
        elif kind == COPY:
            step.copy = _copy_spec(tp)
            if not (step.copy.get("sink_table") and (step.copy.get("query") or step.copy.get("source_table") or step.copy.get("path"))):
                step.kind = MANUAL  # not enough in the file to write the statement
        elif kind == NOTEBOOK:
            step.notebook = str(tp.get("notebookName") or (tp.get("notebook") or {}).get("referenceName") or "")
        steps.append(step)
    return Pipeline(name=name, steps=steps)


def _dataset(side: dict) -> dict:
    """The table (schema, table) or the file (folder, file, format) a Copy activity side points at."""
    ds = (side.get("datasetSettings") or {})
    tp = ds.get("typeProperties") or {}
    out: dict[str, str] = {}
    schema, table = str(tp.get("schema") or ""), str(tp.get("table") or tp.get("tableName") or "")
    if table and not schema and "." in table:
        schema, table = table.rsplit(".", 1)
    if table:
        out["schema"], out["table"] = schema.strip("[]"), table.strip("[]")
    loc = tp.get("location") or {}
    if loc:
        out["path"] = "/".join(x for x in (str(loc.get("container") or loc.get("bucketName") or ""), str(loc.get("folderPath") or ""), str(loc.get("fileName") or "")) if x)
    kind = (str(ds.get("type") or "") + str(side.get("type") or "")).lower()
    out["format"] = "PARQUET" if "parquet" in kind else "JSON" if "json" in kind else "CSV" if "delimited" in kind or "csv" in kind else ""
    out["header"] = "1" if tp.get("firstRowAsHeader", True) else "0"
    return out


def _copy_spec(tp: dict) -> dict:
    """What a Copy activity moves: from a query, a table or a file, into a table."""
    src, snk = tp.get("source") or {}, tp.get("sink") or {}
    s, k = _dataset(src), _dataset(snk)
    return {"query": str(src.get("sqlReaderQuery") or "").strip(), "source_table": (f"{s['schema']}.{s['table']}" if s.get("schema") else s.get("table", "")),
            "path": s.get("path", ""), "format": s.get("format", ""), "header": s.get("header", "1"),
            "sink_table": (f"{k['schema']}.{k['table']}" if k.get("schema") else k.get("table", ""))}


def _literal(value: Any, kind: Any) -> str:
    if value is None:
        return "NULL"
    if str(kind).lower() in ("int16", "int32", "int64", "decimal", "double", "single", "boolean"):
        return str(value).lower() if str(kind).lower() == "boolean" else str(value)
    return "'" + str(value).replace("'", "''") + "'"


def order(p: Pipeline) -> list[Step]:
    """The steps with every step after the ones it waits for (a loop is an error)."""
    by = {s.name: s for s in p.steps}
    done: list[Step] = []
    seen: set[str] = set()
    visiting: set[str] = set()

    def visit(s: Step) -> None:
        if s.name in seen:
            return
        if s.name in visiting:
            raise PipelineError(f"{p.name}: the steps wait for each other in a circle at '{s.name}'")
        visiting.add(s.name)
        for w in s.waits_for:
            if w in by:
                visit(by[w])
        visiting.discard(s.name)
        seen.add(s.name)
        done.append(s)

    for s in p.steps:
        visit(s)
    return done


_SAFE = re.compile(r"[^A-Za-z0-9_]")


def ident(name: str) -> str:
    out = _SAFE.sub("_", name.strip()).upper()
    return out if out and not out[0].isdigit() else f"_{out}"


def cron_of(schedule: Any) -> tuple[str, str]:
    """(cron, time zone) from project.yml: a cron string, or {cron, timezone}."""
    if isinstance(schedule, dict):
        return str(schedule.get("cron") or "").strip(), str(schedule.get("timezone") or "UTC").strip()
    return str(schedule or "").strip(), "UTC"


def _notebook_for(s: Step, notebooks: dict[str, str]) -> tuple[str, bool] | None:
    """(the procedure of the converted notebook this step runs, whether that was a guess) - by name, or the only one there is."""
    for cand in (s.notebook, s.name):
        if cand and _norm(cand) in notebooks:
            return notebooks[_norm(cand)], False
    if len(notebooks) == 1:
        return next(iter(notebooks.values())), True
    return None


def _copy_body(s: Step, pipeline: str, qual: str, translate: Any) -> tuple[str, str, list[Finding]]:
    """(the task body, why not, findings) for a Copy activity: INSERT ... SELECT from a query or table, or COPY INTO from a stage."""
    c = s.copy
    sink = f"{qual}{c['sink_table'].split('.')[-1]}"
    if c.get("query"):
        sql, f = translate(c["query"])
        if any(x.severity == ERROR for x in f):
            return "", "the Copy query could not be translated", f
        cols = f" ({', '.join(c['columns'])})" if c.get("columns") else ""
        if c.get("same_db") is False and c.get("source_connection"):
            f = f + [Finding("pipeline-copy-source", WARNING, 1, f"the data is read from the connection '{c['source_connection']}', a different database from the target "
                                                                 f"('{c.get('target_connection', '')}'): load that source into the target first (WishBridge data copy) so the query can run there.")]
        return f"  INSERT INTO {sink}{cols}\n  " + sql.strip().rstrip(";").replace("\n", "\n  ") + ";", "", f
    if c.get("source_table"):
        return f"  INSERT INTO {sink} SELECT * FROM {qual}{c['source_table'].split('.')[-1]};", "", \
            [Finding("pipeline-copy", WARNING, 1, "copies a whole table with SELECT *: check that the columns line up and that the target is emptied first if that is wanted.")]
    if c.get("path") and c.get("format"):
        stage = f"{qual}{ident(pipeline)}_STAGE"
        folder = c["path"].split("/", 1)[-1]
        fmt = {"CSV": f"TYPE = CSV SKIP_HEADER = {c.get('header', '1')} FIELD_OPTIONALLY_ENCLOSED_BY = '\"'", "PARQUET": "TYPE = PARQUET", "JSON": "TYPE = JSON"}[c["format"]]
        extra = ", MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE" if c["format"] in ("PARQUET", "JSON") else ""
        return f"  COPY INTO {sink} FROM @{stage}/{folder} FILE_FORMAT = ({fmt}){extra};", "", \
            [Finding("pipeline-copy-stage", WARNING, 1, f"loads files with COPY INTO from the stage {stage}: create that stage on the storage the files are in "
                                                          "(CREATE STAGE ... URL = ... STORAGE_INTEGRATION = ...) before switching the task on.")]
    return "", MANUAL_WHY["copy"], []


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def to_snowflake(p: Pipeline, *, read: str, schedule: Any, schema: str, warehouse: str,
                 translate: Any, notebooks: dict[str, str] | None = None) -> tuple[str, list[Finding], list[dict[str, str]]]:
    """(the Snowflake SQL, the findings, one line per step: what became of it). `translate(sql)` -> (sql, findings)."""
    findings: list[Finding] = []
    lines: list[dict[str, str]] = []
    qual = f"{schema}." if schema else ""
    root = f"{qual}{ident(p.name)}_START"
    wh = f"WAREHOUSE = {warehouse}" if warehouse else "WAREHOUSE = <YOUR_WAREHOUSE>"
    cron, tz = cron_of(schedule)
    if cron:
        when = f"USING CRON {cron} {tz}"
    else:
        when = "60 MINUTE"
        findings.append(Finding("pipeline-schedule", WARNING, 1, f"No schedule was given for {p.name} (project.yml, pipeline_schedules): the tasks use every 60 minutes as a placeholder."))
    out = [f"-- Pipeline {p.name}: one Snowflake task per step. The tasks are created suspended.",
           f"CREATE OR REPLACE TASK {root}\n  {wh}\n  SCHEDULE = '{when}'\nAS\n  SELECT 1;  -- starts the pipeline; the steps follow it\n"]
    try:
        steps = order(p)
    except PipelineError as e:
        return "", [Finding("pipeline-cycle", ERROR, 1, str(e))], []
    names = {s.name: f"{qual}{ident(p.name)}_{ident(s.name)}" for s in steps}
    for s in steps:
        after = ", ".join(names[w] for w in s.waits_for if w in names) or root
        task = names[s.name]
        head = f"CREATE OR REPLACE TASK {task}\n  {wh}\n  AFTER {after}\nAS\n"
        status, why = "converted", ""
        if s.kind == SQL and s.sql:
            body_parts, sql_error = [], False
            for text in s.sql:
                sql, f = translate(text)
                sql_error = sql_error or any(x.severity == ERROR for x in f)
                findings += [Finding(x.rule, x.severity, 1, f"{s.name}: {x.message}", x.fixed) for x in f]
                body_parts.append(sql.strip().rstrip(";"))
            if len(body_parts) == 1:
                body = "  " + body_parts[0].replace("\n", "\n  ") + ";"
            else:
                inner = ";\n".join(body_parts)
                body = f"  EXECUTE IMMEDIATE $$\nBEGIN\n{inner};\nEND;\n$$;"
            if sql_error:
                status, why = "needs review", "part of the SQL could not be translated"
        elif s.kind == CALL and s.procedure:
            proc = s.procedure.replace("[", "").replace("]", "")
            proc = f"{qual}{proc.split('.')[-1]}" if qual else proc  # the procedure moves into the target schema with the tables
            body = f"  CALL {proc}({', '.join(s.arguments)});"
            findings.append(Finding("pipeline-procedure", WARNING, 1, f"{s.name}: calls the procedure {proc}; it must exist in Snowflake (WishBridge converts stored procedures from the code files: check that this one is among them)."))
            status, why = "needs review", f"calls {proc}, which must be deployed too"
        elif s.kind == COPY:
            body, why, fs = _copy_body(s, p.name, qual, translate)
            findings += [Finding(f.rule, f.severity, 1, f"{s.name}: {f.message}", f.fixed) for f in fs]
            if body:
                status = "needs review"
            else:
                reason = why
                body = f"  SELECT 1;  -- FIXME (WishBridge): {reason}"
                findings.append(Finding("pipeline-manual", ERROR, 1, f"{s.name}: {reason}."))
                status = "manual"
        elif s.kind == NOTEBOOK and _notebook_for(s, notebooks or {}):
            proc, assumed = _notebook_for(s, notebooks or {})
            body = f"  CALL {proc}();"
            findings.append(Finding("pipeline-notebook", WARNING, 1, f"{s.name}: runs the converted notebook {proc}"
                                    + (" (the pipeline does not name its notebook: it is the only one in the project, check that it is the right one)" if assumed else "")
                                    + "; only its Spark SQL was converted, check the procedure."))
            status, why = "needs review", f"calls the converted notebook {proc}"
        elif s.kind == WAIT:
            body = "  SELECT 1;  -- Wait activity: nothing to do, tasks follow each other"
            why = s.note
        else:
            reason = MANUAL_WHY.get(s.activity_type.lower(), f"a '{s.activity_type}' activity has no automatic conversion")
            body = f"  SELECT 1;  -- FIXME (WishBridge): {reason}"
            findings.append(Finding("pipeline-manual", ERROR, 1, f"{s.name}: {reason}."))
            status, why = "manual", reason
        if s.note and s.kind != WAIT:
            findings.append(Finding("pipeline-condition", WARNING, 1, f"{s.name}: {s.note}."))
            why = why or s.note
        out.append(f"-- Step: {s.name} ({s.activity_type})\n{head}{body}\n")
        lines.append({"step": s.name, "type": s.activity_type, "result": status, "note": why})
    out.append(f"-- Switch the schedule on when the steps are ready (the root task last):\n-- SELECT SYSTEM$TASK_DEPENDENTS_ENABLE('{root}');\n-- ALTER TASK {root} RESUME;")
    findings.append(Finding("pipeline-preview", INFO, 1, "Read from the Fabric pipeline JSON and written as Snowflake tasks (preview): read them before switching the schedule on."))
    return "\n".join(out) + "\n", findings, lines


def to_script(p: Pipeline, *, schema: str, translate: Any, target: str, label: str) -> tuple[str, list[Finding], list[dict[str, str]]]:
    """For a target without tasks (Microsoft Fabric, BigQuery...): the steps in order as one stored procedure (Fabric) or one script.
    (the SQL, the findings, one line per step). The steps run one after the other, as the precedence constraints say."""
    findings: list[Finding] = []
    lines: list[dict[str, str]] = []
    qual = f"{schema}." if schema else ""
    try:
        steps = order(p)
    except PipelineError as e:
        return "", [Finding("pipeline-cycle", ERROR, 1, str(e))], []
    body: list[str] = []
    for s in steps:
        status, why, text = "converted", "", ""
        if s.kind == SQL and s.sql:
            parts, bad = [], False
            for raw in s.sql:
                sql, f = translate(raw)
                bad = bad or any(x.severity == ERROR for x in f)
                findings += [Finding(x.rule, x.severity, 1, f"{s.name}: {x.message}", x.fixed) for x in f]
                parts.append(sql.strip().rstrip(";") + ";")
            text = "\n".join(parts)
            if bad:
                status, why = "needs review", "part of the SQL could not be translated"
        elif s.kind == COPY:
            text, why, fs = _copy_body(s, p.name, qual, translate)
            findings += [Finding(f.rule, f.severity, 1, f"{s.name}: {f.message}", f.fixed) for f in fs]
            text = text.strip()
            if text:
                status = "needs review"
            else:
                findings.append(Finding("pipeline-manual", ERROR, 1, f"{s.name}: {why}."))
                text, status = f"-- FIXME (WishBridge): {why}", "manual"
        else:
            reason = s.note or MANUAL_WHY.get(s.activity_type.lower(), f"a '{s.activity_type}' step has no automatic conversion")
            findings.append(Finding("pipeline-manual", ERROR, 1, f"{s.name}: {reason}."))
            text, status, why = f"-- FIXME (WishBridge): {reason}", "manual", reason
        if s.note and status != "manual":
            findings.append(Finding("pipeline-condition", WARNING, 1, f"{s.name}: {s.note}."))
            why = why or s.note
        waits = f" (after {', '.join(s.waits_for)})" if s.waits_for else ""
        body.append(f"-- Step: {s.name} ({s.activity_type}){waits}\n{text}")
        lines.append({"step": s.name, "type": s.activity_type, "result": status, "note": why})
    name = f"{qual}run_{ident(p.name)}"
    if target == "fabric":
        inner = "\n\n".join(body).replace("\n", "\n    ")
        out = (f"-- Package {p.name}: its steps in order, as one stored procedure. Run it with: EXEC {name};\n"
               f"-- The steps run one after the other; schedule the call with a Fabric pipeline.\n"
               f"CREATE OR ALTER PROCEDURE {name}\nAS\nBEGIN\n    {inner}\nEND;\n")
    else:
        out = (f"-- Package {p.name}: its steps in order, as one script.\nBEGIN\n" + "\n\n".join(body) + "\nEND;\n")
    findings.append(Finding("pipeline-preview", INFO, 1, f"Read from the SSIS package and written as {label} SQL (preview): read it before running it."))
    return out, findings, lines
