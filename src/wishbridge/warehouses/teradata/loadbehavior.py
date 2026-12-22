"""Load behaviour: what the old ETL does with the data, found from its code, so the same can be done in Databricks.

For every code file that loads data it says:
  * the load pattern - full reload, append, upsert (update + insert) or incremental (only what is new or changed);
  * the evidence it found (TRUNCATE, MERGE, a "last run" date, change tracking, slowly changing dimension ...);
  * the "new since" column or variable it found, for an incremental load;
  * where the data comes from (database, linked server, flat file) and where it is written;
  * any timetable written in the code (SQL Server Agent, Informatica scheduler, cron).

It is a reading of the code, not a promise: the person can correct a pattern and name the key, and what they set is kept
when the analysis runs again. The old frequency usually lives in the scheduler, not in the code: the report says so.
"""

from __future__ import annotations

import re
from html import unescape
from typing import Any

from .config import ETL_SOURCES, ProjectConfig
from .sqltext import mask
from .staging import read_source, source_files
from .state import load_state, save_step

I = re.IGNORECASE
PATTERNS = {
    "full": "Full reload (empty the table, load everything)",
    "append": "Append (add rows, keep the old ones)",
    "upsert": "Upsert (update what exists, add what is new)",
    "incremental": "Incremental (only what is new or changed since the last run)",
    "window": "Recent window (delete and reload the last few days)",
    "unknown": "Not sure - please say",
}
_NAME = r"(?:\[[^\]]+\]|`[^`]+`|\"[^\"]+\"|[\w$#@]+)"
_QUALIFIED = rf"{_NAME}(?:\s*\.\s*{_NAME}){{0,3}}"

# (key, label, regex, scope). scope: "sql" = the SQL text, "raw" = the whole file (XML structure: component types), "both".
SIGNALS: list[tuple[str, str, re.Pattern, str]] = [
    ("truncate", "Empties the table first (TRUNCATE)", re.compile(r"\bTRUNCATE\s+TABLE\b|\bTRUNCATE_TARGET\b|Truncate\s+target\s+table", I), "both"),
    ("delete_all", "Deletes all rows first (DELETE without WHERE)", re.compile(rf"\bDELETE\s+(?:FROM\s+)?{_QUALIFIED}\s*(?:;|\n|$)", I), "sql"),
    ("window", "Deletes and reloads a recent window of days",
     re.compile(r"\bDELETE\b[^;]{0,200}?\bWHERE\b[^;]{0,200}?(?:DATEADD\s*\(\s*\w+\s*,\s*-\s*(\d+)|(?:GETDATE|SYSDATE|CURRENT_DATE|NOW)\s*\(?\)?\s*-\s*(\d+)|INTERVAL\s+'?(\d+)'?\s+DAY)", I | re.S), "sql"),
    ("merge", "Update and insert (MERGE)", re.compile(r"\bMERGE\s+(?:INTO\s+)?\S+|\bWHEN\s+MATCHED\b", I), "sql"),
    ("update_strategy", "Update strategy (insert or update by row)", re.compile(r"Update\s+Strategy|\bDD_UPDATE\b|UpdateStrategy", I), "raw"),
    ("insert", "Inserts rows", re.compile(r"\bINSERT\s+(?:INTO\s+)?\S+|OLEDBDestination|OLE DB Destination|\bTARGET\s+NAME|TARGET\s+Definition", I), "both"),
    ("watermark", "Uses a 'last run / last loaded' value",
     re.compile(r"(?:@|User::|\$\$)\w*(?:last|prev|max|since|from)\w*(?:run|load|extract|etl|modif|updat|change|date|time|dt|ts)\w*|"
                r"\b(?:last|prev)_(?:run|load|extract|etl)\w*|\bSETMAXVARIABLE\b|\bwatermark\b|\bhigh[_ ]?water", I), "both"),
    ("since_filter", "Filters on a modified / created date",
     re.compile(r"\bWHERE\b[^;]{0,200}?\b(\w*(?:modif|updat|creat|chang|load|insert)\w*(?:date|time|_dt|_ts|_at)\b)\s*(?:>=?|BETWEEN)", I | re.S), "sql"),
    ("cdc", "Change tracking / CDC", re.compile(r"\bcdc\.fn_cdc|\bsys\.fn_cdc|\bCHANGETABLE\b|\bCHANGE_TRACKING\b|CDCSource|CDCControlTask|CDC\s+Source", I), "both"),
    ("scd", "Keeps history (slowly changing dimension)",
     re.compile(r"SlowlyChangingDimension|Slowly\s+Changing|\bis_?current\b|\beffective_?(?:date|from|start)\b|\bvalid_?(?:from|to)\b", I), "both"),
    ("lookup", "Looks rows up before loading", re.compile(r"Microsoft\.Lookup|Lookup\s+Procedure|\bLookup\s+Transformation", I), "raw"),
]
SOURCES: list[tuple[str, str, re.Pattern, str]] = [
    ("flat_file", "Flat files (csv/txt/Excel)", re.compile(r"\bBULK\s+INSERT\b|FlatFileSource|Flat\s*File\s+Source|\bOPENROWSET\s*\(|ExcelSource|['\"][^'\"]*\.(?:csv|txt|xlsx?)['\"]", I), "both"),
    ("linked_server", "Another server (linked server / cross-database)", re.compile(r"\bOPENQUERY\s*\(|\bOPENDATASOURCE\s*\(|\b\w+\.\w+\.\w+\.\w+\b", I), "sql"),
    ("api", "A web service / API", re.compile(r"WebServiceTask|HTTPConnection|\bHTTP\s+Connection|\bSOAP\b", I), "raw"),
]
SCHEDULES = re.compile(r"\bsp_add_jobschedule\b|\bsp_add_schedule\b|\bfreq_type\b|\bfreq_interval\b|<SCHEDULER\b|SCHEDULEINFO|"
                       r"\bRUN_ON_DEMAND\b|\bcron\b", I)
