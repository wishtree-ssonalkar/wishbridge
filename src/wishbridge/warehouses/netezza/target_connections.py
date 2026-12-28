"""Connections to the platforms a warehouse can be moved to (other than Databricks).

One small class per platform with the same few methods, so the copy and the comparison (copy_to_target.py) are the same
for all of them. The drivers are imported only when a connection is opened, so nothing here needs them installed
until someone picks that platform:

  snowflake  -> pip install snowflake-connector-python
  fabric     -> pip install pyodbc  (+ "ODBC Driver 18 for SQL Server")
  bigquery   -> pip install google-cloud-bigquery
  redshift   -> pip install redshift_connector
  local      -> SQLite, built into Python: a test database in a file, no account needed

The password (or client secret) is never written to the project: it is passed to the run in an environment variable.
"""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from decimal import Decimal
from typing import Any, Iterator

from .config import ProjectConfig

SECRET_ENV = "WISHBRIDGE_TARGET_SECRET"
SOURCE_SECRET_ENV = "WISHBRIDGE_SOURCE_SECRET"  # the password / client secret of a source warehouse read live
BATCH = 5000

_SAFE = re.compile(r"[^A-Za-z0-9_]")


def logical_from_sql(data_type: Any, precision: Any = None, scale: Any = None) -> str:
    """What a column holds, from the platform's own type name: int, float, decimal(p,s), bool, date, timestamp or text."""
    t = str(data_type or "").strip().lower()
    p = int(precision) if str(precision or "").isdigit() else 0
    s = int(scale) if str(scale or "").isdigit() else 0
    if t in ("tinyint", "smallint", "int", "integer", "bigint", "int64"):
        return "int"
    if t in ("decimal", "numeric", "number", "money", "smallmoney", "bignumeric"):
        if t == "number" and s == 0:
            return "int"
        return f"decimal({min(p or 38, 38)},{s})" if t not in ("money", "smallmoney") else "decimal(19,4)"
    if t in ("float", "real", "double", "double precision", "float64"):
        return "float"
    if t in ("bit", "boolean", "bool"):
        return "bool"
    if t == "date":
        return "date"
    if t.startswith(("datetime", "timestamp", "smalldatetime")):
        return "timestamp"
    return "text"


class ConnectionProblem(Exception):
    """The connection could not be opened or a statement failed: the message is shown as it is."""


def col_name(platform: str, name: str) -> str:
    """A column name as written in SQL: in brackets on T-SQL platforms (LineNo, Order, Key... are reserved words there)."""
    n = safe_name(name)
    return f"[{n}]" if platform == "fabric" else n


def safe_name(name: str) -> str:
    """A table or column name as every platform accepts it unquoted."""
    out = _SAFE.sub("_", str(name).strip())
    return out if out and not out[0].isdigit() else f"_{out}"


# What each platform's settings screen asks for: key, label, required, optional choices and a hint.
FIELDS: dict[str, list[dict[str, Any]]] = {
    "snowflake": [
        {"key": "account", "label": "Account identifier", "required": True, "hint": "e.g. myorg-myaccount (Snowflake: profile menu, Account, Copy account identifier)"},
        {"key": "user", "label": "User", "required": True},
        {"key": "warehouse", "label": "Warehouse", "required": True, "hint": "the compute that runs the copy"},
        {"key": "database", "label": "Database", "required": True},
        {"key": "schema", "label": "Schema", "required": True, "hint": "the tables are created here"},
        {"key": "role", "label": "Role", "required": False, "hint": "optional"},
    ],
    "fabric": [
        {"key": "server", "label": "SQL connection string", "required": True, "hint": "Fabric: warehouse settings, SQL connection string (xxx.datawarehouse.fabric.microsoft.com)"},
        {"key": "database", "label": "Warehouse", "required": True},
        {"key": "schema", "label": "Schema", "required": True, "hint": "e.g. dbo"},
        {"key": "authentication", "label": "Sign-in", "required": True,
         "choices": [["interactive", "Microsoft sign-in (a window opens)"], ["service-principal", "Service principal (client id and secret)"]]},
        {"key": "user", "label": "Client id (service principal) or email", "required": False},
    ],
    "bigquery": [
        {"key": "project", "label": "Project id", "required": True},
        {"key": "dataset", "label": "Dataset", "required": True, "hint": "the tables are created here; created if missing"},
        {"key": "location", "label": "Location", "required": False, "hint": "e.g. US or asia-south1 (optional)"},
        {"key": "credentials_file", "label": "Service account key file", "required": False,
         "hint": "path to the .json key; leave empty to use the sign-in of gcloud"},
    ],
    "redshift": [
        {"key": "host", "label": "Host", "required": True},
        {"key": "port", "label": "Port", "required": False, "hint": "5439"},
        {"key": "database", "label": "Database", "required": True},
        {"key": "user", "label": "User", "required": True},
        {"key": "schema", "label": "Schema", "required": True},
    ],
    "local": [
        {"key": "path", "label": "Practice target file", "required": False, "hint": "a file on this computer (SQLite); empty: target-test.db in the project folder"},
    ],
}
# Which platforms ask for a password or secret when connecting
NEEDS_SECRET = {"snowflake": "Password", "redshift": "Password", "fabric": "Client secret (service principal only)"}


