"""Copy the data of a warehouse to a platform other than Databricks, and prove it matches.

The source is a folder of exported files on this computer: one sub-folder per table (<files_root>/<table>/*.csv or
*.parquet) or one file per table (<files_root>/<table>.csv). The target is a connection from target_connections.py.

For each table: create it in the target (column types chosen for that platform), add the rows in batches, then count the
rows and sum the numeric columns on both sides - the same checks the Databricks comparison makes.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Iterator

from .config import ProjectConfig, TableMapping
from contextlib import contextmanager

from .target_connections import ConnectionProblem, Connector, col_name, connector_for, safe_name, source_connector_for
from .state import save_step

FILE_SUFFIXES = (".csv", ".parquet", ".tsv")
CHUNK = 50_000

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$")

# The column types per platform, by what the file holds
TYPES: dict[str, dict[str, str]] = {
    "snowflake": {"int": "NUMBER(38,0)", "float": "FLOAT", "bool": "BOOLEAN", "date": "DATE", "timestamp": "TIMESTAMP_NTZ", "text": "VARCHAR"},
    "fabric": {"int": "BIGINT", "float": "FLOAT", "bool": "BIT", "date": "DATE", "timestamp": "DATETIME2(6)", "text": "VARCHAR(8000)"},
    "bigquery": {"int": "INT64", "float": "FLOAT64", "bool": "BOOL", "date": "DATE", "timestamp": "DATETIME", "text": "STRING"},
    "redshift": {"int": "BIGINT", "float": "DOUBLE PRECISION", "bool": "BOOLEAN", "date": "DATE", "timestamp": "TIMESTAMP", "text": "VARCHAR(65535)"},
    "local": {"int": "INTEGER", "float": "REAL", "bool": "INTEGER", "date": "TEXT", "timestamp": "TEXT", "text": "TEXT"},
}
NUMERIC = ("int", "float", "decimal")


class CopyError(Exception):
    pass


# ------------------------------------------------------------------ the files

# ------------------------------------------------------------------ a live source (data.method: live)

_session: dict[str, Any] = {}  # the open source connection of the run in progress


def is_live(cfg: ProjectConfig) -> bool:
    return cfg.data_method == "live"


@contextmanager
def source_session(cfg: ProjectConfig) -> Iterator[None]:
    """Keep one connection to a live source open for a whole run (a sign-in window should open once, not per table)."""
    if not is_live(cfg) or "c" in _session:
        yield
        return
    c = source_connector_for(cfg).connect()
    _session["c"] = c
    try:
        yield
    finally:
        _session.pop("c", None)
        c.close()


def _source(cfg: ProjectConfig) -> Connector:
    c = _session.get("c")
    if c is None:
        raise CopyError("Internal: the source connection is not open.")
    return c


def _base(source: str) -> str:
    return source.split(".")[-1]


def root(cfg: ProjectConfig) -> Path:
    if not cfg.files_root:
        raise CopyError("Set the folder with the exported files first (Settings, Data to copy).")
    p = Path(cfg.files_root)
    if not p.is_absolute():
        p = cfg.path.parent / p  # relative to project.yml
    if not p.is_dir():
        raise CopyError(f"The folder {p} does not exist on this computer.")
    return p


def table_files(cfg: ProjectConfig, source: str) -> list[Path]:
    """The files of one table: its folder, or a single file named after it."""
    name = source.split(".")[-1]
    r = root(cfg)
    folder = r / name
    if folder.is_dir():
        files = sorted(p for p in folder.iterdir() if p.suffix.lower() in FILE_SUFFIXES)
    else:
        files = sorted(p for p in r.iterdir() if p.stem.lower() == name.lower() and p.suffix.lower() in FILE_SUFFIXES)
    if not files:
        raise CopyError(f"No exported files for {name} in {r} (expected a folder {name}/ with .csv or .parquet files).")
    return files


def source_tables(cfg: ProjectConfig) -> list[str]:
    if is_live(cfg):
        try:
            with source_session(cfg):
                schema = _source(cfg).s.get("schema", "")
                names = sorted(_source(cfg).list_tables())
        except ConnectionProblem as e:
            raise CopyError(str(e)) from e
        if not names:
            raise CopyError(f"No tables found in {cfg.source.label} schema {schema}.")
        return [f"{schema}.{n}" if schema else n for n in names]
    r = root(cfg)
    names = {p.name for p in r.iterdir() if p.is_dir() and any(f.suffix.lower() in FILE_SUFFIXES for f in p.iterdir())}
    names |= {p.stem for p in r.iterdir() if p.is_file() and p.suffix.lower() in FILE_SUFFIXES}
    if not names:
        raise CopyError(f"{r} has no table files (one folder per table, with .csv or .parquet files).")
    return sorted(names)


def _logical(series: Any) -> str:
    kind = series.dtype.kind
    if kind in "iu":
        return "int"
    if kind == "f":
        return "float"
    if kind == "b":
        return "bool"
    if kind == "M":
        return "timestamp"
    vals = [str(v) for v in series.dropna().head(1000)]
    if vals and all(_DATE.match(v) for v in vals):
        return "date"
    if vals and all(_TIMESTAMP.match(v) or _DATE.match(v) for v in vals):
        return "timestamp"
    if vals and all(v.lower() in ("true", "false") for v in vals):
        return "bool"
    return "text"


def _read_sample(path: Path) -> Any:
    import pandas as pd

    if path.suffix.lower() == ".parquet":
        return pd.read_parquet(path).head(2000)
    return pd.read_csv(path, nrows=2000, sep="\t" if path.suffix.lower() == ".tsv" else ",")


def columns_of(cfg: ProjectConfig, source: str) -> list[tuple[str, str]]:
    """(column, logical type) read from the first file of the table - or from the live source's information schema."""
    if is_live(cfg):
        try:
            return _source(cfg).source_columns(_base(source))
        except ConnectionProblem as e:
            raise CopyError(str(e)) from e
    df = _read_sample(table_files(cfg, source)[0])
    return [(str(c), _logical(df[c])) for c in df.columns]


