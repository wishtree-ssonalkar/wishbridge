"""End-to-end test of Snowflake -> Microsoft Fabric on the real accounts (nothing is left behind in Snowflake; Fabric gets a new schema).

    python tools/e2e_snowflake_to_fabric.py                  # source = live Snowflake (asks for the password, hidden, not saved)
    python tools/e2e_snowflake_to_fabric.py --source files   # source = the saved Fabric data (Parquet), no Snowflake password needed

It builds a throw-away project from examples/snowflake-sample (Snowflake-style code) and runs: connections, convert, deploy
to Fabric, check, copy the data, compare, run the converted views, upsert and incremental. Fabric: a new schema
E2E_SF_TO_FABRIC_<time> in the warehouse (it is left in place: this test never deletes anything in Fabric).
Snowflake (live mode): a schema E2E_SF_SOURCE with the sample tables, dropped at the end (--keep to keep it).
The Fabric sign-in is the saved Microsoft sign-in of WishBridge (a browser window opens once if there is none).
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

FABRIC = {"server": "wz477xqbhmcepdcbmfa3tgdanm-dkuhvtshg3cehiz2q4hhz5nrg4.datawarehouse.fabric.microsoft.com",
          "database": "wishbridge_sample", "authentication": "interactive"}
SNOWFLAKE = {"account": "eulkfvg-gj58457", "user": "shubham", "warehouse": "WISHBRIDGE_WH", "database": "WISHBRIDGE_TEST"}
SRC_SCHEMA = "E2E_SF_SOURCE"
EXPORT = Path(r"C:\wishbridge\fabric-export")
TABLES = ("CUSTOMERS", "PRODUCTS", "ORDERS", "ORDERITEMS", "PAYMENTS")
FOLDER_OF = {"CUSTOMERS": "Customers", "PRODUCTS": "Products", "ORDERS": "Orders", "ORDERITEMS": "OrderItems", "PAYMENTS": "Payments"}

results: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  - {detail}" if detail else ""), flush=True)
    return bool(ok)


def upper_export(dest: Path) -> Path:
    """A copy of the saved Fabric data as Snowflake would export it: upper-case table and column names."""
    import pandas as pd

    for table, folder in FOLDER_OF.items():
        df = pd.read_parquet(EXPORT / folder / "part-0.parquet")
        df.columns = [c.upper() for c in df.columns]
        (dest / table).mkdir(parents=True, exist_ok=True)
        df.to_parquet(dest / table / "part-0.parquet", index=False)
    return dest


def build_project(folder: Path, mode: str, fabric_schema: str, files_root: Path | None) -> Path:
    inp = folder / "input"
    shutil.copytree(ROOT / "examples" / "snowflake-sample" / "input", inp)
    tc = "\n".join(f"  {k}: {v}" for k, v in {**FABRIC, "schema": fabric_schema}.items())
    sc = "\n".join(f"  {k}: {v}" for k, v in {**SNOWFLAKE, "schema": SRC_SCHEMA}.items())
    tables = "\n".join(f"    - {{source: {SRC_SCHEMA}.{t}, target: {fabric_schema}.{t}}}" for t in TABLES)
    data = (f"  method: live\n" if mode == "snowflake" else f"  method: files\n  files_root: {files_root.as_posix()}\n")
    (folder / "project.yml").write_text(f"""name: e2e-snowflake-to-fabric
