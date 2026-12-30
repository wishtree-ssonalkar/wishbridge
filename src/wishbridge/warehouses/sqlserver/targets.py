"""Where the migrated warehouse goes: Databricks (everything is built for it) or another platform (preview).

For a target other than Databricks, Convert translates the SQL code with sqlglot instead of the LakeBridge converters.
Deploying the code (tables, views, pipeline tasks) and copying the data run on the connection of Settings; running notebooks stays Databricks-only.
SSIS packages (.dtsx) are converted to Snowflake tasks, or a stored procedure/script for the other targets (tasks, simple data flows, order); Informatica and DataStage jobs are listed for manual work.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import ProjectConfig
from .rules import ERROR, INFO, WARNING, Finding
from .staging import SQL_SUFFIXES, read_source, source_files
from .state import save_step


@dataclass(frozen=True)
class Target:
    key: str
    label: str
    dialect: str  # sqlglot's name for it
    status: str   # supported | preview
    note: str


TARGETS: dict[str, Target] = {t.key: t for t in (
    Target("databricks", "Databricks", "databricks", "supported", "Convert, deploy, run, copy the data and compare: all steps."),
    Target("local", "Practice target: a file on this computer (no account)", "sqlite", "test",
           "A practice target: the copy and the comparison run into a small file on this computer, so you can try everything with the sample data. No account needed; nothing leaves the computer."),
    Target("snowflake", "Snowflake", "snowflake", "supported",
           "Convert (SQL, procedures, functions, pipelines as suspended tasks, notebooks' Spark SQL), deploy, copy the data (append, overwrite, upsert, incremental) and compare, through the connection in Settings."),
    Target("bigquery", "Google BigQuery", "bigquery", "preview",
           "Preview: Convert translates the SQL code to BigQuery SQL. Creating tables, copying data and scheduling come next."),
    Target("fabric", "Microsoft Fabric", "fabric", "supported",
           "Convert (tables, views and queries to Fabric T-SQL), deploy, copy the data (append, overwrite, upsert, incremental) and compare, through the connection in Settings. "
           "Simple Snowflake Scripting procedures (variables, IF, SQL statements) are converted to T-SQL procedures; loops, cursors, functions, tasks and pipelines are listed for hand work."),
    Target("redshift", "Amazon Redshift", "redshift", "preview",
           "Preview: Convert translates the SQL code to Redshift SQL. Creating tables, copying data and scheduling come next."),
)}
DEFAULT = "databricks"

# Source system -> the name sqlglot reads it by
READ_DIALECT = {"mssql": "tsql", "synapse": "tsql", "fabric": "fabric", "snowflake": "snowflake", "oracle": "oracle", "teradata": "teradata",
                "redshift": "redshift", "bigquery": "bigquery", "netezza": "postgres", "postgresql": "postgres", "mysql": "mysql"}


class TargetError(Exception):
    pass


def normalise(value: Any) -> str:
    key = str(value or DEFAULT).strip().lower()
    if key not in TARGETS:
        raise TargetError(f"Unknown target '{value}'. Choose one of: {', '.join(TARGETS)}.")
    return key


def is_databricks(cfg: ProjectConfig) -> bool:
    return getattr(cfg, "target", DEFAULT) == DEFAULT


def require_databricks(cfg: ProjectConfig, step: str) -> None:
    """The steps that work only on Databricks say so, instead of running against the wrong platform."""
    if not is_databricks(cfg):
        t = TARGETS[cfg.target]
        raise TargetError(f"{step} is not available for {t.label} yet ({t.status}). Convert works; "
                          f"{step.lower()} will come with the {t.label} connection. Choose Databricks as the target to run it now.")


def _statements(sql: str, read: str) -> list[tuple[str, Any]]:
    """(original text, parsed statement or error message) for each statement of a file."""
    import sqlglot
    from sqlglot.errors import SqlglotError

    try:
        return [("", s) for s in sqlglot.parse(sql, read=read) if s is not None]
    except SqlglotError:
        pass
    # One bad statement should not lose the file: split it and parse each part on its own.
    out: list[tuple[str, Any]] = []
    for part in [p.strip() for p in sql.replace("\r\n", "\n").split(";")]:
        if not part:
            continue
        try:
            parsed = sqlglot.parse_one(part, read=read)
            out.append((part, parsed))
        except SqlglotError as e:
            out.append((part, str(e).splitlines()[0]))
    return out


# Procedures, functions and triggers are programs, not queries: a translator cannot be trusted with them.
_PROGRAM = re.compile(r"^[ \t]*create\s+(?:or\s+(?:alter|replace)\s+)?(?:definer\s*=\s*\S+\s+)?(procedure|proc|function|trigger|package(?:\s+body)?)\b", re.I | re.M)
_PROGRAM_NAMES = {"proc": "procedure"}


def split_programs(sql: str) -> tuple[str, list[tuple[str, str]]]:
    """The plain SQL part of a file and the (kind, text) of each procedure, function or trigger in it."""
    hits = list(_PROGRAM.finditer(sql))
    if not hits:
        return sql, []
    programs = []
    for i, m in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(sql)
        kind = re.sub(r"\s+", " ", m.group(1).lower())
        programs.append((_PROGRAM_NAMES.get(kind, kind), sql[m.start():end].rstrip()))
    return sql[:hits[0].start()], programs


_SYSTEM_SCHEMAS = {"information_schema", "sys", "pg_catalog"}


def _into_schema(node: Any, schema: str) -> None:
    """The tables of the code live in the target's schema (dbo.Orders -> MIGRATION.Orders)."""
    from sqlglot import exp

    for t in node.find_all(exp.Table):
        db = t.args.get("db")
        if db is not None and str(db.name).lower() not in _SYSTEM_SCHEMAS and str(db.name) != schema:
            t.set("db", exp.to_identifier(schema) if schema else None)  # a platform without schemas (SQLite) drops it
            t.set("catalog", None)


