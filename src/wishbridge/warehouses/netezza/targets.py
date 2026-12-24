"""Where the migrated warehouse goes: Databricks (everything is built for it) or another platform (preview).

For a target other than Databricks, Convert translates the SQL code with sqlglot instead of the LakeBridge converters.
Creating the tables, running the code and copying the data are Databricks-only for now: those steps say so plainly.
ETL jobs (SSIS, Informatica, DataStage) have no translation for another target yet: they are listed for manual work.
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
    Target("snowflake", "Snowflake", "snowflake", "preview",
           "Preview: Convert translates the SQL code to Snowflake SQL. Creating tables, copying data and comparing need the connection (Settings, Connection)."),
    Target("bigquery", "Google BigQuery", "bigquery", "preview",
           "Preview: Convert translates the SQL code to BigQuery SQL. Creating tables, copying data and scheduling come next."),
    Target("fabric", "Microsoft Fabric", "fabric", "preview",
           "Preview: Convert translates the SQL code to Fabric T-SQL. Creating tables, copying data and scheduling come next."),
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


def translate(sql: str, read: str, write: str, target_label: str = "the target") -> tuple[str, list[Finding]]:
    """The SQL in the target's dialect, with a finding for each statement that could not be translated or is only a guess."""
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
            findings.append(Finding("target-command", WARNING, 1, f"Statement {i} ({item.name}) is passed through unchanged: check it on the target."))
        try:
            pieces.append(item.sql(dialect=write, pretty=True) + ";")
        except sqlglot.errors.SqlglotError as e:
            findings.append(Finding("target-generate", ERROR, 1, f"Statement {i} cannot be written as {write} SQL: {str(e).splitlines()[0]}"))
            pieces.append("-- FIXME (WishBridge): translate this statement by hand\n-- " + (original or item.sql(dialect=read)).replace("\n", "\n-- "))
    for kind, text in programs:
        findings.append(Finding("target-program", ERROR, 1, f"A {kind} is program code, not a query: it was left as a comment. "
                                f"Rewrite it for {target_label} (stored procedure, function or task) by hand."))
        pieces.append(f"-- FIXME (WishBridge): rewrite this {kind} for {target_label} by hand\n" + "\n".join("-- " + l for l in text.splitlines()))
    return "\n\n".join(pieces).strip() + "\n", findings


def status_of(findings: list[Finding]) -> str:
    if any(f.severity == ERROR for f in findings):
        return "needs-fix"
    return "review" if any(f.severity == WARNING for f in findings) else "ready"


def _schedules(cfg: ProjectConfig) -> dict[str, Any]:
    """project.yml `pipeline_schedules:` - pipeline name -> cron string, or {cron, timezone}."""
    import yaml

    try:
        raw = yaml.safe_load(cfg.path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return {str(k): v for k, v in (raw.get("pipeline_schedules") or {}).items()}


def _convert_pipeline(cfg, rel, src, entry, final_dir, read, target):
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
        warehouse=conn.get("warehouse", ""), translate=lambda sql: translate(sql, read, target.dialect, target.label))
    entry["converter"] = "WishBridge pipeline reader to Snowflake tasks"
    entry["steps"] = lines
    if text:
        dest = final_dir / "pipelines" / f"{p.name}.sql"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        entry["final"] = entry["converted"] = str(dest)
    return findings


def run_convert(cfg: ProjectConfig, use_ai: bool | None = None) -> dict[str, Any]:
    """Convert step for a target other than Databricks: translate the SQL files, list everything else for manual work."""
    target = TARGETS[cfg.target]
    read = READ_DIALECT.get(cfg.source.key)
    final_dir = cfg.output_dir / "final"
    if final_dir.exists():
        shutil.rmtree(final_dir)
    files: list[dict[str, Any]] = []
    for rel in source_files(cfg):
        src = cfg.input_dir / rel
        entry: dict[str, Any] = {"file": rel.as_posix(), "kind": "sql", "converter": f"sqlglot to {target.label}", "input": str(src),
                                 "converted": "", "final": "", "manual_override": False, "fixed": 0}
        if rel.suffix.lower() == ".json":
            findings = _convert_pipeline(cfg, rel, src, entry, final_dir, read or "tsql", target)
            if findings is None:  # some other JSON file: not part of the code
                continue
        elif rel.suffix.lower() in SQL_SUFFIXES and read:
            text, findings = translate(read_source(src), read, target.dialect, target.label)
            dest = final_dir / rel.with_suffix(".sql")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
            entry["final"] = str(dest)
            entry["converted"] = str(dest)
            findings.append(Finding("target-preview", INFO, 1, f"Translated to {target.label} SQL by WishBridge ({target.status}): read it before you rely on it."))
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