def _clean(df: Any, types: dict[str, str]) -> list[tuple]:
    """Python values, None for a missing value, text for dates (every platform reads ISO dates)."""
    import pandas as pd

    for c, t in types.items():
        if t == "timestamp" and df[c].dtype.kind == "M":
            df[c] = df[c].dt.strftime("%Y-%m-%d %H:%M:%S.%f")
        elif t == "date" and df[c].dtype.kind == "M":
            df[c] = df[c].dt.strftime("%Y-%m-%d")
        elif t == "bool":
            df[c] = df[c].map(lambda v: None if pd.isna(v) else (str(v).lower() == "true" if isinstance(v, str) else bool(v)))
        elif t == "int":
            df[c] = df[c].astype("Int64")
    df = df.astype(object).where(df.notna(), None)
    return [tuple(r) for r in df.itertuples(index=False, name=None)]


def _as_time(x: Any) -> Any:
    """A date or time written as text (2026-03-31T13:24:30, 2026-03-31 13:24:30.5, 2026-03-31) as a real datetime; anything else as it is."""
    import datetime as dt

    if isinstance(x, str) and _DATE.match(x[:10]) and len(x) >= 10:
        try:
            return dt.datetime.fromisoformat(x.replace("Z", "+00:00"))
        except ValueError:
            return x
    if isinstance(x, dt.date) and not isinstance(x, dt.datetime):
        return dt.datetime(x.year, x.month, x.day)
    if hasattr(x, "to_pydatetime"):
        return x.to_pydatetime()
    return x