def _types_for(node: Any, write: str) -> None:
    """Types the target has no name for: T-SQL BIT is a yes/no value, which Snowflake calls BOOLEAN and BigQuery BOOL;
    a date and time without a time zone (DATETIME2) is a DATETIME in BigQuery, which takes no precision."""
    from sqlglot import exp

    if write not in ("snowflake", "bigquery"):
        return
    T = exp.DataType.Type
    for dt in node.find_all(exp.DataType):
        if dt.this == T.BIT:
            dt.set("this", T.BOOLEAN)
        elif write == "bigquery" and dt.this in (T.DATETIME2, T.SMALLDATETIME, T.DATETIME, T.TIMESTAMP, T.TIMESTAMPNTZ):
            dt.set("this", T.DATETIME)
            dt.set("expressions", None)


# Words T-SQL keeps for itself: a Snowflake column named LINENO or KEY must be written in brackets for Fabric
_TSQL_RESERVED = frozenset("""ADD ALL ALTER AND ANY AS ASC AUTHORIZATION BACKUP BEGIN BETWEEN BREAK BROWSE BULK BY CASCADE CASE CHECK CHECKPOINT CLOSE
CLUSTERED COALESCE COLLATE COLUMN COMMIT COMPUTE CONSTRAINT CONTAINS CONTAINSTABLE CONTINUE CONVERT CREATE CROSS CURRENT CURRENT_DATE
CURRENT_TIME CURRENT_TIMESTAMP CURRENT_USER CURSOR DATABASE DBCC DEALLOCATE DECLARE DEFAULT DELETE DENY DESC DISK DISTINCT DISTRIBUTED
DOUBLE DROP DUMP ELSE END ERRLVL ESCAPE EXCEPT EXEC EXECUTE EXISTS EXIT EXTERNAL FETCH FILE FILLFACTOR FOR FOREIGN FREETEXT FROM FULL
FUNCTION GOTO GRANT GROUP HAVING HOLDLOCK IDENTITY IDENTITYCOL IF IN INDEX INNER INSERT INTERSECT INTO IS JOIN KEY KILL LEFT LIKE
LINENO LOAD MERGE NATIONAL NOCHECK NONCLUSTERED NOT NULL NULLIF OF OFF OFFSETS ON OPEN OPENQUERY OPENROWSET OPENXML OPTION OR ORDER
OUTER OVER PERCENT PIVOT PLAN PRECISION PRIMARY PRINT PROC PROCEDURE PUBLIC RAISERROR READ READTEXT RECONFIGURE REFERENCES REPLICATION
RESTORE RESTRICT RETURN REVERT REVOKE RIGHT ROLLBACK ROWCOUNT ROWGUIDCOL RULE SAVE SCHEMA SELECT SESSION_USER SET SETUSER SHUTDOWN SOME
STATISTICS SYSTEM_USER TABLE TABLESAMPLE TEXTSIZE THEN TO TOP TRAN TRANSACTION TRIGGER TRUNCATE TSEQUAL UNION UNIQUE UNPIVOT UPDATE
UPDATETEXT USE USER VALUES VARYING VIEW WAITFOR WHEN WHERE WHILE WITH WRITETEXT""".split())
_BQ_RESERVED = frozenset("""ALL AND ANY ARRAY AS ASC ASSERT_ROWS_MODIFIED AT BETWEEN BY CASE CAST COLLATE CONTAINS CREATE CROSS CUBE CURRENT DEFAULT
DEFINE DESC DISTINCT ELSE END ENUM ESCAPE EXCEPT EXCLUDE EXISTS EXTRACT FALSE FETCH FOLLOWING FOR FROM FULL GROUP GROUPING GROUPS HASH
HAVING IF IGNORE IN INNER INTERSECT INTERVAL INTO IS JOIN LATERAL LEFT LIKE LIMIT LOOKUP MERGE NATURAL NEW NO NOT NULL NULLS OF ON OR
ORDER OUTER OVER PARTITION PRECEDING PROTO QUALIFY RANGE RECURSIVE RESPECT RIGHT ROLLUP ROWS SELECT SET SOME STRUCT TABLESAMPLE THEN
TO TREAT TRUE UNBOUNDED UNION UNNEST USING WHEN WHERE WINDOW WITH WITHIN""".split())
_DATE_FORMATS = {"YYYY-MM-DD": ("VARCHAR(10)", 23), "YYYY-MM-DD HH24:MI:SS": ("VARCHAR(19)", 120), "YYYYMMDD": ("VARCHAR(8)", 112)}
_NO_FABRIC_TYPE = ("VARIANT", "OBJECT", "ARRAY", "JSON", "MAP", "STRUCT")


