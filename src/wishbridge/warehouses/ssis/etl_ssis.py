"""SSIS packages (.dtsx) read into the neutral list of steps of pipelines.py, so they can be written for another platform.

A package is XML: tasks (Executables) with precedence constraints between them. This file reads

  Execute SQL Task      -> a step that runs the SQL (translated by the caller)
  Data Flow Task        -> a Copy step when it is one OLE DB source into one OLE DB destination (a query or table into a table, with
                           the column mapping); with anything in between (Derived Column, Lookup, Conditional Split...) it is a manual step
                           that lists the components, the source query and the destination
  Execute Package Task  -> the other package's steps, inlined (when that package is in the project)
  Sequence Container    -> its tasks, in the order of their constraints
  anything else (Script Task, loops, File System, ...) -> a manual step

Constraints other than "on success", expressions, SQL that uses parameters or variables are noted on the step, so nothing is lost silently.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import Any, Callable

from .pipelines import CALL, COPY, MANUAL, SQL, Pipeline, Step

DTS = "www.microsoft.com/SqlServer/Dts"
SQLT = "www.microsoft.com/sqlserver/dts/tasks/sqltask"
_MAX_DEPTH = 4

MANUAL_WHY = {
    "microsoft.scripttask": "a Script Task (C# or VB code): rebuild its logic as SQL or a stored procedure",
    "microsoft.filesystemtask": "a File System Task: move the files with the platform's storage tools",
    "microsoft.ftptask": "an FTP Task: move the files with the platform's storage tools",
    "microsoft.sendmailtask": "a Send Mail Task: use the platform's alerting or notification feature",
    "microsoft.expressiontask": "an Expression Task: a variable is set; use a parameter or a stored procedure variable",
    "microsoft.bulkinserttask": "a Bulk Insert Task: load the file with COPY INTO (Snowflake) or COPY INTO / OPENROWSET (Fabric)",
    "stock:forloop": "a For Loop: use a stored procedure with a loop",
    "stock:foreachloop": "a Foreach Loop: use a stored procedure with a cursor or a set-based statement",
}


def _q(tag: str, ns: str = DTS) -> str:
    return f"{{{ns}}}{tag}"


def _attr(el: ET.Element, name: str, ns: str = DTS) -> str:
    return el.get(_q(name, ns)) or ""


class Unsupported(Exception):
    pass


# SSIS expression functions that mean the same in T-SQL (the arguments stay as they are)
_SAME = {"TRIM": "TRIM", "LTRIM": "LTRIM", "RTRIM": "RTRIM", "LOWER": "LOWER", "UPPER": "UPPER", "LEN": "LEN", "SUBSTRING": "SUBSTRING",
         "REPLACE": "REPLACE", "ABS": "ABS", "ROUND": "ROUND", "YEAR": "YEAR", "MONTH": "MONTH", "DAY": "DAY", "GETDATE": "GETDATE",
         "GETUTCDATE": "GETUTCDATE", "CEILING": "CEILING", "FLOOR": "FLOOR", "REPLACENULL": "COALESCE", "LEFT": "LEFT", "RIGHT": "RIGHT",
         "REVERSE": "REVERSE", "SQRT": "SQRT", "POWER": "POWER"}
_TOKEN = re.compile(r'''\s*(?:(?P<str>"(?:[^"\\]|\\.)*")|(?P<num>\d+(?:\.\d+)?)|(?P<id>[A-Za-z_][A-Za-z0-9_]*)|(?P<op>==|!=|&&|\|\||[-+*/%(),<>=!]))''')


def expression_to_sql(expr: str, columns: set[str]) -> str:
    """A SSIS (Derived Column) expression as T-SQL. Only what is certain is converted: a column of the source, a number, a string,
    + - * / %, comparisons, AND/OR/NOT and the functions in _SAME, FINDSTRING(s, x, 1) and ISNULL(x). Anything else raises Unsupported."""
    cols = {c.lower(): c for c in columns}
    out: list[str] = []
    pos = 0
    text = expr.strip()
    depth = 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise Unsupported(f"'{text[pos:pos + 12].strip()}' is not something WishBridge reads in an expression")
        pos = m.end()
        if m.group("str") is not None:
            raw = m.group("str")[1:-1]
            if "\\" in raw:
                raise Unsupported("a string with an escape sequence")
            out.append("'" + raw.replace("'", "''") + "'")
        elif m.group("num") is not None:
            out.append(m.group("num"))
        elif m.group("id") is not None:
            word, nxt = m.group("id"), text[pos:].lstrip()[:1]
            if nxt == "(":
                up = word.upper()
                if up == "FINDSTRING":
                    out.append("@@FIND")
                elif up == "ISNULL":
                    out.append("@@ISNULL")
                elif up in _SAME:
                    out.append(_SAME[up])
                else:
                    raise Unsupported(f"the function {word}()")
            elif word.upper() in ("TRUE", "FALSE", "NULL"):
                out.append(word.upper() if word.upper() == "NULL" else ("1" if word.upper() == "TRUE" else "0"))
            elif word.lower() in cols:
                out.append(cols[word.lower()])
            else:
                raise Unsupported(f"'{word}' is not a column of the source query")
        else:
            op = m.group("op")
            if op in ("?", ":"):
                raise Unsupported("a conditional (? :) expression")
            if op == "(":
                depth += 1
            elif op == ")":
                depth -= 1
            out.append({"==": "=", "!=": "<>", "&&": " AND ", "||": " OR ", "!": " NOT "}.get(op, op))
    if depth != 0:
        raise Unsupported("unbalanced brackets")
    if "?" in text or " : " in text:
        raise Unsupported("a conditional (? :) expression")
    sql = _concat("".join(out))
    sql = re.sub(r"(?<=[\w)])(?=@@)", " ", sql)
    # FINDSTRING(s, x, 1) -> CHARINDEX(x, s): only the first occurrence has the same meaning
    while "@@FIND(" in sql:
        i = sql.index("@@FIND(")
        args, end = _split_args(sql, i + len("@@FIND("))
        if len(args) != 3 or args[2].strip() != "1":
            raise Unsupported("FINDSTRING for an occurrence other than the first")
        sql = f"{sql[:i]}CHARINDEX({args[1].strip()}, {args[0].strip()}){sql[end:]}"
    while "@@ISNULL(" in sql:
        i = sql.index("@@ISNULL(")
        args, end = _split_args(sql, i + len("@@ISNULL("))
        if len(args) != 1:
            raise Unsupported("ISNULL with more than one argument")
        sql = f"{sql[:i]}({args[0].strip()} IS NULL){sql[end:]}"
    return sql


_STRING_START = re.compile(r"^\s*(?:'|(?:TRIM|LTRIM|RTRIM|LOWER|UPPER|SUBSTRING|LEFT|RIGHT|REPLACE|REVERSE)\s*\()", re.I)


def _concat(sql: str) -> str:
    """`a + ' ' + b` on text is CONCAT(a, ' ', b): Snowflake does not add text with +. Only the top level is read; text added inside a call is refused."""
    parts, depth, cur, quote = [], 0, [], False
    for ch in sql:
        if ch == "'":
            quote = not quote
        if not quote:
            depth += (ch == "(") - (ch == ")")
            if ch == "+" and depth == 0:
                parts.append("".join(cur))
                cur = []
                continue
        cur.append(ch)
    parts.append("".join(cur))
    if len(parts) > 1 and any(_STRING_START.match(x) for x in parts):
        sql = "CONCAT(" + ", ".join(x.strip() for x in parts) + ")"
    elif re.search(r"'\s*\+|\+\s*'", sql):
        raise Unsupported("text added with + inside a function")
    return sql


def _split_args(sql: str, start: int) -> tuple[list[str], int]:
    """The arguments of a call whose '(' is just before `start`, and the index after its ')'."""
    depth, args, cur, i, quote = 1, [], [], start, False
    while i < len(sql):
        ch = sql[i]
        if ch == "'":
            quote = not quote
        if not quote:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    args.append("".join(cur))
                    return args, i + 1
            elif ch == "," and depth == 1:
                args.append("".join(cur))
                cur = []
                i += 1
                continue
        cur.append(ch)
        i += 1
    raise Unsupported("unbalanced brackets")


def _strip_bracket(name: str) -> str:
    return name.replace("[", "").replace("]", "").replace('"', "").strip()


def _norm_ref(ref: str) -> str:
    return ref.strip()


def _connections(root: ET.Element) -> dict[str, dict[str, str]]:
    """connection manager (by ref id and by name) -> {name, server, database}."""
    out: dict[str, dict[str, str]] = {}
    for cm in root.iter(_q("ConnectionManager")):
        name = _attr(cm, "ObjectName")
        if not name:
            continue
        conn_str = ""
        for inner in cm.iter(_q("ConnectionManager")):
            conn_str = _attr(inner, "ConnectionString") or conn_str
        parts = {k.strip().lower(): v.strip() for k, _, v in (p.partition("=") for p in conn_str.split(";") if "=" in p)}
        info = {"name": name, "server": parts.get("data source", parts.get("server", "")).lower(),
                "database": parts.get("initial catalog", parts.get("database", "")).lower()}
        out[name] = info
        out[_attr(cm, "refId")] = info
        out[_attr(cm, "DTSID")] = info
    return out


def _props(component: ET.Element) -> dict[str, str]:
    return {p.get("name", ""): (p.text or "") for p in component.findall("./properties/property")}


def _conn_of(component: ET.Element, conns: dict[str, dict[str, str]]) -> dict[str, str]:
    for c in component.findall("./connections/connection"):
        for key in (c.get("connectionManagerRefId"), c.get("connectionManagerID")):
            if key and key in conns:
                return conns[key]
    return {}


def _data_flow(task: ET.Element, name: str, conns: dict[str, dict[str, str]]) -> Step:
    pipeline = next(task.iter("pipeline"), None)
    if pipeline is None:
        return Step(name, "DataFlow", MANUAL, note="the data flow could not be read")
    comps = pipeline.findall("./components/component")
    kinds = [(c.get("componentClassID") or "", c.get("name") or "") for c in comps]
    sources = [c for c in comps if (c.get("componentClassID") or "").endswith(("OLEDBSource", "ADONETSource"))]
    dests = [c for c in comps if (c.get("componentClassID") or "").endswith(("OLEDBDestination", "ADONETDestination"))]
    derived_comps = [c for c in comps if (c.get("componentClassID") or "").endswith("DerivedColumn")]
    others = [f"{n} ({cid.split('.')[-1]})" for cid, n in kinds
              if cid not in {c.get("componentClassID") for c in sources + dests} or (cid.endswith("DerivedColumn") and False)]
    others = [o for o in others if "(DerivedColumn)" not in o]
    if len(sources) != 1 or len(dests) != 1:
        return Step(name, "DataFlow", MANUAL,
                    note=f"a data flow with {len(sources)} source(s) and {len(dests)} destination(s) ({', '.join(f'{n} ({c.split(chr(46))[-1]})' for c, n in kinds)}): rebuild it as SQL")
    src, dst = sources[0], dests[0]
    sp, dp = _props(src), _props(dst)
    query = (sp.get("SqlCommand") or "").strip()
    table = _strip_bracket(sp.get("OpenRowset") or "")
    sink = _strip_bracket(dp.get("OpenRowset") or "")
    # the column mapping: the destination's input columns point at the source's output columns (lineage ids)
    ext = {e.get("refId") or e.get("id"): e.get("name") for e in dst.iter("externalMetadataColumn")}
    out_cols = {c.get("lineageId"): c.get("name") for c in src.iter("outputColumn")}
    mapping = []
    derived: dict[str, tuple[str, str]] = {}  # lineage id of a Derived Column output -> (name, SSIS expression)
    for comp in derived_comps:
        for oc in comp.iter("outputColumn"):
            expr = next((p.text or "" for p in oc.findall("./properties/property") if p.get("name") == "FriendlyExpression"), "")
            derived[oc.get("lineageId") or ""] = (oc.get("name") or "", expr)
    items: list[tuple[str, str]] = []  # (SQL expression, destination column), in the order of the destination's mapping
    problem = ""
    for ic in dst.iter("inputColumn"):
        s_name = out_cols.get(ic.get("lineageId")) or ic.get("cachedName")
        d_name = ext.get(ic.get("externalMetadataColumnId")) or ic.get("cachedName")
        if not d_name:
            continue
        lin = ic.get("lineageId") or ""
        if lin in derived:
            nm, expr = derived[lin]
            try:
                items.append((expression_to_sql(expr, set(out_cols.values())), d_name))
            except Unsupported as e:
                problem = problem or f"the expression of '{nm}' ({' '.join(expr.split())[:80]}) cannot be read automatically: {e}"
                items.append(("", d_name))
        elif lin in out_cols or not derived_comps:
            items.append((out_cols.get(lin) or s_name or "", d_name))
        else:
            problem = problem or f"the column '{d_name}' comes from a step WishBridge does not read"
            items.append(("", d_name))
        if s_name:
            mapping.append((s_name, d_name))
    s_conn, d_conn = _conn_of(src, conns), _conn_of(dst, conns)
    same_db = bool(s_conn and d_conn and s_conn.get("server") == d_conn.get("server") and s_conn.get("database") == d_conn.get("database"))
    spec = {"query": query, "source_table": table if not query else "", "sink_table": sink, "path": "", "format": "", "header": "1",
            "mapping": mapping, "same_db": same_db, "source_connection": s_conn.get("name", ""), "target_connection": d_conn.get("name", "")}
    if derived_comps and not others and not problem and items and (query or table):
        base = query.rstrip().rstrip(";") if query else f"SELECT * FROM {table}"
        select = "SELECT " + ", ".join(f"{e} AS [{d}]" for e, d in items) + f"\nFROM (\n{base}\n) AS src"
        spec.update({"query": select, "source_table": "", "columns": [d for _, d in items], "converted_expressions": len(derived_comps)})
        return Step(name, "DataFlow", COPY, copy=spec)
    if others or problem:
        others = others or [f"{c.get('name')} (DerivedColumn)" for c in derived_comps]
        step = Step(name, "DataFlow", MANUAL, copy=spec,
                    note=(problem + ". " if problem else f"a data flow with transformations ({', '.join(others)}): rebuild them as SQL. ") + "It reads "
                         + (f"the query: {' '.join(query.split())[:200]}" if query else f"the table {table}") + f" and writes {sink or 'a table'}")
        return step
    if not sink or not (query or table):
        return Step(name, "DataFlow", MANUAL, copy=spec, note="the source or the destination of the data flow is not a plain table or query: rebuild it as SQL")
    if mapping and (query or table):  # name the columns, so the order of the query does not matter
        base = query.rstrip().rstrip(";") if query else f"SELECT * FROM {table}"
        spec.update({"query": "SELECT " + ", ".join(f"[{s}] AS [{d}]" for s, d in mapping) + f"\nFROM (\n{base}\n) AS src",
                     "source_table": "", "columns": [d for _, d in mapping]})
    return Step(name, "DataFlow", COPY, copy=spec)


def _sql_task(task: ET.Element, name: str) -> Step:
    data = next(task.iter(_q("SqlTaskData", SQLT)), None)
    if data is None:
        return Step(name, "ExecuteSQL", MANUAL, note="the Execute SQL Task could not be read")
    source_type = data.get(_q("SqlStatementSourceType", SQLT)) or "DirectInput"
    text = data.get(_q("SqlStatementSource", SQLT)) or ""
    if source_type.lower() != "directinput":
        return Step(name, "ExecuteSQL", MANUAL, note=f"the SQL comes from a {source_type.lower()}, not typed in the task: copy it into SQL by hand")
    params = list(data.iter(_q("ParameterBinding", SQLT)))
    why = []
    if params or re.search(r"\?(?=[\s,)]|$)", re.sub(r"'[^']*'", "", text)):
        why.append(f"it takes {len(params) or 'some'} parameter(s) ({'?' }): give the values in the SQL or pass them to a stored procedure")
    if "@[" in text or "User::" in text:
        why.append("it uses a package variable")
    if why:
        return Step(name, "ExecuteSQL", MANUAL, sql=[text], note="the SQL " + "; ".join(why))
    result_type = data.get(_q("ResultType", SQLT)) or ""
    step = Step(name, "ExecuteSQL", SQL, sql=[text])
    if result_type and result_type not in ("ResultSetType_None", "None"):
        step.note = "it returns a result set that a later task reads: check that nothing depends on it"
    return step


def parse(text: str, name: str, resolve: Callable[[str], str | None] | None = None, _depth: int = 0) -> Pipeline | None:
    """The package as steps in order; None when the text is not an SSIS package. `resolve(file name)` gives the text of another package."""
    try:
        root = ET.fromstring(text.lstrip("\ufeff").encode("utf-8") if isinstance(text, str) else text)
    except ET.ParseError:
        return None
    if root.tag != _q("Executable"):
        return None
    conns = _connections(root)
    steps: list[Step] = []
    used: set[str] = set()

    def unique(base: str) -> str:
        n, cand = 1, base
        while cand in used:
            n += 1
            cand = f"{base}_{n}"
        used.add(cand)
        return cand

    def walk(container: ET.Element, prefix: str, depth: int) -> tuple[list[str], list[str]]:
        """(the steps with nothing before them, the steps with nothing after them) of a container's tasks; appends the steps."""
        execs = {}
        for holder in container.findall(_q("Executables")):
            for ex in holder.findall(_q("Executable")):
                execs[_attr(ex, "refId")] = ex
        first: dict[str, list[str]] = {}
        last: dict[str, list[str]] = {}
        for ref, ex in execs.items():
            kind = _attr(ex, "CreationName") or _attr(ex, "ExecutableType")
            nm = _attr(ex, "ObjectName") or ref.rsplit("\\", 1)[-1]
            label = f"{prefix}{nm}"
            low = kind.lower()
            if low in ("stock:sequence",) or (low.startswith("stock:") and low not in ("stock:forloop", "stock:foreachloop")):
                f, l = walk(ex, f"{label}.", depth)
                first[ref], last[ref] = f, l
                continue
            if "executepackagetask" in low:
                pkg = ""
                for el in ex.iter():
                    if el.tag.endswith("PackageName") and el.text:
                        pkg = el.text.strip()
                child_text = resolve(pkg) if (resolve and pkg and depth < _MAX_DEPTH) else None
                child = parse(child_text, pkg.rsplit(".", 1)[0], resolve, depth + 1) if child_text else None
                if child and child.steps:
                    inner = {s.name: unique(f"{label}.{s.name}") for s in child.steps}
                    for s in child.steps:
                        s.waits_for = [inner[w] for w in s.waits_for if w in inner]
                        s.name = inner[s.name]
                        steps.append(s)
                    first[ref] = [s.name for s in child.steps if not s.waits_for]
                    waited = {w for s in child.steps for w in s.waits_for}
                    last[ref] = [s.name for s in child.steps if s.name not in waited]
                    continue
                step = Step(unique(label), "ExecutePackage", MANUAL, note=f"it runs the package {pkg or '(unnamed)'}, which is not in the project: convert that package and call it")
            elif "executesqltask" in low:
                step = _sql_task(ex, unique(label))
            elif low.endswith("pipeline"):
                step = _data_flow(ex, unique(label), conns)
            else:
                step = Step(unique(label), kind.split(".")[-1] or "Task", MANUAL, note=MANUAL_WHY.get(low, f"a '{kind}' has no automatic conversion"))
            if _attr(ex, "Disabled").lower() == "true":
                step.note = (step.note + "; " if step.note else "") + "the task is disabled in the package"
            if ex.find(_q("PropertyExpression")) is not None:
                step.note = (step.note + "; " if step.note else "") + "a property of the task is set by an expression: check the values"
            steps.append(step)
            first[ref], last[ref] = [step.name], [step.name]
        by_name = {s.name: s for s in steps}
        has_pred: set[str] = set()
        has_succ: set[str] = set()
        for pc in container.iter(_q("PrecedenceConstraint")):
            a, b = _attr(pc, "From"), _attr(pc, "To")
            if a not in execs or b not in execs:
                continue
            for n in first[b]:
                by_name[n].waits_for += [x for x in last[a] if x not in by_name[n].waits_for]
            value = _attr(pc, "Value")
            expr = _attr(pc, "Expression")
            if value in ("1", "2") or expr:
                for n in first[b]:
                    by_name[n].note = (by_name[n].note + "; " if by_name[n].note else "") + (
                        f"it runs after '{a.rsplit(chr(92), 1)[-1]}' {'fails' if value == '1' else 'finishes, success or not' if value == '2' else 'when ' + expr}: Snowflake tasks and procedures run it only on success")
            has_pred.add(b)
            has_succ.add(a)
        firsts = [n for r in execs for n in first[r] if r not in has_pred]
        lasts = [n for r in execs for n in last[r] if r not in has_succ]
        return firsts, lasts

    walk(root, "", _depth)
    return Pipeline(name, steps)
