"""A Snowflake Scripting procedure written as a T-SQL stored procedure (Microsoft Fabric).

Converted: parameters and their types, DECLARE and LET with a type, `:variable` references, `x := value`, IF / ELSEIF / ELSE,
RETURN (becomes a one-row SELECT), CALL (becomes EXEC) and every plain SQL statement (translated by the caller).
Everything else - loops, cursors, RESULTSET, EXECUTE IMMEDIATE, EXCEPTION blocks, SELECT ... INTO, RETURN TABLE - raises Unsupported
and the procedure stays for hand work: a half-converted program would be worse than none.
"""

from __future__ import annotations

import re
from typing import Callable


class Unsupported(Exception):
    pass


_HEAD = re.compile(
    r"^\s*create\s+(?:or\s+replace\s+)?procedure\s+(?P<name>[\w.\"$]+)\s*\((?P<params>.*?)\)\s*returns\s+(?P<returns>[^\n]+?)\s*"
    r"(?:language\s+sql\s*)?(?:execute\s+as\s+\w+\s*)?(?:called\s+on\s+null\s+input\s*)?as\s*(?:\$\$|')(?P<body>.*?)(?:\$\$|')\s*;?\s*$", re.I | re.S)
_UNSUPPORTED = re.compile(r"\b(FOR|WHILE|LOOP|REPEAT|CURSOR|RESULTSET|EXECUTE\s+IMMEDIATE|EXCEPTION|RAISE|TABLE\s*\(|CASE\s+\w*\s*WHEN\s+.*THEN\s*$)\b", re.I)


def _split_top(text: str, sep: str = ",") -> list[str]:
    parts, depth, cur, quote = [], 0, [], False
    for ch in text:
        if ch == "'":
            quote = not quote
        if not quote:
            depth += (ch == "(") - (ch == ")")
            if ch == sep and depth == 0:
                parts.append("".join(cur))
                cur = []
                continue
        cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur))
    return parts


def _tsql_type(text: str) -> str:
    from sqlglot import exp, parse_one

    text = text.strip()
    try:
        dt = exp.DataType.build(text, dialect="snowflake")
        out = dt.sql(dialect="tsql")
    except Exception as e:  # noqa: BLE001
        raise Unsupported(f"the type {text}") from e
    if re.fullmatch(r"(N?VARCHAR|N?CHAR)", out, re.I):
        out = "VARCHAR(MAX)"
    if out.upper() in ("VARIANT", "OBJECT", "ARRAY", "SQL_VARIANT") or "VARIANT" in out.upper():
        raise Unsupported(f"the type {text} has no equivalent")
    return out


def _statements(body: str) -> list[str]:
    out, cur, quote, depth = [], [], False, 0
    lines = [re.sub(r"--[^'\n]*$", "", l) for l in body.splitlines()]
    for ch in "\n".join(lines):
        if ch == "'":
            quote = not quote
        if ch == ";" and not quote:
            out.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if "".join(cur).strip():
        out.append("".join(cur).strip())
    return [s for s in out if s]


