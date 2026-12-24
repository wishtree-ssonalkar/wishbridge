"""Fabric / Spark notebooks -> a Snowflake stored procedure (preview).

A notebook is Python (PySpark) with SQL in it. Only the SQL can be converted safely, so that is what this does:

  * every `spark.sql("...")` / `spark.sql(\"\"\"...\"\"\")` string,
  * every `%%sql` cell,
  * `df.write.mode(...).saveAsTable("t")` after a `spark.sql` is NOT converted (the Python around the SQL stays a note).

The SQL (Spark SQL) is translated with sqlglot and put, in order, in one procedure that returns 'Done'. The lines of Python
that were left out are written into the procedure as comments, and the conversion is always a WARNING: a notebook is more
than its SQL, so a person reads the result before it is run. A notebook without any SQL is not converted.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable

NOTEBOOK_SUFFIXES = {".ipynb", ".py"}


class Unsupported(Exception):
    """The notebook cannot be converted; the message says why."""


_SQL_CALL = re.compile(r"""spark\s*\.\s*sql\s*\(\s*(?P<f>[rRfF]{0,2})(?P<q>\"\"\"|'''|"|')(?P<body>.*?)(?P=q)\s*[,)]""", re.S)
_MAGIC = re.compile(r"^\s*%%(?:sql|spark\.sql)\s*$", re.I)


def _cells(text: str, suffix: str) -> list[tuple[str, str]]:
    """(kind, source) for each cell: kind is "sql" for a %%sql cell, else "python"."""
    if suffix == ".ipynb":
        try:
            doc = json.loads(text)
        except ValueError:
            raise Unsupported("the notebook file is not valid JSON") from None
        out = []
        for c in doc.get("cells") or []:
            if c.get("cell_type") != "code":
                continue
            src = "".join(c.get("source") or []) if isinstance(c.get("source"), list) else str(c.get("source") or "")
            first = src.lstrip().splitlines()[0] if src.strip() else ""
            out.append(("sql", src.split("\n", 1)[1] if "\n" in src else "") if _MAGIC.match(first) else ("python", src))
        return out
    # a Fabric notebook exported as .py: cells are separated by "# CELL ********************" and magics are comments
    cells = []
    for chunk in re.split(r"^# CELL \*+\s*$", text, flags=re.M):
        lines = [l for l in chunk.splitlines() if not l.startswith("# METADATA") and not l.startswith("# META ")]
        body = "\n".join(lines).strip("\n")
        first = body.lstrip().splitlines()[0] if body.strip() else ""
        if re.match(r"^#?\s*%%sql\s*$", first, re.I) or re.match(r"^# MAGIC %%sql", first, re.I):
            sql = "\n".join(re.sub(r"^# MAGIC ?", "", l) for l in body.splitlines()[1:])
            cells.append(("sql", sql))
        else:
            cells.append(("python", body))
    return cells


def extract(text: str, suffix: str) -> tuple[list[str], list[str], list[str]]:
    """(the SQL statements in order, the Python lines left out, the problems)."""
    sql: list[str] = []
    left: list[str] = []
    problems: list[str] = []
    for kind, src in _cells(text, suffix.lower()):
        if kind == "sql":
            sql.append(src.strip())
            continue
        rest = src
        for m in _SQL_CALL.finditer(src):
            body = m.group("body")
            if "f" in m.group("f").lower() or "{" in body and "}" in body:
                problems.append("a spark.sql(...) string is built with Python (an f-string or a variable): it was not converted")
                continue
            sql.append(body.strip())
            rest = rest.replace(m.group(0), "")
        for line in rest.splitlines():
            t = line.strip()
            if t and not t.startswith("#") and not re.match(r"^(from|import)\s", t) and t not in ("(", ")"):
                left.append(t)
    return sql, left, problems


def convert(text: str, name: str, suffix: str, schema: str, translate_sql: Callable[[str], tuple[str, list[Any]]]) -> tuple[str, str, list[str]]:
    """(the procedure's SQL, its name, the notes). `translate_sql(sql)` -> (snowflake sql, findings) reads Spark SQL."""
    sql, left, problems = extract(text, suffix)
    if not sql:
        raise Unsupported("it has no Spark SQL (spark.sql or %%sql): a notebook of DataFrame code has to be rewritten by hand, for example as a Snowpark procedure")
    body: list[str] = []
    for s in sql:
        out, findings = translate_sql(s)
        if any(getattr(f, "severity", "") == "error" for f in findings):
            raise Unsupported("part of the Spark SQL could not be translated: " + "; ".join(getattr(f, "message", "")[:120] for f in findings[:2]))
        body.append(out.strip().rstrip(";") + ";")
    ident = re.sub(r"[^A-Za-z0-9_]", "_", name).upper().strip("_") or "NOTEBOOK"
    proc = f"{schema}.{ident}" if schema else ident
    lines = [f"CREATE OR REPLACE PROCEDURE {proc}()", "RETURNS VARCHAR", "LANGUAGE SQL", "AS", "$$", "BEGIN"]
    lines += ["  " + l for s in body for l in s.splitlines()]
    if left:
        lines += ["  -- Python in the notebook that was NOT converted (do it by hand):"] + [f"  -- {l[:150]}" for l in left[:40]]
        if len(left) > 40:
            lines.append(f"  -- ... and {len(left) - 40} more lines")
    lines += ["  RETURN 'Done';", "END;", "$$;"]
    notes = []
    if left:
        notes.append(f"{len(left)} line(s) of Python were left out; they are listed as comments in the procedure.")
    notes += sorted(set(problems))
    return "\n".join(lines) + "\n", proc, notes