source: snowflake
target: fabric
input: input
output: output
phase: data-migration
target_connection:
{tc}
source_connection:
{sc}
data:
{data}  mode: overwrite
  tables:
{tables}
""", encoding="utf-8")
    return folder / "project.yml"


def load_snowflake_source(cfg, snow, parquet_root: Path) -> None:
    """Create the sample tables in Snowflake (the Snowflake-style sample code) and fill them from the saved data."""
    import pandas as pd

    from wishbridge.warehouses.ssis.targets import split_script

    snow.ensure_schema()
    ddl = (ROOT / "examples" / "snowflake-sample" / "input" / "01_create_tables.sql").read_text(encoding="utf-8").replace("ANALYTICS.", f"{SRC_SCHEMA}.")
    for stmt in split_script(ddl):
        snow.execute(stmt.rstrip().rstrip(";"))
    for t in TABLES:
        df = pd.read_parquet(parquet_root / t / "part-0.parquet")
        cols = list(df.columns)
        rows = [tuple(None if pd.isna(v) else (v.item() if hasattr(v, "item") else v) for v in r) for r in df.itertuples(index=False, name=None)]
        rows = [tuple(v.to_pydatetime() if isinstance(v, pd.Timestamp) else v for v in r) for r in rows]
        snow.insert(t, cols, rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=("snowflake", "files"), default="snowflake")
    ap.add_argument("--keep", action="store_true", help="keep the E2E_SF_SOURCE schema in Snowflake afterwards")
    args = ap.parse_args()

    from wishbridge.warehouses.snowflake import copy_to_target as cp, target_connections as tc, targets
    from wishbridge.warehouses.snowflake.config import load_config
    from wishbridge.warehouses.snowflake.reconcile import run_reconcile

    stamp = time.strftime("%m%d_%H%M%S")
    schema = f"E2E_SF_TO_FABRIC_{stamp}"
    folder = Path(tempfile.mkdtemp(prefix="wishbridge-e2e-"))
    parquet = upper_export(folder / "export")
    snow = None
    if args.source == "snowflake":
        print(f"Snowflake account {SNOWFLAKE['account']}, user {SNOWFLAKE['user']}, source schema {SRC_SCHEMA}")
        os.environ[tc.SOURCE_SECRET_ENV] = getpass.getpass("Snowflake password (hidden, not saved): ")
    cfg = load_config(build_project(folder, args.source, schema, parquet))
    fab = tc.connector_for(cfg)

    def q(sql: str):
        rows = fab.fetch(sql)
        fab.conn.commit()  # Fabric reads from a snapshot: end the read, so the next one sees what the copy (another connection) wrote
        return rows

    def count(table: str, where: str = "") -> int:
        return int(q(f"SELECT COUNT(*) FROM {schema}.{table}" + (f" WHERE {where}" if where else ""))[0][0])

    def one(table: str):
        return next(t for t in cfg.tables if t.source.split(".")[-1] == table)

    try:
        print(f"\n1. Connections (Fabric schema {schema})")
        try:
            fab.connect()
            fab.ensure_schema()
            check("Fabric connection (target)", True, str(q("SELECT DB_NAME()")[0]))
        except Exception as e:  # noqa: BLE001
            check("Fabric connection (target)", False, str(e)[:200])
            return report()
        if args.source == "snowflake":
            snow = tc.source_connector_for(cfg)
            try:
                snow.connect()
                load_snowflake_source(cfg, snow, parquet)
                check("Snowflake connection, sample tables created and filled", True, f"{SRC_SCHEMA}: " + ", ".join(f"{t}={int(snow.count(t))}" for t in TABLES))
            except Exception as e:  # noqa: BLE001
                check("Snowflake connection and sample data", False, str(e)[:250])
                return report()
        pf = cp.preflight(cfg)
        check("source readable", pf.get("source_ok"), pf.get("source_message", ""))
        if not pf.get("source_ok"):
            return report()

        print("\n2. Convert (Snowflake code -> Fabric T-SQL)")
        conv = targets.run_convert(cfg)
        by = {f["file"]: f for f in conv["files"]}
        check("tables and views converted", all(by[f]["status"] in ("ready", "review") for f in ("01_create_tables.sql", "02_reports.sql")),
              ", ".join(f"{f}={by[f]['status']}" for f in by))
        check("procedure and task listed for hand work (Fabric has none)", by["03_procedure.sql"]["status"] == "needs-fix" and by["04_task.sql"]["status"] == "needs-fix",
              f"procedure={by['03_procedure.sql']['status']}, task={by['04_task.sql']['status']}")
        text = Path(by["02_reports.sql"]["final"]).read_text(encoding="utf-8")
        check("views use Fabric functions", "IIF(" in text and "CONVERT(VARCHAR(10)" in text and "IFF(" not in text)

        print("\n3. Deploy to Fabric")
        dep = targets.run_deploy_target(cfg)
        s = dep["summary"]
        check("every statement ran", s["statements_ok"] == s["statements"] and s["statements"] >= 8, f"{s['statements_ok']}/{s['statements']}")
        for f in dep["files"]:
            for r in f["results"]:
                if not r["ok"]:
                    check(f"  failed in {f['file']}", False, (r.get("error") or "")[:200])
        chk = next((f for f in dep["files"] if f["file"].startswith("Check in")), None)
        check("check in Fabric: tables and views exist", bool(chk and chk["ok"] and chk["passed"] >= 8), f"{chk['passed']}/{chk['statements']}" if chk else "no check ran")

        print("\n4. Copy the data, then compare")
        load = cp.run_load(cfg, execute=True)
        check("5 tables copied", load["summary"]["loaded"] == 5 and load["summary"]["failed"] == 0, json.dumps(load["summary"]))
        for t in load["tables"]:
            if t["status"] != "loaded":
                check(f"  {t['target']}", False, t.get("error", "")[:200])
        rec = run_reconcile(cfg)
        check("row counts and sums match", rec["summary"]["matched"] == 5 and rec["summary"]["mismatched"] == 0, json.dumps(rec["summary"]))

        print("\n5. Run the converted views on Fabric")
        n_orders = count("ORDERS")
        check("table counts as saved", (count("CUSTOMERS"), n_orders, count("ORDERITEMS")) == (300, 1200, 3005), f"{count('CUSTOMERS')}/{n_orders}/{count('ORDERITEMS')}")
        by_country = q(f"SELECT COUNT(*) FROM {schema}.VW_SALESBYCOUNTRY")[0][0]
        check("vw_SalesByCountry returns rows", by_country > 0, f"{by_country} countries")
        bands = {str(r[0]) for r in q(f"SELECT DISTINCT BAND FROM {schema}.VW_ORDERBANDS")}
        check("vw_OrderBands (IFF, ZEROIFNULL) gives Low/Medium/High", bands <= {"Low", "Medium", "High"} and len(bands) >= 2, str(sorted(bands)))
        day = str(q(f"SELECT TOP 1 ORDERDAY FROM {schema}.VW_ORDERBANDS")[0][0])
        check("TO_VARCHAR date format became yyyy-mm-dd", len(day) == 10 and day[4] == "-" and day[7] == "-", day)
        latest = q(f"SELECT COUNT(*) FROM {schema}.VW_LATESTORDERPERCUSTOMER")[0][0]
        distinct = q(f"SELECT COUNT(DISTINCT CUSTOMERID) FROM {schema}.ORDERS")[0][0]
        check("QUALIFY view gives one order per customer", latest == distinct, f"{latest} rows, {distinct} customers")

        print("\n6. Upsert and incremental on Fabric")
        q_exec = fab.execute
        q_exec(f"UPDATE {schema}.ORDERS SET TOTAL = 999999 WHERE ORDERID = 5")
        q_exec(f"DELETE FROM {schema}.ORDERS WHERE ORDERID IN (6, 7)")
        cfg.load_mode = "upsert"
        one("ORDERS").key = ["ORDERID"]
        res = cp.run_load(cfg, execute=True, only=[one("ORDERS").target])
        row = next(t for t in res["tables"] if t["target"] == one("ORDERS").target)
        check("upsert (MERGE) ran on Fabric", row["status"] == "loaded", row.get("error", ""))
        check("upsert restored the changed and the deleted rows, nothing doubled",
              count("ORDERS") == 1200 and count("ORDERS", "ORDERID = 5 AND TOTAL = 999999") == 0 and count("ORDERS", "ORDERID IN (6, 7)") == 2, f"{count('ORDERS')} rows")
        cut = q(f"SELECT TOP 1 ORDEREDAT FROM (SELECT ORDEREDAT, ROW_NUMBER() OVER (ORDER BY ORDEREDAT) AS rn FROM {schema}.ORDERS) t WHERE rn = 1001")[0][0]
        q_exec(f"DELETE FROM {schema}.ORDERS WHERE ORDEREDAT > '{cut}'")
        gone = 1200 - count("ORDERS")
        cfg.load_mode = "incremental"
        one("ORDERS").since = "ORDEREDAT"
        res = cp.run_load(cfg, execute=True, only=[one("ORDERS").target])
        row = next(t for t in res["tables"] if t["target"] == one("ORDERS").target)
        check("incremental added only the newer rows", row["status"] == "loaded" and row.get("rows") == gone and count("ORDERS") == 1200,
              f"{gone} deleted, {row.get('rows')} added, {count('ORDERS')} rows")
        cfg.load_mode = "overwrite"
        again = run_reconcile(cfg)
        check("after upsert and incremental the tables match the source again", again["summary"]["mismatched"] == 0 and again["summary"]["errors"] == 0, json.dumps(again["summary"]))
    except Exception as e:  # noqa: BLE001
        check("the test ran to the end", False, "".join(traceback.format_exception_only(type(e), e)).strip()[:300])
        traceback.print_exc(limit=4)
    finally:
        if snow is not None:
            try:
                if not args.keep:
                    snow.execute(f"DROP SCHEMA IF EXISTS {SRC_SCHEMA} CASCADE")
                    print(f"\n(Snowflake schema {SRC_SCHEMA} dropped)")
                snow.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            fab.close()
        except Exception:  # noqa: BLE001
            pass
        print(f"(Fabric schema {schema} was left in place: nothing is ever deleted in Fabric)")
        shutil.rmtree(folder, ignore_errors=True)
    return report()


def report() -> int:
    out = Path(tempfile.gettempdir()) / "e2e_sf_to_fabric_result.json"
    out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    failed = [r for r in results if not r["ok"]]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed. Result file: {out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