def convert(text: str, schema: str, translate_sql: Callable[[str], str]) -> tuple[str, list[str]]:
    """(the T-SQL procedure, notes). `translate_sql(stmt)` writes one plain Snowflake SQL statement as T-SQL (or raises)."""
    m = _HEAD.match(text.strip())
    if not m:
        raise Unsupported("the procedure header was not understood")
    if re.search(r"returns\s+table", m.group("returns"), re.I):
        raise Unsupported("a procedure that returns a table")
    notes: list[str] = []
    name = m.group("name").replace('"', "").split(".")[-1]
    full = f"{schema}.{name}" if schema else name
    variables: dict[str, str] = {}
    params = []
    for p in _split_top(m.group("params")):
        p = p.strip()
        if not p:
            continue
        pm = re.match(r"(\w+)\s+(.+?)(?:\s+default\s+(.+))?$", p, re.I | re.S)
        if not pm:
            raise Unsupported(f"the parameter '{p}'")
        pname, ptype = pm.group(1).upper(), _tsql_type(pm.group(2))
        variables[pname] = ptype
        params.append(f"@{pname} {ptype}" + (f" = {pm.group(3).strip()}" if pm.group(3) else ""))

    body = m.group("body").strip()
    body = re.sub(r"^\s*declare\b", "", body, count=0, flags=re.I) if re.match(r"\s*declare\b", body, re.I) else body
    stmts = _statements(body)
    out: list[str] = []
    depth_if = 0

    def bind(sql: str) -> str:
        def rep(mm: re.Match) -> str:
            n = mm.group(1).upper()
            if n not in variables:
                raise Unsupported(f"the variable :{mm.group(1)} is not declared")
            return f"wbvar_{n}"
        return re.sub(r"(?<![:\w]):(\w+)", rep, sql)

    def unbind(sql: str) -> str:
        return re.sub(r"wbvar_(\w+)", lambda mm: "@" + mm.group(1).upper(), sql, flags=re.I)

    def expr(e: str) -> str:
        done = " ".join(translate_sql("SELECT " + bind(e.strip())).split()).rstrip(";")
        return unbind(done[len("SELECT"):].strip()).replace("( ", "(").replace(" )", ")")

    def one(raw: str) -> None:
        nonlocal depth_if
        s = re.sub(r"^\s*begin\b\s*", "", raw.strip(), flags=re.I)
        if not s or s.upper() == "BEGIN":
            return
        if s.upper() == "END":
            return
        if re.match(r"end\s+if\b", s, re.I):
            depth_if -= 1
            out.append("END")
            return
        m_if = re.match(r"(if|elseif|elsif)\s*(.*?)\s*\bthen\b\s*(.*)$", s, re.I | re.S)
        if m_if:
            kind, cond, rest = m_if.group(1).upper(), m_if.group(2), m_if.group(3)
            c = expr(cond)
            if kind == "IF":
                depth_if += 1
                out.append(f"IF ({c})\nBEGIN")
            else:
                out.append(f"END\nELSE IF ({c})\nBEGIN")
            one(rest)
            return
        m_else = re.match(r"else\b\s*(.*)$", s, re.I | re.S)
        if m_else:
            out.append("END\nELSE\nBEGIN")
            one(m_else.group(1))
            return
        if _UNSUPPORTED.match(s) or re.match(r"(for|while|loop|repeat|let\s+\w+\s+cursor|let\s+\w+\s+resultset)\b", s, re.I):
            raise Unsupported(f"'{' '.join(s.split()[:3])}...' (a loop, cursor or similar)")
        m_dec = re.match(r"(?:let\s+)?(\w+)\s+([A-Za-z]+(?:\s*\([\d,\s]+\))?)\s*(?:(?:default|:=)\s*(.+))?$", s, re.I | re.S)
        if m_dec and m_dec.group(2).split("(")[0].strip().upper() in ("NUMBER", "INT", "INTEGER", "BIGINT", "VARCHAR", "STRING", "TEXT", "FLOAT", "DOUBLE", "BOOLEAN", "DATE", "TIMESTAMP", "DECIMAL", "NUMERIC", "CHAR", "TIMESTAMP_NTZ"):
            v, t = m_dec.group(1).upper(), _tsql_type(m_dec.group(2))
            variables[v] = t
            out.append(f"DECLARE @{v} {t};")
            if m_dec.group(3):
                out.append(f"SET @{v} = {expr(m_dec.group(3))};")
            return
        m_set = re.match(r"(?:let\s+)?(\w+)\s*:=\s*(.+)$", s, re.I | re.S)
        if m_set:
            v = m_set.group(1).upper()
            if v not in variables:
                raise Unsupported(f"the variable {v} has no declared type")
            out.append(f"SET @{v} = {expr(m_set.group(2))};")
            return
        m_ret = re.match(r"return\s+(.+)$", s, re.I | re.S)
        if m_ret:
            out.append(f"SELECT {expr(m_ret.group(1))} AS RESULT;\nRETURN;")
            notes.append("RETURN became a one-row SELECT named RESULT (a T-SQL procedure can only return a whole number)")
            return
        m_call = re.match(r"call\s+([\w.]+)\s*\((.*)\)$", s, re.I | re.S)
        if m_call:
            args = ", ".join(expr(a) for a in _split_top(m_call.group(2)))
            callee = m_call.group(1).split(".")[-1]
            out.append(f"EXEC {schema + '.' if schema else ''}{callee} {args}".rstrip() + ";")
            return
        if re.search(r"\binto\s+:", s, re.I) or re.match(r"(execute|show|describe|use|copy|put|get|list|remove|alter\s+session)\b", s, re.I):
            raise Unsupported(f"'{' '.join(s.split()[:3])}...' has no equivalent")
        try:
            out.append(unbind(translate_sql(bind(s))).rstrip().rstrip(";") + ";")
        except Unsupported:
            raise
        except Exception as e:  # noqa: BLE001
            raise Unsupported(f"a statement could not be translated: {str(e).splitlines()[0][:100]}") from e

    for st in stmts:
        one(st)
    if depth_if != 0:
        raise Unsupported("an IF block was not closed")
    inner = "\n".join(out).replace("\n", "\n    ")
    sql = f"CREATE OR ALTER PROCEDURE {full}" + (("\n    " + ",\n    ".join(params)) if params else "") + f"\nAS\nBEGIN\n    {inner}\nEND;"
    return sql, notes