def needs_secret(target: str, settings: dict[str, Any] | None = None) -> str:
    """The label of the secret to ask for, or '' when none is needed."""
    if target == "fabric" and (settings or {}).get("authentication", "interactive") != "service-principal":
        return ""
    return NEEDS_SECRET.get(target, "")


def missing_fields(target: str, settings: dict[str, Any]) -> list[str]:
    return [f["label"] for f in FIELDS.get(target, []) if f["required"] and not str(settings.get(f["key"]) or "").strip()]


class Connector:
    """The few things the copy needs from a platform."""

    key = ""
    label = ""
    placeholder = "?"  # the parameter marker of the driver's insert statement

    def __init__(self, settings: dict[str, Any], secret: str = "", project_dir: Path | None = None):
        self.s = {k: ("" if v is None else str(v).strip()) for k, v in (settings or {}).items()}
        self.secret = secret
        self.project_dir = project_dir
        self.conn: Any = None

    # -- to be filled in by each platform
    def _open(self) -> Any:
        raise NotImplementedError

    def qualified(self, table: str) -> str:
        schema = self.s.get("schema", "")
        return f"{schema}.{safe_name(table)}" if schema else safe_name(table)

    def list_tables(self) -> list[str]:
        return []

    def ensure_schema(self) -> None:
        schema = self.s.get("schema", "")
        if schema:
            self.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")

    # -- the same for the platforms that speak DB-API
    def connect(self) -> "Connector":
        if self.conn is None:
            try:
                self.conn = self._open()
            except ImportError as e:
                raise ConnectionProblem(f"The {self.label} driver is not installed on this computer ({e.name or e}). "
                                        f"Install it with: pip install {self.pip}") from None
            except ConnectionProblem:
                raise
            except Exception as e:  # noqa: BLE001 - every driver has its own error types
                raise ConnectionProblem(f"Could not connect to {self.label}: {str(e).splitlines()[0][:300]}") from None
        return self

    pip = ""

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:  # noqa: BLE001
                pass
            self.conn = None

    def __enter__(self) -> "Connector":
        return self.connect()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def execute(self, sql: str) -> None:
        self.connect()
        try:
            cur = self.conn.cursor()
            cur.execute(sql)
            try:
                self.conn.commit()
            except Exception:  # noqa: BLE001 - autocommit drivers
                pass
        except ConnectionProblem:
            raise
        except Exception as e:  # noqa: BLE001
            raise ConnectionProblem(f"{self.label}: {str(e).splitlines()[0][:300]}") from None

    def fetch(self, sql: str) -> list[tuple]:
        self.connect()
        try:
            cur = self.conn.cursor()
            cur.execute(sql)
            return [tuple(r) for r in cur.fetchall()]
        except Exception as e:  # noqa: BLE001
            raise ConnectionProblem(f"{self.label}: {str(e).splitlines()[0][:300]}") from None

    def insert(self, table: str, columns: list[str], rows: list[tuple]) -> int:
        """Add the rows (already Python values) to the table; returns how many."""
        if not rows:
            return 0
        self.connect()
        marks = ", ".join([self.placeholder] * len(columns))
        sql = f"INSERT INTO {self.qualified(table)} ({', '.join(col_name(self.key, c) for c in columns)}) VALUES ({marks})"
        try:
            cur = self._cursor()
            for i in range(0, len(rows), BATCH):
                cur.executemany(sql, rows[i:i + BATCH])
            self.conn.commit()
        except Exception as e:  # noqa: BLE001
            raise ConnectionProblem(f"{self.label}: {str(e).splitlines()[0][:300]}") from None
        return len(rows)

    def _cursor(self) -> Any:
        return self.conn.cursor()

    # -- reading a table (when this platform is the source)
    def source_columns(self, table: str) -> list[tuple[str, str]]:
        """(column, logical type) of one table, from the platform's information schema."""
        schema = self.s.get("schema", "")
        where = f"UPPER(TABLE_SCHEMA) = UPPER('{schema}') AND " if schema else ""
        # upper case: a case-sensitive warehouse (Fabric) knows INFORMATION_SCHEMA.COLUMNS only by that name
        rows = self.fetch("SELECT COLUMN_NAME, DATA_TYPE, NUMERIC_PRECISION, NUMERIC_SCALE FROM INFORMATION_SCHEMA.COLUMNS "
                          f"WHERE {where}UPPER(TABLE_NAME) = UPPER('{safe_name(table)}') ORDER BY ORDINAL_POSITION")
        if not rows:
            raise ConnectionProblem(f"{self.label} has no table {schema + '.' if schema else ''}{table}.")
        return [(str(r[0]), logical_from_sql(r[1], r[2], r[3])) for r in rows]

    def read(self, table: str, columns: list[str], where: str = "") -> Iterator[list[tuple]]:
        """The rows of a table in batches (a list of tuples each); `where` keeps only the rows that match."""
        self.connect()
        cols = ", ".join(col_name(self.key, c) for c in columns)
        try:
            cur = self.conn.cursor()
            cur.execute(f"SELECT {cols} FROM {self.qualified(table)}" + (f" WHERE {where}" if where else ""))
            while True:
                batch = cur.fetchmany(BATCH * 4)
                if not batch:
                    break
                yield [tuple(r) for r in batch]
        except ConnectionProblem:
            raise
        except Exception as e:  # noqa: BLE001
            raise ConnectionProblem(f"{self.label}: {str(e).splitlines()[0][:300]}") from None

    def count(self, table: str) -> int:
        return int(self.fetch(f"SELECT COUNT(*) FROM {self.qualified(table)}")[0][0])

    def profile(self, table: str, numeric: list[str]) -> tuple[int, list[Any]]:
        """Row count and the sum of each numeric column, in one query."""
        sums = "".join(f", SUM({col_name(self.key, c)})" for c in numeric)
        row = self.fetch(f"SELECT COUNT(*){sums} FROM {self.qualified(table)}")[0]
        return int(row[0]), list(row[1:])

    def test(self) -> str:
        """Open the connection and run one statement; the message tells what was reached."""
        self.connect()
        self.fetch("SELECT 1")
        return f"Connected to {self.label}."

    def drop(self, table: str) -> None:
        self.execute(f"DROP TABLE IF EXISTS {self.qualified(table)}")