def _newer(a: Any, b: Any) -> bool:
    """a is greater than b. Dates and times are compared as dates and times, whether they arrive as text or as values;
    other values of different kinds are compared as text."""
    a, b = _as_time(a), _as_time(b)
    try:
        return bool(a > b)
    except TypeError:
        if hasattr(a, "replace") and hasattr(b, "replace") and getattr(a, "tzinfo", 0) != getattr(b, "tzinfo", 0):  # one with a time zone, one without
            try:
                return bool(a.replace(tzinfo=None) > b.replace(tzinfo=None))
            except TypeError:
                pass
        return str(a) > str(b)


def sql_literal(v: Any) -> str:
    """A value written into SQL (the newest value seen in the target, for an incremental copy)."""
    import datetime as dt

    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)) or type(v).__name__ == "Decimal":
        return str(v)
    if isinstance(v, dt.datetime):
        return "'" + v.isoformat(sep=" ") + "'"
    if isinstance(v, dt.date):
        return "'" + v.isoformat() + "'"
    return "'" + str(v).replace("'", "''") + "'"


def read_batches(cfg: ProjectConfig, source: str, mapping: dict[str, str] | None = None,
                 after: tuple[str, Any] | None = None) -> Iterator[tuple[list[str], list[tuple]]]:
    """(column names, rows) in batches; `mapping` renames columns: target column -> source column.
    `after` = (source column, value): only the rows where that column is greater than the value (an incremental copy)."""
    import pandas as pd

    if is_live(cfg):
        names = [c for c, _ in columns_of(cfg, source)]
        out_names = names
        rename_live = {v: k for k, v in (mapping or {}).items()}
        try:
            where = f"{col_name(_source(cfg).key, after[0])} > {sql_literal(after[1])}" if after and after[1] is not None else ""
            for rows in _source(cfg).read(_base(source), names, where):
                yield [rename_live.get(n, n) for n in out_names], rows
        except ConnectionProblem as e:
            raise CopyError(str(e)) from e
        return
    files = table_files(cfg, source)
    types = dict(columns_of(cfg, source))
    rename = {v: k for k, v in (mapping or {}).items()}
    for f in files:
        suffix = f.suffix.lower()
        if suffix == ".parquet":
            frames: Any = [pd.read_parquet(f)]
        else:
            dt = {c: ("Int64" if t == "int" else "float64" if t == "float" else "string") for c, t in types.items() if t != "bool"}
            frames = pd.read_csv(f, chunksize=CHUNK, dtype=dt, sep="\t" if suffix == ".tsv" else ",")
        for df in frames:
            rows = _clean(df, types)
            if after and after[1] is not None and str(after[0]) in df.columns:
                i = list(df.columns).index(str(after[0]))
                rows = [r for r in rows if r[i] is not None and _newer(r[i], after[1])]
            yield [rename.get(str(c), str(c)) for c in df.columns], rows


# ------------------------------------------------------------------ the target

def target_table(cfg: ProjectConfig, t: TableMapping) -> str:
    return safe_name(t.target.split(".")[-1])


def render_type(target: str, logical: str) -> str:
    """The column type of the target for what the column holds (a decimal keeps its precision and scale)."""
    if logical.startswith("decimal("):
        p, s = logical[8:-1].split(",")
        return {"bigquery": "NUMERIC" if int(p) <= 29 and int(s) <= 9 else "BIGNUMERIC", "local": "REAL"}.get(target, f"DECIMAL({p},{s})") \
            if target != "snowflake" else f"NUMBER({p},{s})"
    return TYPES[target][logical]


def create_sql(cfg: ProjectConfig, c: Connector, table: str, cols: list[tuple[str, str]]) -> str:
    body = ",\n  ".join(f"{col_name(cfg.target, n)} {render_type(cfg.target, t)}" for n, t in cols)
    q = c.qualified(table)
    if cfg.target == "fabric":  # T-SQL has no CREATE TABLE IF NOT EXISTS
        return f"IF OBJECT_ID('{q}', 'U') IS NULL\nCREATE TABLE {q} (\n  {body}\n)"
    return f"CREATE TABLE IF NOT EXISTS {q} (\n  {body}\n)"


