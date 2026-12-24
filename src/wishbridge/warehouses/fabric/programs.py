"""Stored procedures and functions: T-SQL -> Snowflake Scripting / SQL functions.

A translator cannot be trusted with a program the way it can with a query, so this converter takes only what it fully
understands - and says plainly why when it does not (the program is then left as a comment for a person):

  procedure   parameters, DECLARE, SET, INSERT / UPDATE / DELETE / MERGE / SELECT, EXEC, IF / ELSE, WHILE,
              BEGIN ... END, BEGIN TRAN / COMMIT / ROLLBACK, RETURN, PRINT (dropped)
  function    scalar functions whose body is one RETURN expression

Anything else (cursors, TRY / CATCH, dynamic SQL, temp tables, SELECT @x = ...) is not converted.
Every converted program is a "review it" result, never "ready".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable


class Unsupported(Exception):
    """The program uses something this converter does not handle: the message says what."""


@dataclass
class Tok:
    text: str
    up: str
    start: int
    end: int


_HEAD = re.compile(
    r"^\s*create\s+(?:or\s+alter\s+)?(?P<kind>procedure|proc|function)\s+(?P<name>[\w\.\[\]\"]+)\s*(?P<rest>.*)$", re.I | re.S)

_STATEMENT_WORDS = {"DECLARE", "SET", "INSERT", "UPDATE", "DELETE", "MERGE", "SELECT", "EXEC", "EXECUTE", "RETURN", "PRINT",
                    "IF", "WHILE", "BEGIN", "COMMIT", "ROLLBACK", "WITH", "TRUNCATE", "CREATE", "DROP", "ALTER", "THROW", "RAISERROR"}
_NOT_YET = {"CURSOR": "a cursor", "TRY": "TRY / CATCH", "CATCH": "TRY / CATCH", "OPEN": "a cursor", "FETCH": "a cursor",
            "RAISERROR": "RAISERROR", "THROW": "THROW", "GOTO": "GOTO", "WAITFOR": "WAITFOR"}


_TOKEN = re.compile(r"""
    (?P<ws>\s+) | (?P<lc>--[^\n]*) | (?P<bc>/\*.*?\*/)
  | (?P<str>N?'(?:[^']|'')*') | (?P<qid>\[[^\]]*\]|"[^"]*")
  | (?P<word>[A-Za-z_\#][\w\$\#]*) | (?P<num>\d+(?:\.\d+)?) | (?P<other>.)""", re.X | re.S)


def _tokens(text: str) -> list[Tok]:
    """Words, strings and punctuation with their place in the text (comments and blanks left out)."""
    out = []
    for m in _TOKEN.finditer(text):
        if m.lastgroup in ("ws", "lc", "bc"):
            continue
        out.append(Tok(m.group(), m.group().upper(), m.start(), m.end()))
    return out


def _slice(text: str, toks: list[Tok]) -> str:
    return text[toks[0].start:toks[-1].end].strip() if toks else ""


def _split_params(text: str) -> list[tuple[str, str, str]]:
    """'@A INT, @B VARCHAR(10) = 'x'' -> [(A, 'INT', ''), (B, 'VARCHAR(10)', "'x'")]."""
    text = text.strip()
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1]
    if not text.strip():
        return []
    parts, depth, cur = [], 0, ""
    for ch in text:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    out = []
    for p in parts:
        m = re.match(r"\s*@(\w+)\s+(?:AS\s+)?([A-Za-z_][\w]*(?:\s*\([^)]*\))?)\s*(?:=\s*(.+?))?\s*(?:OUT|OUTPUT|READONLY)?\s*$", p.strip(), re.S | re.I)
        if not m:
            raise Unsupported(f"the parameter '{p.strip()[:40]}' cannot be read")
        if re.search(r"\b(OUT|OUTPUT)\s*$", p.strip(), re.I):
            raise Unsupported("an OUTPUT parameter (Snowflake procedures return a value instead)")
        out.append((m.group(1), m.group(2), (m.group(3) or "").strip()))
    return out


def _type(sql_type: str, write: str) -> str:
    import sqlglot

    node = sqlglot.parse_one(f"CAST(NULL AS {sql_type})", read="tsql")
    return node.args["to"].sql(dialect=write)


@dataclass
class _Ctx:
    text: str
    toks: list[Tok]
    write: str
    schema: str
    translate: Callable[[str], str]  # one SQL statement (T-SQL text) -> target SQL text, or raises Unsupported
    variables: set[str] = field(default_factory=set)
    declares: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    i: int = 0

    # -- helpers
    def peek(self, n: int = 0) -> Tok | None:
        return self.toks[self.i + n] if self.i + n < len(self.toks) else None

    def at(self, *words: str) -> bool:
        t = self.peek()
        return bool(t and t.up in words)

    def variables_in(self, sql: str, colon: bool) -> str:
        def sub(m: re.Match) -> str:
            name = m.group(1)
            if name.lower() in self.variables:
                return (":" if colon else "") + name
            raise Unsupported(f"the variable @{name} is not declared in the program")
        return re.sub(r"(?<![\w@$])[@$](\w+)", sub, sql)

    def sql(self, text: str) -> str:
        """A SQL statement of the body in the target dialect; variables become :name."""
        return self.variables_in(self.translate(text), colon=True)

    def expr(self, text: str) -> str:
        """An expression (IF / WHILE condition, right side of SET) in the target dialect, variables bare."""
        import sqlglot

        try:
            node = sqlglot.parse_one(f"SELECT {text}", read="tsql")
            out = node.sql(dialect=self.write)
        except Exception as e:  # noqa: BLE001
            raise Unsupported(f"the expression '{text[:50]}' cannot be translated ({str(e).splitlines()[0][:80]})") from None
        return self.variables_in(re.sub(r"^SELECT\s+", "", out, flags=re.I).replace("\n", " "), colon=False)

    # -- statements
    def statement_text(self) -> list[Tok]:
        """Tokens of one plain statement: up to the ; or the start of the next statement at the same level."""
        start = self.i
        depth = 0
        while self.i < len(self.toks):
            t = self.toks[self.i]
            if t.text == "(":
                depth += 1
            elif t.text == ")":
                depth -= 1
            elif t.text == ";" and depth == 0:
                break
            self.i += 1
        taken = self.toks[start:self.i]
        if self.i < len(self.toks):
            self.i += 1  # the ;
        elif taken:
            raise Unsupported("a statement has no ';' at its end (add the semicolons in the source and convert again)")
        return taken

    def block(self, until: tuple[str, ...] = ("END",)) -> list[str]:
        out: list[str] = []
        while self.i < len(self.toks) and not self.at(*until):
            out.extend(self.one())
        return out

    def body_of(self) -> list[str]:
        """The statements after IF (...) / ELSE / WHILE (...): one statement or a BEGIN ... END block."""
        if self.at("BEGIN") and not self._is_transaction():
            self.i += 1
            inner = self.block(("END",))
            if not self.at("END"):
                raise Unsupported("a BEGIN has no matching END")
            self.i += 1
            if self.at(";"):
                self.i += 1
            return inner
        return self.one()

    def _is_transaction(self) -> bool:
        n = self.peek(1)
        return bool(n and n.up in ("TRAN", "TRANSACTION", "DISTRIBUTED"))

    def one(self) -> list[str]:
        t = self.peek()
        if t is None:
            return []
        if t.text == ";":
            self.i += 1
            return []
        w = t.up
        if w in _NOT_YET:
            raise Unsupported(_NOT_YET[w])
        if w == "BEGIN":
            if self._is_transaction():
                self.i += 2
                if self.at(";"):
                    self.i += 1
                return ["BEGIN TRANSACTION;"]
            return self.body_of()
        if w in ("COMMIT", "ROLLBACK"):
            self.i += 1
            if self.at("TRAN", "TRANSACTION"):
                self.i += 1
            if self.at(";"):
                self.i += 1
            return [f"{w};"]
        if w == "DECLARE":
            return self.declare()
        if w == "SET":
            return self.set_()
        if w == "IF":
            return self.if_()
        if w == "WHILE":
            return self.while_()
        if w == "RETURN":
            self.i += 1
            toks = self.statement_text()
            if toks:
                raise Unsupported("RETURN with a value (a procedure here returns text, not a number)")
            return ["RETURN 'Done';"]
        if w == "PRINT":
            self.statement_text()
            self.notes.append("PRINT statements were left out (Snowflake procedures have no console)")
            return []
        if w in ("EXEC", "EXECUTE"):
            return self.exec_()
        if w in ("INSERT", "UPDATE", "DELETE", "MERGE", "SELECT", "WITH", "TRUNCATE"):
            toks = self.statement_text()
            text = _slice(self.text, toks)
            if w == "SELECT" and re.match(r"(?is)select\s+@\w+\s*=", text):
                raise Unsupported("SELECT @variable = ... (use SET @variable = (SELECT ...))")
            if re.search(r"(?i)#\w+|\bexec(ute)?\s*\(|\bsp_executesql\b", text):
                raise Unsupported("a temporary table or dynamic SQL")
            return [self.sql(text).rstrip(";").rstrip() + ";"]
        raise Unsupported(f"the statement starting with '{t.text}'")

    def declare(self) -> list[str]:
        self.i += 1
        toks = self.statement_text()
        text = _slice(self.text, toks)
        if "TABLE" in [t.up for t in toks] or text.count("@") > 1 and "," in text.split("=")[0]:
            raise Unsupported("a table variable, or several variables in one DECLARE")
        m = re.match(r"(?is)@(\w+)\s+(?:AS\s+)?([A-Za-z_]\w*(?:\s*\([^)]*\))?)\s*(?:=\s*(.+))?$", text)
        if not m:
            raise Unsupported(f"the declaration '{text[:40]}'")
        name, typ, default = m.group(1), m.group(2), (m.group(3) or "").strip()
        self.variables.add(name.lower())
        line = f"{name} {_type(typ, self.write)}"
        if default:
            line += f" DEFAULT {self.expr(default)}"
        self.declares.append(line + ";")
        return []

    def set_(self) -> list[str]:
        self.i += 1
        toks = self.statement_text()
        text = _slice(self.text, toks)
        m = re.match(r"(?is)@(\w+)\s*=\s*(.+)$", text)
        if not m:
            raise Unsupported(f"the statement 'SET {text[:40]}'")
        if m.group(1).lower() not in self.variables:
            raise Unsupported(f"the variable @{m.group(1)} is not declared in the program")
        right = m.group(2).strip()
        if right.startswith("(") and re.match(r"(?is)\(\s*select\b", right):
            return [f"{m.group(1)} := ({self.sql(right[1:-1]).rstrip(';').rstrip()});"]
        return [f"{m.group(1)} := {self.expr(right)};"]

    def exec_(self) -> list[str]:
        self.i += 1
        toks = self.statement_text()
        text = _slice(self.text, toks)
        m = re.match(r"(?is)([\w\.\[\]]+)\s*(.*)$", text)
        if not m or m.group(1).lower() in ("sp_executesql",) or text.startswith("("):
            raise Unsupported("dynamic SQL")
        args = []
        for a in [x.strip() for x in m.group(2).split(",") if x.strip()]:
            if re.match(r"(?i)@\w+\s*=", a):
                a = a.split("=", 1)[1].strip()
            if re.search(r"(?i)\boutput?\b", a):
                raise Unsupported("an OUTPUT argument")
            args.append(self.expr(a))
        name = m.group(1).replace("[", "").replace("]", "")
        name = f"{self.schema}.{name.split('.')[-1]}" if self.schema else name
        return [f"CALL {name}({', '.join(args)});"]

    def condition(self) -> str:
        """Tokens of an IF / WHILE condition: up to the first token that starts a statement at depth 0."""
        start = self.i
        depth = 0
        while self.i < len(self.toks):
            t = self.toks[self.i]
            if t.text == "(":
                depth += 1
            elif t.text == ")":
                depth -= 1
            elif depth == 0 and self.i > start and t.up in _STATEMENT_WORDS and self.toks[self.i - 1].up not in ("NOT", "AND", "OR", "EXISTS", "(", "IN", "=", "<", ">"):
                # SELECT inside EXISTS( is at depth > 0; at depth 0 a statement word ends the condition
                break
            self.i += 1
        cond = _slice(self.text, self.toks[start:self.i])
        if not cond:
            raise Unsupported("an empty condition")
        if re.search(r"(?i)\bexists\s*\(", cond):
            sql = self.variables_in(self.translate("SELECT " + cond), colon=True)
            return re.sub(r"(?is)^SELECT\s+", "", sql).rstrip(";").replace("\n", " ")
        return self.expr(cond)

    def if_(self) -> list[str]:
        self.i += 1
        cond = self.condition()
        then = self.body_of()
        out = [f"IF ({cond}) THEN"] + ["  " + l for l in then]
        if self.at("ELSE"):
            self.i += 1
            other = self.body_of()
            out += ["ELSE"] + ["  " + l for l in other]
        out.append("END IF;")
        return out

    def while_(self) -> list[str]:
        self.i += 1
        cond = self.condition()
        body = self.body_of()
        return [f"WHILE ({cond}) DO"] + ["  " + l for l in body] + ["END WHILE;"]


def convert(text: str, read: str, write: str, schema: str, translate_sql: Callable[[str], str]) -> tuple[str, list[str]]:
    """(the target SQL for one CREATE PROCEDURE / FUNCTION, notes). Raises Unsupported with the reason."""
    if read not in ("tsql", "fabric") or write != "snowflake":  # Fabric Warehouse SQL is T-SQL
        raise Unsupported(f"converting {read} programs to {write} is not available yet")
    text = re.sub(r"(?im)^[ \t]*GO[ \t]*$", "", text).strip().rstrip(";").strip()  # GO is the client tool's batch separator
    m = _HEAD.match(text)
    if not m:
        raise Unsupported("the CREATE statement cannot be read")
    kind = "function" if m.group("kind").lower() == "function" else "procedure"
    name = m.group("name").replace("[", "").replace("]", "").replace('"', "")
    base = name.split(".")[-1]
    full = f"{schema}.{base}" if schema else name
    rest = m.group("rest").strip()
    if kind == "procedure":
        return _procedure(text, full, rest, write, schema, translate_sql)
    return _function(full, rest, write, schema, translate_sql)


def _head_and_body(rest: str) -> tuple[str, str]:
    m = re.search(r"(?is)\bAS\b\s*(.*)$", rest)
    if not m:
        raise Unsupported("there is no AS before the body")
    return rest[:m.start()].strip(), m.group(1).strip()


def _procedure(whole: str, full: str, rest: str, write: str, schema: str, translate_sql: Callable[[str], str]) -> tuple[str, list[str]]:
    head, body = _head_and_body(rest)
    if re.search(r"(?i)\bWITH\s+(RECOMPILE|ENCRYPTION|EXECUTE)", head):
        raise Unsupported("procedure options (WITH ...)")
    params = _split_params(head)
    stripped = body.strip()
    if re.match(r"(?is)begin\b", stripped) and re.search(r"(?is)\bend\s*;?\s*$", stripped) and not re.match(r"(?is)begin\s+tran", stripped):
        inner = re.sub(r"(?is)^begin\b", "", stripped, count=1)
        inner = re.sub(r"(?is)\bend\s*;?\s*$", "", inner)
    else:
        inner = stripped
    ctx = _Ctx(inner, _tokens(inner), write, schema, translate_sql)
    for n, _t, _d in params:
        ctx.variables.add(n.lower())
    lines: list[str] = []
    while ctx.i < len(ctx.toks):
        if ctx.at("END"):
            raise Unsupported("an END without a BEGIN")
        lines.extend(ctx.one())
    pdecl = ", ".join(f"{n} {_type(t, write)}" for n, t, _d in params)
    defaults = [n for n, _t, d in params if d]
    notes = list(ctx.notes)
    if defaults:
        notes.append("default values of parameters are not kept: pass every argument (" + ", ".join(defaults) + ")")
    out = [f"CREATE OR REPLACE PROCEDURE {full}({pdecl})", "RETURNS VARCHAR", "LANGUAGE SQL", "AS", "$$"]
    if ctx.declares:
        out += ["DECLARE"] + ["  " + d for d in ctx.declares]
    out += ["BEGIN"] + ["  " + l for l in lines] + ["  RETURN 'Done';", "END;", "$$;"]
    return "\n".join(out) + "\n", notes


def _function(full: str, rest: str, write: str, schema: str, translate_sql: Callable[[str], str]) -> tuple[str, list[str]]:
    m = re.match(r"(?is)\((?P<params>.*?)\)\s*RETURNS\s+(?P<ret>[A-Za-z_]\w*(?:\s*\([^)]*\))?)\s*(?:WITH\s+[\w, ]+\s+)?AS\s*(?P<body>.*)$", rest)
    if not m:
        raise Unsupported("only scalar functions (RETURNS a single value) are converted")
    params = _split_params(m.group("params"))
    body = m.group("body").strip()
    b = re.match(r"(?is)begin\s+return\s+(?P<e>.+?)\s*;?\s*end\s*$", body) or re.match(r"(?is)return\s*(?P<e>.+?)\s*;?\s*$", body)
    if not b:
        raise Unsupported("the function body is more than one RETURN expression")
    import sqlglot

    expr = b.group("e").strip()
    try:
        node = sqlglot.parse_one(f"SELECT {expr}", read="tsql")
        from sqlglot import exp

        if schema:
            for t in node.find_all(exp.Table):
                if t.args.get("db") is not None:
                    t.set("db", exp.to_identifier(schema))
        sql = re.sub(r"^SELECT\s+", "", node.sql(dialect=write), flags=re.I).replace("\n", " ")
    except Exception as e:  # noqa: BLE001
        raise Unsupported(f"the expression cannot be translated ({str(e).splitlines()[0][:80]})") from None
    names = {n.lower() for n, _t, _d in params}

    def sub(mm: re.Match) -> str:
        if mm.group(1).lower() not in names:
            raise Unsupported(f"the variable @{mm.group(1)} is not a parameter")
        return mm.group(1)

    sql = re.sub(r"(?<![\w@$])[@$](\w+)", sub, sql)
    pdecl = ", ".join(f"{n} {_type(t, write)}" for n, t, _d in params)
    out = f"CREATE OR REPLACE FUNCTION {full}({pdecl})\nRETURNS {_type(m.group('ret'), write)}\nAS\n$$\n  {sql}\n$$;\n"
    return out, []