_WRITE = re.compile(rf"\b(?:INSERT\s+(?:INTO\s+)?|MERGE\s+(?:INTO\s+)?|TRUNCATE\s+TABLE\s+|UPDATE\s+|DELETE\s+(?:FROM\s+)?)({_QUALIFIED})", I)
_READ = re.compile(rf"\b(?:FROM|JOIN)\s+({_QUALIFIED})", I)
_KEYWORDS = {"select", "set", "values", "where", "table", "into", "from", "inner", "left", "right", "outer", "on"}


def _clean(name: str) -> str:
    return ".".join(p.strip().strip("[]`\"") for p in re.split(r"\s*\.\s*", name.strip()))


def _names(rx: re.Pattern, text: str) -> list[str]:
    out = []
    for m in rx.finditer(text):
        n = _clean(m.group(1))
        if n and n.lower() not in _KEYWORDS and not n.startswith(("#", "@")) and n not in out:
            out.append(n)
    return out[:12]


def decide(signals: set[str]) -> str:
    """The load pattern the signals add up to."""
    if "cdc" in signals or (("watermark" in signals or "since_filter" in signals) and signals & {"merge", "update_strategy", "insert"}):
        return "incremental"
    if "window" in signals and "insert" in signals:
        return "window"
    if signals & {"merge", "update_strategy", "scd"}:
        return "upsert"
    if signals & {"truncate", "delete_all"} and "insert" in signals:
        return "full"
    if "insert" in signals:
        return "append"
    return "unknown"


_SQL_IN_XML = re.compile(r'(?:SqlStatementSource|SqlCommand|SQLStatement|Sql\s+Query|Pre\s*SQL|Post\s*SQL|Source\s+Filter|OpenRowset)\s*(?:name=\"[^\"]*\")?'
                         r'[^"<>]*?(?:=|VALUE=)\s*"([^"]*)"|name="SqlCommand"[^>]*>([^<]*)<', I)


def _sql_of(text: str, is_xml: bool) -> str:
    """The SQL in the file. In an XML package or mapping that is only the statements inside it, not tags and names."""
    if not is_xml:
        return mask(text, keep_idents=True)
    parts = [unescape(a or b) for a, b in _SQL_IN_XML.findall(text)]
    # attributes holding a statement: anything that looks like one
    parts += [unescape(v) for v in re.findall(r'"([^"]*\b(?:(?:INSERT|MERGE)\s+(?:INTO\s+)?\S+|DELETE\s+FROM|TRUNCATE\s+TABLE|UPDATE\s+\S+\s+SET|SELECT\b[^"]*\bFROM)\b[^"]*)"', text, I)]
    return "\n".join(dict.fromkeys(parts))


def _key_hint(sql: str, raw: str) -> str:
    m = SIGNALS[6][2].search(sql) or SIGNALS[6][2].search(raw)  # watermark variable
    if m:
        return m.group(0).strip()[:60]
    m = SIGNALS[7][2].search(sql)  # the date column compared with
    return m.group(1) if m else ""