def merge_sql(cfg: ProjectConfig, c: Connector, table: str, staging: str, columns: list[str], key: list[str]) -> str:
    """Update the rows of `table` that are in `staging` (same key), add the ones that are new."""
    n = lambda x: col_name(cfg.target, x)  # noqa: E731
    keys = {k.lower() for k in key}
    on = " AND ".join(f"t.{n(k)} = s.{n(k)}" for k in key)
    sets = ", ".join(f"{n(x)} = s.{n(x)}" for x in columns if x.lower() not in keys)
    ins = ", ".join(n(x) for x in columns)
    vals = ", ".join(f"s.{n(x)}" for x in columns)
    update = f"WHEN MATCHED THEN UPDATE SET {sets} " if sets else ""
    return f"MERGE INTO {c.qualified(table)} AS t USING {c.qualified(staging)} AS s ON {on} {update}WHEN NOT MATCHED THEN INSERT ({ins}) VALUES ({vals});"


def upsert_statements(cfg: ProjectConfig, c: Connector, table: str, staging: str, columns: list[str], key: list[str]) -> list[str]:
    """The statements that apply `staging` to `table`. The practice database (SQLite) has no MERGE: it removes the rows
    with the same key and adds the staged ones, which comes to the same."""
    if cfg.target != "local":
        return [merge_sql(cfg, c, table, staging, columns, key)]
    n = lambda x: col_name(cfg.target, x)  # noqa: E731
    on = " AND ".join(f"{c.qualified(table)}.{n(k)} = s.{n(k)}" for k in key)
    cols = ", ".join(n(x) for x in columns)
    return [f"DELETE FROM {c.qualified(table)} WHERE EXISTS (SELECT 1 FROM {c.qualified(staging)} AS s WHERE {on})",
            f"INSERT INTO {c.qualified(table)} ({cols}) SELECT {cols} FROM {c.qualified(staging)}"]


def _truncate(cfg: ProjectConfig, c: Connector, table: str) -> None:
    q = c.qualified(table)
    c.execute(f"DELETE FROM {q}" if cfg.target == "local" else f"TRUNCATE TABLE {q}")


def target_tables(cfg: ProjectConfig) -> list[str]:
    """Tables already in the target's schema, named like the project's own (the connection may not work yet: none then)."""
    try:
        with connector_for(cfg) as c:
            return [f"{cfg.target_schema}.{n}" for n in c.list_tables()]
    except ConnectionProblem:
        return []


# ------------------------------------------------------------------ copy

def _plan(cfg: ProjectConfig) -> list[tuple[TableMapping, list[tuple[str, str]], str]]:
    if not cfg.tables:
        raise CopyError("No tables chosen to copy yet: map the data first.")
    plan = []
    for t in cfg.tables:
        if not t.load:
            continue
        if t.where:
            raise CopyError(f"{t.source}: a filter needs a database as the source; exported files are copied whole.")
        plan.append((t, columns_of(cfg, t.source), target_table(cfg, t)))
    return plan


def _copy_table(cfg: ProjectConfig, c: Connector, t: TableMapping, cols: list[tuple[str, str]], name: str) -> int:
    """Copy one table in the project's mode: append / overwrite add the rows; incremental adds only what is newer than
    the target's newest row; upsert updates the rows that exist (same key) and adds the new ones."""
    mode = cfg.load_mode
    if mode == "incremental":
        if not t.since:
            raise CopyError(f"{t.source}: an incremental copy needs the 'new since' column (the one that grows, like ModifiedDate).")
        tcol = next((k for k, v in t.columns.items() if v == t.since), t.since)
        last = c.fetch(f"SELECT MAX({col_name(cfg.target, tcol)}) FROM {c.qualified(name)}")[0][0]
        n = 0
        for names, rows in read_batches(cfg, t.source, t.columns, after=(t.since, last)):
            n += c.insert(name, names, rows)
        return n
    if mode == "upsert":
        if not t.key:
            raise CopyError(f"{t.source}: an upsert needs the key column(s) that identify a row.")
        stg = f"{name}__wb_stg"
        c.execute(create_sql(cfg, c, stg, cols))
        _truncate(cfg, c, stg)
        n, names = 0, []
        try:
            for names, rows in read_batches(cfg, t.source, t.columns):
                n += c.insert(stg, names, rows)
            if n:
                for stmt in upsert_statements(cfg, c, name, stg, names, t.key):
                    c.execute(stmt)
        finally:
            c.drop(stg)
        return n
    n = 0
    for names, rows in read_batches(cfg, t.source, t.columns):
        n += c.insert(name, names, rows)
    return n