def _fabric_fixes(node: Any) -> list[tuple[str, str]]:
    """What Microsoft Fabric's SQL does not take as it comes out of the translator: [(severity, text)] of what was changed.
    Fabric does not enforce keys, has no OR REPLACE for tables, takes no DEFAULT and has no semi-structured type."""
    from sqlglot import exp

    notes: list[tuple[str, str]] = []
    for ident in node.find_all(exp.Identifier):
        if not ident.args.get("quoted") and ident.name.upper() in _TSQL_RESERVED and not isinstance(ident.parent, (exp.Func, exp.Anonymous)):
            ident.set("quoted", True)
    # TO_VARCHAR(x, 'YYYY-MM-DD'): the translator drops the format, which changes the result; the common ones become CONVERT
    import sqlglot

    for tc in list(node.find_all(exp.ToChar)):
        fmt = tc.args.get("format")
        key = str(fmt.this).upper() if fmt is not None and getattr(fmt, "is_string", False) else ""
        if key in _DATE_FORMATS:
            size, style = _DATE_FORMATS[key]
            tc.replace(sqlglot.parse_one(f"CONVERT({size}, {tc.this.sql(dialect='tsql')}, {style})", read="tsql"))
    if not isinstance(node, exp.Create) or str(node.args.get("kind") or "").upper() != "TABLE":
        return notes
    if node.args.get("replace"):
        node.set("replace", False)
        notes.append(("info", "CREATE OR REPLACE TABLE became CREATE TABLE (Fabric has no OR REPLACE for tables): tick 'rebuild objects that already exist' in Deploy to start again from empty."))
    if node.args.get("exists"):
        node.set("exists", False)
        notes.append(("info", "CREATE TABLE IF NOT EXISTS became CREATE TABLE: Deploy keeps a table that already exists."))
    schema = node.this
    keys = 0
    for cc in list(node.find_all(exp.ColumnConstraint)):
        if isinstance(cc.args.get("kind"), (exp.PrimaryKeyColumnConstraint, exp.UniqueColumnConstraint)):
            cc.pop()
            keys += 1
    for item in list(schema.expressions if isinstance(schema, exp.Schema) else []):
        if isinstance(item, (exp.PrimaryKey, exp.UniqueColumnConstraint, exp.Constraint)):
            item.pop()
            keys += 1
    if keys:
        notes.append(("info", f"{keys} primary/unique key(s) left out: Fabric does not enforce keys (it only takes them as NOT ENFORCED hints)."))
    defaults = 0
    for d in list(node.find_all(exp.DefaultColumnConstraint)):
        (d.parent if isinstance(d.parent, exp.ColumnConstraint) else d).pop()
        defaults += 1
    if defaults:
        notes.append(("warning", f"{defaults} column default(s) left out: Fabric does not accept DEFAULT in CREATE TABLE. Give the value when loading the data."))
    for dt in node.find_all(exp.DataType):
        if dt.this.name in _NO_FABRIC_TYPE:
            dt.replace(exp.DataType.build("VARCHAR(MAX)"))
            notes.append(("warning", f"A {dt.this.name} column became VARCHAR(MAX): Fabric has no semi-structured type (the JSON text is kept as text)."))
    return notes


def _bigquery_fixes(node: Any) -> list[tuple[str, str]]:
    """What BigQuery's SQL does not take as it comes out of the translator: a NULL constraint, inline keys, words it keeps for itself."""
    from sqlglot import exp

    notes: list[tuple[str, str]] = []
    for ident in node.find_all(exp.Identifier):
        if not ident.args.get("quoted") and ident.name.upper() in _BQ_RESERVED and not isinstance(ident.parent, (exp.Func, exp.Anonymous)):
            ident.set("quoted", True)
    if not isinstance(node, exp.Create) or str(node.args.get("kind") or "").upper() != "TABLE":
        return notes
    for cc in list(node.find_all(exp.ColumnConstraint)):
        kind = cc.args.get("kind")
        if isinstance(kind, exp.NotNullColumnConstraint) and kind.args.get("allow_null"):  # an explicit NULL: columns are nullable already
            cc.pop()
    keys = 0
    for cc in list(node.find_all(exp.ColumnConstraint)):
        if isinstance(cc.args.get("kind"), (exp.PrimaryKeyColumnConstraint, exp.UniqueColumnConstraint)):
            cc.pop()
            keys += 1
    schema = node.this
    for item in list(schema.expressions if isinstance(schema, exp.Schema) else []):
        if isinstance(item, (exp.PrimaryKey, exp.UniqueColumnConstraint, exp.Constraint)):
            item.pop()
            keys += 1
    if keys:
        notes.append(("info", f"{keys} primary/unique key(s) left out: BigQuery does not enforce keys."))
    return notes


