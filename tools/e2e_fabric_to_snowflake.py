"""End-to-end test: Microsoft Fabric -> Snowflake, on the real accounts.

Run it in your own terminal (the Snowflake password is asked for here, hidden, and kept only in this process):

    .venv\\Scripts\\python.exe tools\\e2e_fabric_to_snowflake.py

It needs the Microsoft sign-in that WishBridge already saved (a window opens only if that has expired) and a Snowflake account
in the settings below. It works in its own schema (E2E_FABRIC) and drops that schema at the end (add --keep to look at it).
Nothing is changed in Fabric: it only reads.

Steps: convert the code (SQL, a procedure, a function, a notebook, three pipelines) -> deploy it -> copy the five tables live
from Fabric -> compare -> call the converted procedure, function and notebook procedure -> upsert -> incremental -> check the
pipeline tasks are suspended. The result is printed and written to e2e_result.json in the temp folder (no secrets in it).
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

FABRIC = {"server": "wz477xqbhmcepdcbmfa3tgdanm-dkuhvtshg3cehiz2q4hhz5nrg4.datawarehouse.fabric.microsoft.com",
          "database": "wishbridge_sample", "schema": "dbo", "authentication": "interactive"}
SNOWFLAKE = {"account": "eulkfvg-gj58457", "user": "shubham", "warehouse": "WISHBRIDGE_WH", "database": "WISHBRIDGE_TEST", "schema": "E2E_FABRIC"}
SCHEMA = SNOWFLAKE["schema"]

FUNCTION = """CREATE FUNCTION dbo.fn_OrderBand (@Total DECIMAL(12,2))
RETURNS VARCHAR(10)
AS
BEGIN
    RETURN CASE WHEN @Total >= 1000 THEN 'High' WHEN @Total >= 100 THEN 'Medium' ELSE 'Low' END;
END;
"""
NOTEBOOK = {"cells": [{"cell_type": "code", "source": [
    "spark.sql(\"UPDATE dbo.Payments SET Method = 'card' WHERE Method IS NULL\")\n", "df = spark.read.table('x')\n"]}]}

results: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  - {detail}" if detail else ""), flush=True)
    return bool(ok)


def build_project(folder: Path) -> Path:
    inp = folder / "input"
    shutil.copytree(ROOT / "examples" / "fabric-sample" / "input", inp)
    (inp / "04_function.sql").write_text(FUNCTION, encoding="utf-8")
    (inp / "notebooks").mkdir()
    (inp / "notebooks" / "fix_payment_methods.ipynb").write_text(json.dumps(NOTEBOOK), encoding="utf-8")
    for name in ("fabric_real_pipeline_export.json", "fabric_real_steps_export.json"):
        shutil.copy(ROOT / "tests" / "data" / name, inp / "pipelines" / name.replace("_export", "").replace("fabric_real_", "pl_real_"))
    conn = "\n".join(f"  {k}: {v}" for k, v in SNOWFLAKE.items())
    src = "\n".join(f"  {k}: {v}" for k, v in FABRIC.items())
    tables = "\n".join(f"    - {{source: dbo.{t}, target: main.wishbridge.{t}}}" for t in ("Customers", "Products", "Orders", "OrderItems", "Payments"))
    (folder / "project.yml").write_text(f"""name: e2e-fabric-to-snowflake
source: fabric
target: snowflake
input: input
output: output
phase: data-migration
target_connection:
{conn}
source_connection:
{src}
pipeline_schedules:
  nightly_load: {{cron: "0 2 * * *", timezone: Asia/Kolkata}}
  pl_real_pipeline: {{cron: "0 3 * * *", timezone: Asia/Kolkata}}
  pl_real_steps: {{cron: "0 4 * * *", timezone: Asia/Kolkata}}