def analyze_file(rel: str, text: str, etl: bool) -> dict[str, Any] | None:
    is_xml = text.lstrip().startswith("<") or rel.lower().endswith((".xml", ".dtsx", ".ispac"))
    raw = text
    sql = _sql_of(text, is_xml)
    scope = {"sql": sql, "raw": raw, "both": sql + "\n" + raw if is_xml else sql}
    found = {k for k, _, rx, sc in SIGNALS if rx.search(scope[sc])}
    writes = _names(_WRITE, sql)
    reads = _names(_READ, sql)[:8]
    if is_xml:  # Informatica names its sources and targets as elements
        writes += [n for n in re.findall(r'<TARGET\b[^>]*?\bNAME="([^"]+)"', raw) if n not in writes]
        reads += [n for n in re.findall(r'<SOURCE\b[^>]*?\bNAME="([^"]+)"', raw) if n not in reads]
        kinds = sorted(set(re.findall(r'<SOURCE\b[^>]*?\bDATABASETYPE="([^"]+)"', raw)))
        if kinds:
            dbsrc = [f"A {k} table" for k in kinds]
        else:
            dbsrc = []
    else:
        dbsrc = []
    if is_xml and not writes:  # a destination component names its table in an attribute
        writes = [unescape(v) for v in re.findall(r'(?:OpenRowset|Table\s*Name|TARGET\s+NAME)\W{1,6}([\w\[\]\.]+)', raw, I)][:6]
    if not (found & {"truncate", "delete_all", "window", "merge", "update_strategy", "insert", "cdc"}) and not writes:
        return None  # nothing that loads data (a table definition, a view, a read-only query)
    pattern = decide(found)
    sources = [label for k, label, rx, sc in SOURCES if rx.search(scope[sc])]
    if not sources and dbsrc:
        sources = dbsrc
    if not sources and (reads or re.search(r"OLEDBSource|OLE DB Source|Source\s+Qualifier", raw, I)):
        sources = ["A database table or query"]
    labels = {k: label for k, label, *_ in SIGNALS}
    evidence = [labels[k] for k, *_ in SIGNALS if k in found]
    m = SIGNALS[2][2].search(sql)
    days = next((g for g in (m.groups() if m else ()) if g), "")
    if "window" in found and days:
        evidence = [e.replace("a recent window of days", f"the last {days} days") for e in evidence]
    return {"file": rel, "pattern": pattern, "evidence": evidence, "signals": sorted(found),
            "key": _key_hint(sql, raw) if pattern in ("incremental", "upsert", "window") else "", "window_days": int(days) if days else None,
            "reads": reads[:8], "writes": writes, "sources": sources,
            "scheduled_in_code": bool(SCHEDULES.search(raw))}


def analyze(cfg: ProjectConfig) -> dict[str, Any]:
    """Read every code file; keep what a person has corrected before. Saved in state.json as step 'load_behavior'."""
    etl = cfg.source.key in ETL_SOURCES
    previous = load_state(cfg).get("load_behavior") or {}
    mine = previous.get("overrides") or {}
    rows = []
    for rel in source_files(cfg):
        try:
            row = analyze_file(rel.as_posix(), read_source(cfg.input_dir / rel), etl)
        except Exception:  # noqa: BLE001 - one unreadable file must not stop the rest
            continue
        if row:
            row["detected"] = row["pattern"]
            if row["file"] in mine:
                row["pattern"] = mine[row["file"]].get("pattern") or row["pattern"]
                row["key"] = mine[row["file"]].get("key", row["key"])
                row["confirmed"] = True
            rows.append(row)
    counts = {p: sum(1 for r in rows if r["pattern"] == p) for p in PATTERNS}
    hints = sorted({r["file"] for r in rows if r["scheduled_in_code"]})
    result = {"files": rows, "counts": counts, "patterns": PATTERNS, "overrides": mine, "schedule_in_code": hints,
              "note": "The old frequency (hourly, nightly ...) usually lives in the scheduler - SQL Server Agent, the "
                      "Informatica scheduler, a cron job - and not in the code. Ask the client how often it ran."}
    save_step(cfg, "load_behavior", result)
    return result


def saved(cfg: ProjectConfig) -> dict[str, Any]:
    return load_state(cfg).get("load_behavior") or {}


def confirm(cfg: ProjectConfig, changes: dict[str, dict[str, str]]) -> dict[str, Any]:
    """The person's corrections: {file: {"pattern": ..., "key": ...}}. Kept across new analyses."""
    state = saved(cfg) or analyze(cfg)
    mine = dict(state.get("overrides") or {})
    for file, c in changes.items():
        pattern = (c.get("pattern") or "").strip()
        if pattern and pattern not in PATTERNS:
            raise ValueError(f"Not a load pattern: {pattern}")
        mine[file] = {"pattern": pattern, "key": (c.get("key") or "").strip()}
    state["overrides"] = mine
    save_step(cfg, "load_behavior", state)
    return analyze(cfg)