def run_load(cfg: ProjectConfig, execute: bool = False, only: list[str] | None = None,
             progress: Callable[[int, int, str], None] = lambda done, total, table: None) -> dict[str, Any]:
    with source_session(cfg):
        return _run_load(cfg, execute, only, progress)


def _run_load(cfg: ProjectConfig, execute: bool, only: list[str] | None, progress: Callable[[int, int, str], None]) -> dict[str, Any]:
    plan = _plan(cfg)
    if only:
        wanted = {x.lower() for x in only}
        plan = [p for p in plan if p[0].target.lower() in wanted]
    tables: list[dict[str, Any]] = []
    c = connector_for(cfg) if execute else None
    script = cfg.out("data", "load_plan.sql")
    lines = [f"-- WishBridge data load plan for project '{cfg.name}' ({cfg.target}, {cfg.load_mode})\n"]
    try:
        if c:
            c.connect()
            c.ensure_schema()
        for i, (t, cols, name) in enumerate(plan):
            probe = c or _Plan(cfg)
            ddl = create_sql(cfg, probe, name, cols)  # type: ignore[arg-type]
            lines.append(f"-- {t.source} -> {name}\n{ddl};")
            entry: dict[str, Any] = {"source": t.source, "target": t.target, "statements": [ddl], "status": "planned", "compare_only": False}
            tables.append(entry)
            if not c:
                continue
            progress(i, len(plan), t.target)
            try:
                c.execute(ddl)
                if cfg.load_mode == "overwrite":
                    _truncate(cfg, c, name)
                n = _copy_table(cfg, c, t, cols, name)
                entry.update(status="loaded", rows=n)
            except (ConnectionProblem, CopyError, OSError, ValueError) as e:
                entry.update(status="failed", error=str(e).splitlines()[0][:400])
    finally:
        if c:
            c.close()
    script.write_text("\n\n".join(lines) + "\n", encoding="utf-8")
    if only:  # keep the last result of the tables that were not copied again
        from .state import load_state

        again = {t["target"].lower() for t in tables}
        tables = [t for t in (load_state(cfg).get("load") or {}).get("tables", []) if t["target"].lower() not in again] + tables
    result = {"method": "files", "executed": execute, "plan_file": str(script), "tables": tables, "summary": {
        "tables": len(tables), "loaded": sum(t["status"] == "loaded" for t in tables),
        "failed": sum(t["status"] == "failed" for t in tables), "compare_only": 0}}
    save_step(cfg, "load", result)
    return result


class _Plan:
    """Names the tables for the written plan when there is no connection to ask (nothing is executed)."""

    def __init__(self, cfg: ProjectConfig):
        from .target_connections import settings_of

        self.s = settings_of(cfg)

    def qualified(self, table: str) -> str:
        schema = self.s.get("schema", "")
        return f"{schema}.{safe_name(table)}" if schema and self.s.get("schema") else safe_name(table)


# ------------------------------------------------------------------ compare

def _close(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a == b
    try:
        x, y = float(a), float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)
    return abs(x - y) <= 1e-6 * max(1.0, abs(x), abs(y))