data:
  method: live
  mode: overwrite
  tables:
{tables}
""", encoding="utf-8")
    return folder / "project.yml"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="keep the E2E_FABRIC schema in Snowflake afterwards")
    args = ap.parse_args()

    from wishbridge.warehouses.fabric import copy_to_target as cp, target_connections as tc, targets
    from wishbridge.warehouses.fabric.config import load_config
    from wishbridge.warehouses.fabric.reconcile import run_reconcile

    print(f"Snowflake account {SNOWFLAKE['account']}, user {SNOWFLAKE['user']}, schema {SCHEMA}")
    os.environ[tc.SECRET_ENV] = getpass.getpass("Snowflake password (hidden, not saved): ")
    folder = Path(tempfile.mkdtemp(prefix="wishbridge-e2e-"))
    cfg = load_config(build_project(folder))
    snow = tc.connector_for(cfg)

    def q(sql: str):
        return snow.fetch(sql)

    def count(table: str, where: str = "") -> int:
        return int(q(f"SELECT COUNT(*) FROM {SCHEMA}.{table}" + (f" WHERE {where}" if where else ""))[0][0])

    def one(table: str) -> dict:
        return next(t for t in cfg.tables if t.source.split(".")[-1] == table)

    try:
        print("\n1. Connections")
        try:
            snow.connect()
            snow.ensure_schema()
            check("Snowflake connection", True, str(q("SELECT CURRENT_ACCOUNT(), CURRENT_USER()")[0]))
        except Exception as e:  # noqa: BLE001
            check("Snowflake connection", False, str(e)[:200])
            return report()
        pf = cp.preflight(cfg)
        check("Fabric connection (live read)", pf.get("source_ok"), pf.get("source_message", ""))
        if not pf.get("source_ok"):
            return report()

        print("\n2. Convert")
        conv = targets.run_convert(cfg)
        by = {f["file"]: f for f in conv["files"]}
        check("every SQL file converted", all(by[f]["status"] in ("ready", "review") for f in by if by[f]["kind"] == "sql"),
              ", ".join(f"{f}={by[f]['status']}" for f in by if by[f]["kind"] == "sql"))
        check("procedure converted", bool(by["03_procedure.sql"].get("final")) and "FIXME" not in Path(by["03_procedure.sql"]["final"]).read_text(encoding="utf-8"))
        check("function converted", "FIXME" not in Path(by["04_function.sql"]["final"]).read_text(encoding="utf-8"), by["04_function.sql"]["status"])
        check("notebook converted to a procedure", bool(by["notebooks/fix_payment_methods.ipynb"].get("final")))
        check("pipelines became task chains", all(by[p].get("final") for p in by if p.startswith("pipelines/")),
              ", ".join(f"{p.split('/')[-1]}={by[p]['status']}" for p in by if p.startswith("pipelines/")))

        print("\n3. Deploy to Snowflake")
        dep = targets.run_deploy_target(cfg, recreate=True)
        s = dep["summary"]
        check("every statement ran", s["statements_ok"] == s["statements"], f"{s['statements_ok']}/{s['statements']}")
        for f in dep["files"]:
            for r in f["results"]:
                if not r["ok"]:
                    check(f"  failed in {f['file']}", False, (r.get("error") or "")[:200])
        chk = next((f for f in dep["files"] if f["file"] == "Check in Snowflake"), None)
        check("check in Snowflake: objects exist and every task is suspended", bool(chk and chk["ok"]),
              f"{chk['passed']}/{chk['statements']}" if chk else "no check ran")
        tasks = q(f"SHOW TASKS IN SCHEMA {SCHEMA}") and q('SELECT "name","state" FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()))')
        check("pipeline tasks exist", len(tasks) >= 8, f"{len(tasks)} tasks, states: {sorted({str(t[1]) for t in tasks})}")

        print("\n4. Copy the data live from Fabric, then compare")
        load = cp.run_load(cfg, execute=True)
        check("5 tables copied", load["summary"]["loaded"] == 5 and load["summary"]["failed"] == 0, json.dumps(load["summary"]))
        rec = run_reconcile(cfg)
        check("row counts and sums match", rec["summary"]["matched"] == 5 and rec["summary"]["mismatched"] == 0, json.dumps(rec["summary"]))

        print("\n5. Run the converted code on Snowflake")
        shipped = count("Orders", "Status = 'Shipped'")
        closed = count("Orders", "Status = 'Closed'")
        q(f"CALL {SCHEMA}.usp_CloseOldOrders(0)")
        check("procedure usp_CloseOldOrders closes the shipped orders", shipped > 0 and count("Orders", "Status = 'Shipped'") == 0
              and count("Orders", "Status = 'Closed'") == closed + shipped, f"{shipped} shipped -> closed")
        band = [str(q(f"SELECT {SCHEMA}.fn_OrderBand({v})")[0][0]) for v in (50, 500, 5000)]
        check("function fn_OrderBand", band == ["Low", "Medium", "High"], str(band))
        nulls = count("Payments", "Method IS NULL")
        q(f"CALL {SCHEMA}.FIX_PAYMENT_METHODS()")
        check("notebook procedure fixes the null payment methods", nulls > 0 and count("Payments", "Method IS NULL") == 0, f"{nulls} nulls -> 0")

        print("\n6. Upsert and incremental on Snowflake")
        q(f"UPDATE {SCHEMA}.Orders SET Total = 999999 WHERE OrderId = 5")
        q(f"DELETE FROM {SCHEMA}.Orders WHERE OrderId IN (6, 7)")
        cfg.load_mode = "upsert"
        one("Orders").key = ["OrderId"]
        res = cp.run_load(cfg, execute=True, only=[one("Orders").target])
        row = next(t for t in res["tables"] if t["target"] == one("Orders").target)
        check("upsert ran", row["status"] == "loaded", row.get("error", ""))
        check("upsert restored the changed and the deleted rows, nothing doubled",
              count("Orders") == 1200 and count("Orders", "OrderId = 5 AND Total = 999999") == 0 and count("Orders", "OrderId IN (6, 7)") == 2,
              f"{count('Orders')} rows")
        cut = q(f"SELECT OrderedAt FROM {SCHEMA}.Orders ORDER BY OrderedAt LIMIT 1 OFFSET 1000")[0][0]
        q(f"DELETE FROM {SCHEMA}.Orders WHERE OrderedAt > '{cut}'")
        gone = 1200 - count("Orders")
        cfg.load_mode = "incremental"
        one("Orders").since = "OrderedAt"
        res = cp.run_load(cfg, execute=True, only=[one("Orders").target])
        row = next(t for t in res["tables"] if t["target"] == one("Orders").target)
        check("incremental added only the newer rows", row["status"] == "loaded" and row.get("rows") == gone and count("Orders") == 1200,
              f"{gone} deleted, {row.get('rows')} added, {count('Orders')} rows")
        cfg.load_mode = "overwrite"
        again = run_reconcile(cfg)
        check("after upsert and incremental the tables match Fabric again", again["summary"]["mismatched"] == 0 and again["summary"]["errors"] == 0, json.dumps(again["summary"]))
    except Exception as e:  # noqa: BLE001
        check("the test ran to the end", False, "".join(traceback.format_exception_only(type(e), e)).strip()[:300])
        traceback.print_exc(limit=3)
    finally:
        try:
            if not args.keep:
                snow.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
                print(f"\n(schema {SCHEMA} dropped)")
        except Exception:  # noqa: BLE001
            pass
        try:
            snow.close()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(folder, ignore_errors=True)
    return report()


def report() -> int:
    out = Path(tempfile.gettempdir()) / "e2e_result.json"
    out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    failed = [r for r in results if not r["ok"]]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed. Result file: {out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