def translate(sql: str, read: str, write: str, target_label: str = "the target", schema: str = "") -> tuple[str, list[Finding]]:
    """The SQL in the target's dialect, with a finding for each statement that could not be translated or is only a guess.
    `schema` is the target's schema: tables named with another schema are moved into it."""
    import sqlglot
    from sqlglot import exp

    findings: list[Finding] = []
    pieces: list[str] = []
    sql, programs = split_programs(sql)
    for i, (original, item) in enumerate(_statements(sql, read), 1):
        if isinstance(item, str):  # could not be parsed: keep the original, marked
            findings.append(Finding("target-parse", ERROR, 1, f"Statement {i} could not be read as {read} SQL and was left as a comment: {item}"))
            pieces.append("-- FIXME (WishBridge): translate this statement by hand\n" + "\n".join("-- " + l for l in original.splitlines()))
            continue
        if isinstance(item, exp.Command):
            if write == "fabric":  # a Snowflake-only statement (task, stream, pipe, stage...): Fabric would refuse it, so it is for hand work
                findings.append(Finding("target-command", ERROR, 1, f"Statement {i} ({' '.join(item.sql(dialect=read).split()[:4])}...) has no equivalent in "
                                        f"{target_label} SQL: it was left as a comment. Rebuild it there by hand (a Fabric pipeline can replace a task)."))
                pieces.append("-- FIXME (WishBridge): rebuild this statement for Microsoft Fabric by hand\n" + "\n".join("-- " + l for l in (original or item.sql(dialect=read)).splitlines()))
                continue
            findings.append(Finding("target-command", WARNING, 1, f"Statement {i} ({item.name}) is passed through unchanged: check it on the target."))
        if schema or write == "sqlite":
            _into_schema(item, schema)
        try:
            _types_for(item, write)
            if write == "bigquery":
                for sev, text in _bigquery_fixes(item):
                    findings.append(Finding("target-bigquery", INFO if sev == "info" else WARNING, 1, text))
            if write == "fabric":
                for sev, text in _fabric_fixes(item):
                    findings.append(Finding("target-fabric", INFO if sev == "info" else WARNING, 1, text))
                from sqlglot.errors import ErrorLevel

                pieces.append(item.sql(dialect=write, pretty=True, unsupported_level=ErrorLevel.RAISE) + ";")  # a dropped argument changes the result: hand work
            else:
                pieces.append(item.sql(dialect=write, pretty=True) + ";")
        except sqlglot.errors.SqlglotError as e:
            findings.append(Finding("target-generate", ERROR, 1, f"Statement {i} cannot be written as {write} SQL: {str(e).splitlines()[0]}"))
            pieces.append("-- FIXME (WishBridge): translate this statement by hand\n-- " + (original or item.sql(dialect=read)).replace("\n", "\n-- "))
    for kind, text in programs:
        reason = ""
        if kind in ("procedure", "function") and write == "snowflake":
            from . import programs as _programs

            def one(stmt: str) -> str:
                node = sqlglot.parse_one(stmt, read=read)
                if schema or write == "sqlite":
                    _into_schema(node, schema)
                _types_for(node, write)
                return node.sql(dialect=write, pretty=True)
            try:
                converted, notes = _programs.convert(text, read, write, schema, one)
                pieces.append(converted.rstrip())
                findings.append(Finding("target-program-converted", WARNING, 1, f"The {kind} was converted to Snowflake Scripting by WishBridge: "
                                        "read it and test it before you rely on it." + ("".join(" " + n + "." for n in notes))))
                continue
            except _programs.Unsupported as e:
                reason = f" Not converted automatically: {e}."
            except sqlglot.errors.SqlglotError as e:
                reason = f" Not converted automatically: {str(e).splitlines()[0][:100]}."
        if kind == "procedure" and write == "fabric" and read == "snowflake":
            from . import scripting_to_tsql as _sc

            def one_stmt(stmt: str) -> str:
                out, fs = translate(stmt, "snowflake", "fabric", target_label, "")  # tables get the schema below
                if any(f.severity == ERROR for f in fs):
                    raise _sc.Unsupported(fs[0].message[:100])
                return out
            try:
                converted, notes = _sc.convert(text, schema, lambda stmt: _into_fabric_schema(one_stmt(stmt), schema))
                pieces.append(converted)
                findings.append(Finding("target-program-converted", WARNING, 1, "The procedure was converted from Snowflake Scripting to a T-SQL "
                                        "procedure by WishBridge: read it and test it before you rely on it." + "".join(" " + n + "." for n in notes)))
                continue
            except _sc.Unsupported as e:
                reason = f" Not converted automatically: {e}."
        findings.append(Finding("target-program", ERROR, 1, f"A {kind} is program code, not a query: it was left as a comment.{reason} "
                                f"Rewrite it for {target_label} (stored procedure, function or task) by hand."))
        pieces.append(f"-- FIXME (WishBridge): rewrite this {kind} for {target_label} by hand\n" + "\n".join("-- " + l for l in text.splitlines()))
    return "\n\n".join(pieces).strip() + "\n", findings


def _into_fabric_schema(sql: str, schema: str) -> str:
    """The tables inside a converted procedure live in the target schema, like the rest of the project."""
    if not schema:
        return sql
    import sqlglot

    try:
        out = []
        for node in sqlglot.parse(sql, read="tsql"):
            if node is not None:
                _into_schema(node, schema)
                out.append(node.sql(dialect="tsql", pretty=True))
        return ";\n".join(out)
    except sqlglot.errors.SqlglotError:
        return sql


def status_of(findings: list[Finding]) -> str:
    if any(f.severity == ERROR for f in findings):
        return "needs-fix"
    return "review" if any(f.severity == WARNING for f in findings) else "ready"


def _schema_of(cfg: ProjectConfig) -> str:
    return str((getattr(cfg, "target_connection", None) or {}).get("schema") or (getattr(cfg, "target_connection", None) or {}).get("dataset") or "")