def source_profile(cfg: ProjectConfig, source: str, numeric: list[str]) -> tuple[int, list[Any]]:
    if is_live(cfg):  # count and sum inside the source itself
        try:
            return _source(cfg).profile(_base(source), numeric)
        except ConnectionProblem as e:
            raise CopyError(str(e)) from e
    n, sums = 0, [0] * len(numeric)
    for names, rows in read_batches(cfg, source):
        n += len(rows)
        for j, col in enumerate(numeric):
            k = names.index(col)
            sums[j] += sum(r[k] for r in rows if r[k] is not None)
    return n, sums


def run_reconcile(cfg: ProjectConfig) -> dict[str, Any]:
    with source_session(cfg):
        return _run_reconcile(cfg)


def _run_reconcile(cfg: ProjectConfig) -> dict[str, Any]:
    tables = []
    with connector_for(cfg) as c:
        for t in cfg.tables:
            entry: dict[str, Any] = {"source": t.source, "target": t.target}
            try:
                cols = columns_of(cfg, t.source)
                numeric = [n for n, ty in cols if ty.split("(")[0] in NUMERIC]
                sn, ss = source_profile(cfg, t.source, numeric)
                tn, ts = c.profile(target_table(cfg, t), numeric)
                checks = [{"check": "row_count", "source": sn, "target": tn, "match": sn == tn}]
                checks += [{"check": f"sum({n})", "source": ss[i], "target": ts[i], "match": _close(ss[i], ts[i])}
                           for i, n in enumerate(numeric)]
                entry.update(checks=checks, status="match" if all(x["match"] for x in checks) else "mismatch")
            except (ConnectionProblem, CopyError, OSError, ValueError) as e:
                entry.update(status="error", error=str(e).splitlines()[0][:400])
            tables.append(entry)
    result = {"mode": "quick", "tables": tables, "summary": {
        "tables": len(tables), "matched": sum(t["status"] == "match" for t in tables),
        "mismatched": sum(t["status"] == "mismatch" for t in tables), "errors": sum(t["status"] == "error" for t in tables)}}
    save_step(cfg, "reconcile", result)
    return result


# ------------------------------------------------------------------ before copying

def preflight(cfg: ProjectConfig) -> dict[str, Any]:
    try:
        with source_session(cfg):
            return _preflight(cfg)
    except ConnectionProblem as e:
        return {"source_ok": False, "source_message": str(e), "tables": [], "ready": False, "total_rows": 0, "minutes": 0, "missing_targets": []}


def _preflight(cfg: ProjectConfig) -> dict[str, Any]:
    out: dict[str, Any] = {"source_ok": False, "source_message": "", "tables": []}
    try:
        names = source_tables(cfg)
        where = f"{cfg.source.label} (live)" if is_live(cfg) else f"exported files in {root(cfg)}"
        out.update(source_ok=True, source_message=f"Found {len(names)} table(s) in {where}.")
    except CopyError as e:
        out["source_message"] = str(e)
    conn = None
    try:
        with connector_for(cfg) as c:
            conn = c.test()
    except ConnectionProblem as e:
        out.update(source_ok=False, source_message=(out["source_message"] + " " if out["source_message"] else "") + str(e))
    if conn and out["source_ok"]:
        out["source_message"] += " " + conn
    for t in cfg.tables:
        if not t.load:
            continue
        row: dict[str, Any] = {"source": t.source, "target": t.target, "filter": t.where, "target_exists": True}
        try:
            n, _ = source_profile(cfg, t.source, [])
            row.update(rows=n, size_mb=None, minutes=round(n / 200_000, 1))
        except CopyError:
            row.update(rows=None, size_mb=None, minutes=None)
        out["tables"].append(row)
    out["total_rows"] = sum(r["rows"] or 0 for r in out["tables"])
    out["minutes"] = round(out["total_rows"] / 200_000, 1)
    out["missing_targets"] = []
    out["ready"] = out["source_ok"] and conn is not None
    save_step(cfg, "preflight", out)
    return out