class LocalConnector(Connector):
    """SQLite: a test target in a file on this computer - the whole copy and comparison can be tried without an account."""

    key, label, placeholder = "local", "the practice target", "?"

    def _file(self) -> Path:
        p = self.s.get("path")
        if p:
            q = Path(p)
            return q if q.is_absolute() or not self.project_dir else self.project_dir / q
        return (self.project_dir or Path.cwd()) / "target-test.db"

    def _open(self) -> Any:
        f = self._file()
        f.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(str(f))

    def qualified(self, table: str) -> str:
        return safe_name(table)

    def ensure_schema(self) -> None:
        pass

    def list_tables(self) -> list[str]:
        return [r[0] for r in self.fetch("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]

    def test(self) -> str:
        self.connect()
        self.fetch("SELECT 1")
        return f"Opened the practice target file {self._file()}."

    def source_columns(self, table: str) -> list[tuple[str, str]]:
        rows = self.fetch(f"PRAGMA table_info({safe_name(table)})")
        if not rows:
            raise ConnectionProblem(f"The practice file has no table {table}.")
        kinds = {"INTEGER": "int", "REAL": "float", "TEXT": "text", "NUMERIC": "float"}
        return [(r[1], kinds.get(str(r[2]).upper(), "text")) for r in rows]

    def insert(self, table: str, columns: list[str], rows: list[tuple]) -> int:
        """SQLite stores no decimals, dates or booleans: they go in as numbers and ISO text."""
        def plain(v: Any) -> Any:
            if isinstance(v, Decimal):
                return float(v)
            if isinstance(v, bool):
                return int(v)
            if hasattr(v, "isoformat"):
                return v.isoformat(sep=" ") if hasattr(v, "hour") else v.isoformat()
            return v
        return super().insert(table, columns, [tuple(plain(v) for v in r) for r in rows])


class SnowflakeConnector(Connector):
    key, label, placeholder, pip = "snowflake", "Snowflake", "%s", "snowflake-connector-python"

    def _open(self) -> Any:
        import snowflake.connector as sf

        args = {k: self.s[k] for k in ("account", "user", "warehouse", "database", "schema", "role") if self.s.get(k)}
        if not self.secret:
            raise ConnectionProblem("Enter the Snowflake password for this run (it is not saved).")
        return sf.connect(password=self.secret, **args)

    def list_tables(self) -> list[str]:
        rows = self.fetch(f"SELECT table_name FROM information_schema.tables WHERE table_schema = '{self.s.get('schema', '').upper()}' ORDER BY 1")
        return [r[0] for r in rows]

    def execute(self, sql: str) -> None:  # the driver commits every statement itself
        super().execute(sql)


_credential: Any = None


def _make_credential(browser_cls: Any) -> Any:
    """The Microsoft sign-in. The sign-in is kept in the operating system's encrypted token store (and its non-secret
    record in ~/.wishbridge), so the check, the copy and the comparison - separate runs - ask for it only once."""
    from azure.identity import AuthenticationRecord, DeviceCodeCredential, TokenCachePersistenceOptions

    record_file = Path.home() / ".wishbridge" / "fabric_auth.json"
    opts: dict[str, Any] = {}
    try:
        opts["cache_persistence_options"] = TokenCachePersistenceOptions(name="wishbridge")
        if record_file.is_file():
            opts["authentication_record"] = AuthenticationRecord.deserialize(record_file.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - no secure store here: sign in every run
        opts = {}
    code_file = os.environ.get("WISHBRIDGE_SIGNIN_CODE_FILE")  # set when no browser window can open: the code is written here
    if code_file:
        cred = DeviceCodeCredential(prompt_callback=lambda url, code, exp: Path(code_file).write_text(f"{url} {code}", encoding="utf-8"), **opts)
    else:
        cred = browser_cls(**opts)
    if "cache_persistence_options" in opts and "authentication_record" not in opts:
        try:
            record = cred.authenticate(scopes=["https://database.windows.net/.default"])
            record_file.parent.mkdir(parents=True, exist_ok=True)
            record_file.write_text(record.serialize(), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            raise ConnectionProblem(f"The Microsoft sign-in did not finish: {str(e).splitlines()[0][:200]}") from None
    return cred


def _fabric_token() -> bytes:
    """Sign in with Microsoft once (a browser window opens on this computer) and return the token in the form the ODBC driver wants."""
    global _credential
    import struct

    try:
        from azure.identity import InteractiveBrowserCredential
    except ImportError:
        raise ConnectionProblem("The Microsoft sign-in needs the 'azure-identity' package (pip install azure-identity), "
                                "or choose the service principal sign-in.") from None
    if _credential is None:
        _credential = _make_credential(InteractiveBrowserCredential)
    try:
        token = _credential.get_token("https://database.windows.net/.default").token.encode("utf-16-le")
    except Exception as e:  # noqa: BLE001
        raise ConnectionProblem(f"The Microsoft sign-in did not finish: {str(e).splitlines()[0][:200]}") from None
    return struct.pack(f"<I{len(token)}s", len(token), token)


class FabricConnector(Connector):
    key, label, placeholder, pip = "fabric", "Microsoft Fabric", "?", "pyodbc (and the 'ODBC Driver 18 for SQL Server')"

    @staticmethod
    def _driver() -> tuple[Any, bool]:
        """(the module, whether it needs the Driver= part): pyodbc with the Microsoft ODBC driver 18 where that is installed (a
        Windows or Linux computer set up for it), else mssql-python, which brings its own driver (the hosted app)."""
        try:
            import pyodbc

            if "ODBC Driver 18 for SQL Server" in pyodbc.drivers():
                return pyodbc, True
        except ImportError:
            pass
        try:
            import mssql_python

            return mssql_python, False
        except ImportError:
            raise ConnectionProblem("Microsoft Fabric needs the 'ODBC Driver 18 for SQL Server' with pyodbc, or the 'mssql-python' package "
                                    "(pip install mssql-python), which needs no separate driver.") from None

    def _open(self) -> Any:
        """Opens the connection; a Fabric warehouse that was idle can take longer than the login time to wake up, so a timeout is tried again."""
        import time

        last: Exception | None = None
        for attempt in range(3):
            try:
                return self._open_once()
            except ConnectionProblem:
                raise
            except Exception as e:  # noqa: BLE001
                last = e
                if not re.search(r"timed? ?out|08001|login timeout", str(e), re.I) or attempt == 2:
                    raise
                time.sleep(5)
        raise last  # pragma: no cover

    def _open_once(self) -> Any:
        mod, odbc = self._driver()
        server = self.s["server"]
        auth = self.s.get("authentication", "interactive")
        parts = ([f"Driver={{ODBC Driver 18 for SQL Server}}"] if odbc else []) + [f"Server={server},1433", f"Database={self.s['database']}", "Encrypt=yes"]
        if auth == "service-principal":
            if not self.s.get("user") or not self.secret:
                raise ConnectionProblem("A service principal needs the client id (Settings) and the client secret (asked for each run).")
            parts += ["Authentication=ActiveDirectoryServicePrincipal", f"UID={self.s['user']}", f"PWD={self.secret}"]
            return mod.connect(";".join(parts), autocommit=False)
        if os.environ.get("DATABRICKS_APP_NAME") or os.environ.get("DATABRICKS_APP_PORT"):
            raise ConnectionProblem("The hosted app cannot open a Microsoft sign-in window. In Settings choose the sign-in 'Service principal' "
                                    "(a client id and secret from Microsoft Entra that may read the Fabric workspace), or run WishBridge on your computer.")
        # a Microsoft sign-in in the browser on this computer; the token is handed to the driver
        return mod.connect(";".join(parts), autocommit=False, attrs_before={1256: _fabric_token()})

    def insert(self, table: str, columns: list[str], rows: list[tuple]) -> int:
        """Fabric stores every INSERT as its own small file: send many rows per statement (up to 1000 rows, 2000 parameters)."""
        if not rows:
            return 0
        self.connect()
        per = max(1, min(1000, 2000 // max(1, len(columns))))
        one = "(" + ", ".join(["?"] * len(columns)) + ")"
        head = f"INSERT INTO {self.qualified(table)} ({', '.join(col_name(self.key, c) for c in columns)}) VALUES "
        try:
            cur = self.conn.cursor()
            for i in range(0, len(rows), per):
                chunk = rows[i:i + per]
                cur.execute(head + ", ".join([one] * len(chunk)), [v for r in chunk for v in r])
            self.conn.commit()
        except Exception as e:  # noqa: BLE001
            raise ConnectionProblem(f"{self.label}: {str(e).splitlines()[0][:300]}") from None
        return len(rows)

    def ensure_schema(self) -> None:
        schema = self.s.get("schema", "")
        if schema and schema.lower() != "dbo":
            self.execute(f"IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = '{schema}') EXEC('CREATE SCHEMA {schema}')")

    def list_tables(self) -> list[str]:
        rows = self.fetch(f"SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA = '{self.s.get('schema', 'dbo')}' ORDER BY 1")
        return [r[0] for r in rows]

    def drop(self, table: str) -> None:
        self.execute(f"DROP TABLE IF EXISTS {self.qualified(table)}")


class RedshiftConnector(Connector):
    key, label, placeholder, pip = "redshift", "Amazon Redshift", "%s", "redshift_connector"

    def _open(self) -> Any:
        import redshift_connector

        if not self.secret:
            raise ConnectionProblem("Enter the Redshift password for this run (it is not saved).")
        return redshift_connector.connect(host=self.s["host"], port=int(self.s.get("port") or 5439), database=self.s["database"],
                                          user=self.s["user"], password=self.secret)

    def list_tables(self) -> list[str]:
        rows = self.fetch(f"SELECT tablename FROM pg_tables WHERE schemaname = '{self.s.get('schema', 'public')}' ORDER BY 1")
        return [r[0] for r in rows]


class BigQueryConnector(Connector):
    """BigQuery has no cursor: statements run as query jobs, rows are loaded with a load job."""

    key, label, pip = "bigquery", "Google BigQuery", "google-cloud-bigquery"

    def _open(self) -> Any:
        from google.cloud import bigquery

        kw: dict[str, Any] = {"project": self.s["project"]}
        if self.s.get("location"):
            kw["location"] = self.s["location"]
        key = self.s.get("credentials_file")
        if key:
            return bigquery.Client.from_service_account_json(key, **kw)
        return bigquery.Client(**kw)

    def qualified(self, table: str) -> str:
        return f"`{self.s['project']}.{self.s['dataset']}.{safe_name(table)}`"

    def ensure_schema(self) -> None:
        from google.cloud import bigquery

        self.connect()
        ds = bigquery.Dataset(f"{self.s['project']}.{self.s['dataset']}")
        if self.s.get("location"):
            ds.location = self.s["location"]
        self.conn.create_dataset(ds, exists_ok=True)

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def execute(self, sql: str) -> None:
        self.connect()
        try:
            self.conn.query(sql).result()
        except Exception as e:  # noqa: BLE001
            raise ConnectionProblem(f"BigQuery: {str(e).splitlines()[0][:300]}") from None

    def fetch(self, sql: str) -> list[tuple]:
        self.connect()
        try:
            return [tuple(r.values()) for r in self.conn.query(sql).result()]
        except Exception as e:  # noqa: BLE001
            raise ConnectionProblem(f"BigQuery: {str(e).splitlines()[0][:300]}") from None

    def insert(self, table: str, columns: list[str], rows: list[tuple]) -> int:
        if not rows:
            return 0
        from google.cloud import bigquery

        self.connect()
        cfg = bigquery.LoadJobConfig(write_disposition=bigquery.WriteDisposition.WRITE_APPEND)
        names = [safe_name(c) for c in columns]
        try:
            for i in range(0, len(rows), BATCH * 10):
                payload = [dict(zip(names, r)) for r in rows[i:i + BATCH * 10]]
                self.conn.load_table_from_json(payload, f"{self.s['project']}.{self.s['dataset']}.{safe_name(table)}", job_config=cfg).result()
        except Exception as e:  # noqa: BLE001
            raise ConnectionProblem(f"BigQuery: {str(e).splitlines()[0][:300]}") from None
        return len(rows)

    def list_tables(self) -> list[str]:
        self.connect()
        return sorted(t.table_id for t in self.conn.list_tables(f"{self.s['project']}.{self.s['dataset']}"))


CONNECTORS: dict[str, type[Connector]] = {
    "local": LocalConnector, "snowflake": SnowflakeConnector, "fabric": FabricConnector,
    "bigquery": BigQueryConnector, "redshift": RedshiftConnector,
}


def settings_of(cfg: ProjectConfig) -> dict[str, Any]:
    return dict(getattr(cfg, "target_connection", None) or {})


def connector_for(cfg: ProjectConfig, secret: str | None = None) -> Connector:
    """The connection of the project's target (no secret saved anywhere: it comes from this run's environment)."""
    cls = CONNECTORS.get(cfg.target)
    if cls is None:
        raise ConnectionProblem(f"There is no connection for {cfg.target}: choose another target.")
    s = settings_of(cfg)
    missing = missing_fields(cfg.target, s)
    if missing:
        raise ConnectionProblem("Fill in the connection first (Settings): " + ", ".join(missing) + ".")
    return cls(s, os.environ.get(SECRET_ENV, "") if secret is None else secret, cfg.path.parent)


SOURCE_CONNECTORS: dict[str, type[Connector]] = {"fabric": FabricConnector, "snowflake": SnowflakeConnector, "local": LocalConnector}


def source_connector_for(cfg: ProjectConfig, secret: str | None = None) -> Connector:
    """The connection of the warehouse the data is read from (data.method: live)."""
    key = cfg.source.key
    cls = SOURCE_CONNECTORS.get(key)
    if cls is None:
        raise ConnectionProblem(f"Reading live from {cfg.source.label} is not available yet: export its tables to files and choose 'Exported files'.")
    s = dict(getattr(cfg, "source_connection", None) or {})
    missing = missing_fields(key, s)
    if missing:
        raise ConnectionProblem(f"Fill in the connection to {cfg.source.label} first (Settings): " + ", ".join(missing) + ".")
    return cls(s, os.environ.get(SOURCE_SECRET_ENV, "") if secret is None else secret, cfg.path.parent)


def test_source_connection(cfg: ProjectConfig, secret: str | None = None) -> dict[str, Any]:
    try:
        with source_connector_for(cfg, secret) as c:
            msg = c.test()
        return {"ok": True, "message": msg}
    except ConnectionProblem as e:
        return {"ok": False, "message": str(e)}


def test_connection(cfg: ProjectConfig, secret: str | None = None) -> dict[str, Any]:
    """What the Settings 'Test connection' button shows: ok and one sentence."""
    try:
        with connector_for(cfg, secret) as c:
            msg = c.test()
        return {"ok": True, "message": msg}
    except ConnectionProblem as e:
        return {"ok": False, "message": str(e)}