def _schedules(cfg: ProjectConfig) -> dict[str, Any]:
    """project.yml `pipeline_schedules:` - pipeline name -> cron string, or {cron, timezone}."""
    import yaml

    try:
        raw = yaml.safe_load(cfg.path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return {str(k): v for k, v in (raw.get("pipeline_schedules") or {}).items()}


def _convert_pipeline(cfg, rel, src, entry, final_dir, read, target, notebooks=None):
    """A Fabric pipeline file -> Snowflake tasks. None when the JSON file is not a pipeline."""
    from . import pipelines

    p = pipelines.parse(read_source(src), rel.stem)
    if p is None:
        return None
    entry["kind"] = "pipeline"
    if cfg.target != "snowflake":
        entry["converter"] = "WishBridge pipeline reader"
        return [Finding("target-pipeline", ERROR, 1, f"Pipelines are converted to Snowflake tasks for now; for {target.label} rebuild "
                        f"the {len(p.steps)} step(s) by hand.")]
    conn = dict(getattr(cfg, "target_connection", None) or {})
    text, findings, lines = pipelines.to_snowflake(
        p, read=read, schedule=_schedules(cfg).get(p.name) or _schedules(cfg).get(rel.name), schema=conn.get("schema", ""),
        warehouse=conn.get("warehouse", ""), translate=lambda sql: translate(sql, read, target.dialect, target.label, conn.get("schema", "")),
        notebooks=notebooks)
    entry["converter"] = "WishBridge pipeline reader to Snowflake tasks"
    entry["steps"] = lines
    if text:
        dest = final_dir / "pipelines" / f"{p.name}.sql"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        entry["final"] = entry["converted"] = str(dest)
    return findings


def _convert_ssis(cfg, rel, src, entry, final_dir, read, target):
    """An SSIS package (.dtsx) -> Snowflake tasks, or one stored procedure / script for a target without tasks."""
    from . import etl_ssis, pipelines

    def other_package(name: str) -> str | None:
        for cand in (src.parent / name, cfg.input_dir / name):
            if cand.is_file():
                return read_source(cand)
        return None

    p = etl_ssis.parse(read_source(src), rel.stem, other_package)
    entry["kind"] = "package"
    if p is None:
        entry["converter"] = "WishBridge SSIS reader"
        return [Finding("target-etl", ERROR, 1, "This .dtsx file could not be read as an SSIS package: rebuild it by hand.")]
    if not p.steps:
        entry["converter"] = "WishBridge SSIS reader"
        return [Finding("target-etl", INFO, 1, "The package has no tasks.")]
    conn = dict(getattr(cfg, "target_connection", None) or {})
    schema = conn.get("schema", "")
    tr = lambda sql: translate(sql, read, target.dialect, target.label, schema)  # noqa: E731
    if cfg.target == "snowflake":
        text, findings, lines = pipelines.to_snowflake(
            p, read=read, schedule=_schedules(cfg).get(p.name) or _schedules(cfg).get(rel.name), schema=schema,
            warehouse=conn.get("warehouse", ""), translate=tr)
        entry["converter"] = "WishBridge SSIS reader to Snowflake tasks"
    else:
        text, findings, lines = pipelines.to_script(p, schema=schema, translate=tr, target=cfg.target, label=target.label)
        entry["converter"] = f"WishBridge SSIS reader to {target.label} SQL"
    findings.append(Finding("target-etl-scope", INFO, 1, "Converted from the package: Execute SQL tasks, simple data flows (one source, one destination, "
                            "Derived Columns that are plain expressions) and the order of the tasks. Script tasks, lookups, aggregates, loops, "
                            "connections, parameters and variables are not converted: those steps are marked FIXME."))
    entry["steps"] = lines
    if text:
        dest = final_dir / "packages" / f"{p.name}.sql"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        entry["final"] = entry["converted"] = str(dest)
    return findings


def split_script(text: str) -> list[str]:
    """The statements of a converted file. A `$$ ... $$` block (a task or procedure body) stays in one piece;
    lines that are only comments are dropped (a FIXME comment is something to do by hand, not a statement)."""
    out: list[str] = []
    cur: list[str] = []
    in_block = in_proc = False
    for line in text.splitlines():
        if not in_block and not cur and (not line.strip() or line.strip().startswith("--")):
            continue
        cur.append(line)
        if line.count("$$") % 2:
            in_block = not in_block
        if len(cur) == 1 and re.match(r"\s*CREATE\s+(OR\s+ALTER\s+)?PROC", line, re.I):  # a T-SQL procedure runs to its END; at the left edge
            in_proc = True
        if in_proc:
            if re.match(r"END;?\s*$", line):
                in_proc = False
                out.append("\n".join(cur).strip())
                cur = []
            continue
        if not in_block and re.sub(r"\s+--[^'\"]*$", "", line).rstrip().endswith(";"):  # a trailing comment does not hide the end of a statement
            out.append("\n".join(cur).strip())
            cur = []
    if "\n".join(cur).strip():
        out.append("\n".join(cur).strip())
    return [s for s in out if any(l.strip() and not l.strip().startswith("--") for l in s.splitlines())]


def _head(stmt: str) -> str:
    """The statement without the comments in front of it (the translator puts a file's first comment in front of its first statement)."""
    s = stmt.lstrip()
    while True:
        m = re.match(r"(/\*.*?\*/|--[^\n]*)\s*", s, re.S)
        if not m:
            return s
        s = s[m.end():]


def _kind(stmt: str) -> str:
    stmt = _head(stmt)
    w = stmt.lstrip().split(None, 1)[0].upper() if stmt.strip() else ""
    return "ddl" if w in ("CREATE", "ALTER", "DROP", "USE", "COMMENT", "GRANT") else "dml"


def _verify(cfg: ProjectConfig, conn: Any, schema: str) -> dict[str, Any] | None:
    """Look in the target after the deploy: what is there, and that every pipeline task is suspended (nothing runs by itself).
    Snowflake only (it has the tasks); a failed look is a note, not a failed deploy."""
    if cfg.target == "fabric" and schema:
        try:
            rows = conn.fetch("SELECT TABLE_NAME, TABLE_TYPE FROM INFORMATION_SCHEMA.TABLES "
                              f"WHERE UPPER(TABLE_SCHEMA) = UPPER('{schema}') ORDER BY TABLE_TYPE, TABLE_NAME")
            routines = conn.fetch("SELECT ROUTINE_NAME, ROUTINE_TYPE FROM INFORMATION_SCHEMA.ROUTINES "
                                  f"WHERE UPPER(ROUTINE_SCHEMA) = UPPER('{schema}') ORDER BY 1")
        except Exception as e:  # noqa: BLE001
            return {"file": "Check in Microsoft Fabric", "statements": 1, "passed": 0, "ok": False,
                    "results": [{"n": 1, "kind": "check", "action": "verify", "ok": False, "error": " ".join(str(e).split())[:250]}]}
        found = [{"n": i, "kind": "check", "action": "verify", "ok": True, "note": f"{'view' if 'VIEW' in str(t).upper() else 'table'} {n} exists"}
                 for i, (n, t) in enumerate(rows, 1)]
        found += [{"n": len(found) + i, "kind": "check", "action": "verify", "ok": True, "note": f"{str(t).lower()} {n} exists"} for i, (n, t) in enumerate(routines, 1)]
        return {"file": "Check in Microsoft Fabric", "statements": len(found), "passed": len(found), "ok": True, "results": found}
    if cfg.target != "snowflake" or not schema:
        return None
    results: list[dict[str, Any]] = []

    def names(show: str, cols: str) -> list[tuple]:
        """The columns of a SHOW command by their names (the order of its columns differs between commands and versions)."""
        want = [c.strip().strip('"').lower() for c in cols.split(",")]
        conn.connect()
        cur = conn.conn.cursor()
        cur.execute(show)
        have = [d[0].lower() for d in cur.description]
        return [tuple(r[have.index(w)] for w in want) for r in cur.fetchall()]

    try:
        tables = names(f"SHOW TABLES IN SCHEMA {schema}", '"name"')
        procs = names(f"SHOW PROCEDURES IN SCHEMA {schema}", '"name"')
        funcs = names(f"SHOW USER FUNCTIONS IN SCHEMA {schema}", '"name"')
        tasks = names(f"SHOW TASKS IN SCHEMA {schema}", '"name", "state"')
    except Exception as e:  # noqa: BLE001
        return {"file": "Check in Snowflake", "statements": 1, "passed": 0, "ok": False,
                "results": [{"n": 1, "kind": "check", "action": "verify", "ok": False, "error": " ".join(str(e).split())[:250]}]}
    n = 0
    for label, rows in (("table", tables), ("procedure", procs), ("function", funcs)):
        for r in rows:
            n += 1
            results.append({"n": n, "kind": "check", "action": "verify", "ok": True, "note": f"{label} {r[0]} exists"})
    for name, state in tasks:
        n += 1
        ok = str(state).lower() == "suspended"
        results.append({"n": n, "kind": "check", "action": "verify", "ok": ok, "note": f"task {name}: {state}",
                        **({} if ok else {"error": f"task {name} is {state}: it will run by itself"})})
    passed = sum(r["ok"] for r in results)
    return {"file": "Check in Snowflake", "statements": len(results), "passed": passed, "ok": passed == len(results), "results": results}


def run_deploy_target(cfg: ProjectConfig, execute_dml: bool = False, recreate: bool = False) -> dict[str, Any]:
    """Deploy step for a target other than Databricks: run the converted code on the connection of Settings.
    Tables, views and pipeline tasks are created (tasks stay suspended); a statement that changes data runs only
    when asked; a file that was only listed for hand work is shown as such."""
    from . import target_connections as tc
    from .state import load_state

    convert = load_state(cfg).get("convert")
    if not convert:
        raise ValueError("Nothing to deploy - run Convert first.")
    schema = _schema_of(cfg)
    files: list[dict[str, Any]] = []
    try:
        conn = tc.connector_for(cfg)
        conn.connect()
        conn.ensure_schema()
    except tc.ConnectionProblem as e:
        raise ValueError(str(e)) from e
    try:
        for f in convert["files"]:
            src = None
            if cfg.overrides_dir and (cfg.overrides_dir / f["file"]).is_file():
                src = cfg.overrides_dir / f["file"]
            elif f.get("final") and Path(f["final"]).is_file():
                src = Path(f["final"])
            if src is None:
                files.append({"file": f["file"], "statements": 1, "passed": 0, "ok": False, "results": [
                    {"n": 1, "kind": "file", "action": "skip", "ok": False, "error": "Not converted - rebuild it by hand (see the convert results)"}]})
                continue
            results = []
            for i, stmt in enumerate(split_script(src.read_text(encoding="utf-8-sig")), 1):
                stmt = _head(stmt)
                kind = _kind(stmt)
                if kind == "dml" and not execute_dml:
                    results.append({"n": i, "kind": kind, "action": "skip", "ok": True, "note": "changes or reads data: runs when the data is loaded"})
                    continue
                run = stmt
                drop_first = ""
                if recreate and kind == "ddl" and re.match(r"\s*CREATE\s+(?:TABLE|VIEW)\b", stmt, re.I):
                    if cfg.target == "fabric":  # no OR REPLACE for a table: drop it, then create it
                        m = re.match(r"\s*CREATE\s+(TABLE|VIEW)\s+([\w.\[\]\"]+)", stmt, re.I)
                        drop_first = f"DROP {m.group(1).upper()} IF EXISTS {m.group(2)}" if m else ""
                    else:
                        run = re.sub(r"^(\s*)CREATE\s+", r"\1CREATE OR REPLACE ", stmt, count=1, flags=re.I)
                try:
                    if drop_first:
                        conn.execute(drop_first)
                    conn.execute(run.rstrip().rstrip(";"))
                    results.append({"n": i, "kind": kind, "action": "execute", "ok": True})
                except Exception as e:  # noqa: BLE001
                    msg = " ".join(str(e).split())[:300]
                    if re.search(r"already exists|already an object", msg, re.I):
                        results.append({"n": i, "kind": kind, "action": "exists", "ok": True, "note": "already existed - kept (use recreate to rebuild)"})
                    else:
                        results.append({"n": i, "kind": kind, "action": "execute", "ok": False, "error": msg, "statement": stmt[:300]})
            passed = sum(r["ok"] for r in results)
            files.append({"file": f["file"], "statements": len(results), "passed": passed, "ok": passed == len(results), "results": results})
        check = _verify(cfg, conn, schema)
        if check:
            files.append(check)
    finally:
        conn.close()
    summary = {"target": schema or cfg.target, "warehouse_id": "", "files": len(files), "files_ok": sum(f["ok"] for f in files),
               "statements": sum(f["statements"] for f in files), "statements_ok": sum(f["passed"] for f in files),
               "kept_existing": sum(1 for f in files for r in f["results"] if r["action"] == "exists"), "left_out": 0}
    result = {"summary": summary, "files": files, "auto_fixed": {"target": schema, "schema_map": {}, "scripts_rebuilt": {}, "renamed": {}}}
    save_step(cfg, "deploy", result)
    return result


_PYSPARK = re.compile(r"^\s*(import pyspark|from pyspark|%%pyspark)|\bspark\s*\.\s*(sql|read|table|createDataFrame)\b|\.saveAsTable\(|\bdf\s*=\s*spark|^\s*(def |import |from \w+ import )", re.M)
_SPARKSQL = re.compile(r"\bUSING\s+(DELTA|PARQUET|CSV|ORC)\b|\bLATERAL\s+VIEW\b|\bTBLPROPERTIES\b|\bPARTITIONED\s+BY\s*\(|^\s*(OPTIMIZE|VACUUM)\s|\bspark_catalog\b|\bCREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+\w+\.\w+\s*\([^)]*\)\s*USING", re.I | re.M)


def detect_language(text: str, expected: str) -> str:
    """What a .sql file really holds when it is not the expected SQL: "pyspark" (Python code), "sparksql" (Spark SQL, as in a
    Lakehouse notebook cell saved as .sql), or "" (looks right). Only Fabric/Synapse code is checked: both run Spark next to T-SQL."""
    if expected not in ("fabric", "tsql", "synapse"):
        return ""
    if _PYSPARK.search(text):
        return "pyspark"
    if _SPARKSQL.search(text):
        return "sparksql"
    return ""


def _convert_notebooks(cfg: ProjectConfig, target, final_dir: Path) -> dict[str, Any]:
    """Convert the Fabric notebooks first (a pipeline step may run one): {procedures: name -> procedure, files, findings}."""
    from . import notebooks as nb

    out: dict[str, Any] = {"procedures": {}, "files": {}, "findings": {}}
    if cfg.source.key != "fabric":
        return out
    schema = _schema_of(cfg)
    for rel in source_files(cfg):
        if rel.suffix.lower() not in nb.NOTEBOOK_SUFFIXES:
            continue
        key = rel.as_posix()
        if cfg.target != "snowflake":
            out["findings"][key] = [Finding("target-notebook", ERROR, 1, f"Notebooks are converted to Snowflake procedures for now; for {target.label} rewrite it by hand.")]
            continue
        try:
            text, proc, notes = nb.convert(read_source(cfg.input_dir / rel), rel.stem, rel.suffix.lower(), schema,
                                           lambda sql: translate(sql, "spark", target.dialect, target.label, schema))
        except nb.Unsupported as e:
            out["findings"][key] = [Finding("target-notebook", ERROR, 1, f"This notebook was not converted: {e}.")]
            continue
        except Exception as e:  # noqa: BLE001 - a notebook that cannot be read is a finding, not a crash
            out["findings"][key] = [Finding("target-notebook", ERROR, 1, f"This notebook was not converted: {str(e).splitlines()[0][:200]}.")]
            continue
        dest = final_dir / "notebooks" / f"{rel.stem}.sql"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        out["files"][key] = str(dest)
        out["procedures"][re.sub(r"[^a-z0-9]", "", rel.stem.lower())] = proc
        out["findings"][key] = [Finding("target-notebook-converted", WARNING, 1, "Only the Spark SQL of the notebook was converted, into the procedure "
                                        f"{proc}: read it before you run it.")] + [Finding("target-notebook-note", WARNING, 1, n) for n in notes]
    return out


def run_convert(cfg: ProjectConfig, use_ai: bool | None = None) -> dict[str, Any]:
    """Convert step for a target other than Databricks: translate the SQL files, list everything else for manual work."""
    target = TARGETS[cfg.target]
    read = READ_DIALECT.get(cfg.source.key)
    final_dir = cfg.output_dir / "final"
    if final_dir.exists():
        shutil.rmtree(final_dir)
    files: list[dict[str, Any]] = []
    notebooks = _convert_notebooks(cfg, target, final_dir)
    for rel in source_files(cfg):
        src = cfg.input_dir / rel
        entry: dict[str, Any] = {"file": rel.as_posix(), "kind": "sql", "converter": f"sqlglot to {target.label}", "input": str(src),
                                 "converted": "", "final": "", "manual_override": False, "fixed": 0}
        if rel.suffix.lower() in (".ipynb", ".py") and cfg.source.key == "fabric":
            findings = notebooks["findings"].get(rel.as_posix(), [])
            entry["kind"] = "notebook"
            entry["converter"] = "WishBridge notebook reader (Spark SQL to Snowflake)"
            if rel.as_posix() in notebooks["files"]:
                entry["final"] = entry["converted"] = notebooks["files"][rel.as_posix()]
        elif rel.suffix.lower() == ".json":
            findings = _convert_pipeline(cfg, rel, src, entry, final_dir, read or "tsql", target, notebooks["procedures"])
            if findings is None:  # some other JSON file: not part of the code
                continue
        elif rel.suffix.lower() == ".dtsx":
            findings = _convert_ssis(cfg, rel, src, entry, final_dir, read or "tsql", target)
        elif rel.suffix.lower() in SQL_SUFFIXES and read:
            raw_text = read_source(src)
            lang = detect_language(raw_text, read)
            if lang == "pyspark":
                text = "-- FIXME (WishBridge): this is Python (PySpark), not SQL\n" + "\n".join("-- " + l for l in raw_text.splitlines()) + "\n"
                findings = [Finding("target-language", ERROR, 1, "This .sql file holds Python (PySpark) code, not T-SQL: it was not converted. "
                                    "If it is a notebook, export it as .ipynb or .py so its Spark SQL can be converted, or rewrite it by hand.")]
            elif lang == "sparksql":
                text, findings = translate(raw_text, "spark", target.dialect, target.label, _schema_of(cfg))
                findings.append(Finding("target-language", WARNING, 1, "This file holds Spark SQL (USING DELTA, PARTITIONED BY, ...), not T-SQL: it was read as Spark SQL. Check it."))
            else:
                text, findings = translate(raw_text, read, target.dialect, target.label, _schema_of(cfg))
            dest = final_dir / rel.with_suffix(".sql")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
            entry["final"] = str(dest)
            entry["converted"] = str(dest)
            findings.append(Finding("target-preview", INFO, 1, f"Translated to {target.label} SQL by WishBridge" + (" (preview)" if target.status == "preview" else "") + ": files marked for review need a look before you rely on them."))
        else:
            findings = [Finding("target-etl", ERROR, 1, f"This {cfg.source.label} file (an ETL job or package) is not converted for {target.label} yet. "
                                "Rebuild it as a task or stored procedure by hand, or choose Databricks as the target.")]
            entry["kind"] = "other"
        entry["status"] = status_of(findings)
        entry["findings"] = [f.to_dict() for f in findings]
        files.append(entry)
    summary = {
        "files": len(files),
        "ready": sum(f["status"] == "ready" for f in files),
        "review": sum(f["status"] == "review" for f in files),
        "needs_fix": sum(f["status"] == "needs-fix" for f in files),
        "auto_fixed": 0, "manual_overrides": 0,
        "open_errors": sum(1 for f in files for x in f["findings"] if x["severity"] == ERROR),
        "open_warnings": sum(1 for f in files for x in f["findings"] if x["severity"] == WARNING),
    }
    result = {"summary": summary, "files": files, "transpiler": f"sqlglot ({target.label})", "final_dir": str(final_dir),
              "dependencies": [], "target": cfg.target}
    save_step(cfg, "convert", result)
    return result


# --- the tables ------------------------------------------------------------------------------------------------

def target_type(cfg: ProjectConfig, db: str, c: dict[str, Any]):
    """The target's column type (a sqlglot node) for a source column, and whether the source type was known.
    Unknown source types become text and are flagged. A source timestamp has no time zone unless its type says so."""
    from sqlglot import exp

    from .schema import databricks_type

    spark, known = databricks_type(db, c["type"], c.get("precision"), c.get("scale"))
    if spark.upper() == "TIMESTAMP":
        zoned = "zone" in str(c["type"]).lower() or "offset" in str(c["type"]).lower()
        if zoned and cfg.target == "fabric":
            return exp.Var(this="DATETIMEOFFSET(6)"), known  # sqlglot writes the zoned type as DATETIME2 there
        return exp.DataType(this=exp.DataType.Type.TIMESTAMPTZ if zoned else exp.DataType.Type.TIMESTAMPNTZ), known
    return exp.DataType.build(spark, dialect="databricks"), known


def create_table_sql(cfg: ProjectConfig, db: str, t: dict[str, Any]) -> tuple[str, list[str]]:
    """CREATE TABLE for one inventory table in the target's dialect; also the columns whose source type was unknown."""
    from sqlglot import exp

    dialect = TARGETS[cfg.target].dialect
    source = f"{t['schema']}.{t['table']}" if t["schema"] else t["table"]
    defs, unknown = [], []
    for c in t["columns"]:
        dtype, known = target_type(cfg, db, c)
        if not known:
            unknown.append(f"{c['name']} ({c['type']})")
        constraints = [] if c.get("nullable", True) else [exp.ColumnConstraint(kind=exp.NotNullColumnConstraint())]
        defs.append(exp.ColumnDef(this=exp.to_identifier(c["name"]), kind=dtype, constraints=constraints))
    table = exp.to_table(cfg.map_table(source), dialect=dialect)
    create = exp.Create(this=exp.Schema(this=table, expressions=defs), kind="TABLE", exists=True)
    rows = f"{int(t['rows']):,} rows" if t.get("rows") is not None else "row count unknown"
    if cfg.target == "fabric":  # T-SQL has no CREATE TABLE IF NOT EXISTS
        create.set("exists", False)
        name = cfg.map_table(source)
        body = create.sql(dialect=dialect, pretty=True)
        sql = f"-- {source} ({rows})\nIF OBJECT_ID('{name}', 'U') IS NULL\n" + body + ";"
    else:
        sql = f"-- {source} ({rows})\n" + create.sql(dialect=dialect, pretty=True) + ";"
    if unknown:
        sql += "\n-- review: " + ", ".join(unknown) + " had a source type WishBridge does not know (text used)"
    return sql, unknown
