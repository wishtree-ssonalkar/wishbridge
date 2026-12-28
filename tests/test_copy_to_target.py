"""Copy the sample warehouse to a target other than Databricks and prove it matches - with no connection to any account.

The local test database (SQLite) is the stand-in target; the Snowflake, Fabric, BigQuery and Redshift connections are
checked up to the point where a driver and an account are needed.
"""

import importlib.util
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

from wishbridge.warehouses.fabric import target_connections, copy_to_target
from wishbridge.warehouses.fabric.config import load_config
from wishbridge.warehouses.fabric.data import run_load
from wishbridge.warehouses.fabric.reconcile import run_reconcile

_spec = importlib.util.spec_from_file_location("make_fabric_sample", Path(__file__).resolve().parent.parent / "tools" / "make_fabric_sample.py")
sample = importlib.util.module_from_spec(_spec)
sys.modules["make_fabric_sample"] = sample
_spec.loader.exec_module(sample)

COUNTS = {"Customers": 300, "Products": 60, "Orders": 1200, "OrderItems": 3005, "Payments": 711}


@pytest.fixture()
def project(tmp_path):
    folder = tmp_path / "fabric-sample"
    sample.build(folder)
    return folder


def test_the_sample_copies_and_matches(project):
    cfg = load_config(project / "project.yml")
    assert cfg.source.key == "fabric" and cfg.target == "local"
    result = run_load(cfg, execute=True)
    assert result["summary"] == {"tables": 5, "loaded": 5, "failed": 0, "compare_only": 0}
    assert {t["source"].split(".")[-1]: t["rows"] for t in result["tables"]} == COUNTS
    db = sqlite3.connect(project / "target-test.db")
    assert db.execute("SELECT COUNT(*) FROM Orders").fetchone()[0] == 1200
    assert db.execute("SELECT COUNT(*) FROM Customers WHERE Email IS NULL").fetchone()[0] > 0  # missing values stay missing
    assert db.execute("SELECT FullName FROM Customers WHERE FullName LIKE '%Müller%' LIMIT 1").fetchone()  # accents survive
    assert db.execute("SELECT Name FROM Products WHERE Name LIKE '%\"limited\"%' LIMIT 1").fetchone()  # quotes and commas survive
    rec = run_reconcile(cfg)
    assert rec["summary"] == {"tables": 5, "matched": 5, "mismatched": 0, "errors": 0}
    checks = next(t for t in rec["tables"] if t["source"].endswith("Orders"))["checks"]
    assert [c["check"] for c in checks] == ["row_count", "sum(OrderId)", "sum(CustomerId)", "sum(Total)"]


def test_a_changed_row_is_caught(project):
    cfg = load_config(project / "project.yml")
    run_load(cfg, execute=True)
    db = sqlite3.connect(project / "target-test.db")
    db.execute("UPDATE Payments SET Amount = Amount + 1 WHERE PaymentId = 5")
    db.commit()
    db.close()
    rec = run_reconcile(cfg)
    assert rec["summary"]["mismatched"] == 1
    bad = next(t for t in rec["tables"] if t["status"] == "mismatch")
    assert bad["source"].endswith("Payments") and any(not c["match"] and c["check"] == "sum(Amount)" for c in bad["checks"])


def test_overwrite_does_not_double_the_rows_and_append_does(project):
    cfg = load_config(project / "project.yml")
    run_load(cfg, execute=True)
    run_load(cfg, execute=True)
    assert run_reconcile(cfg)["summary"]["matched"] == 5  # overwrite: still the same rows
    cfg.load_mode = "append"
    run_load(cfg, execute=True)
    assert run_reconcile(cfg)["summary"]["mismatched"] == 5  # append: now twice as many


def test_copy_again_only_the_chosen_table(project):
    cfg = load_config(project / "project.yml")
    run_load(cfg, execute=True)
    again = run_load(cfg, execute=True, only=["main.wishbridge.Products"])
    assert [t["status"] for t in again["tables"]].count("loaded") == 5  # the other four keep their last result


def test_a_plan_is_written_without_any_connection(project):
    cfg = load_config(project / "project.yml")
    result = run_load(cfg, execute=False)
    assert result["executed"] is False and not (project / "target-test.db").exists()
    plan = Path(result["plan_file"]).read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS Orders" in plan and "OrderedAt TEXT" in plan


def test_a_missing_file_is_one_failed_table_not_a_crash(project):
    shutil.rmtree(project / "data" / "Payments")
    cfg = load_config(project / "project.yml")
    with pytest.raises(copy_to_target.CopyError, match="No exported files for Payments"):
        run_load(cfg, execute=True)


def test_preflight_and_tables(project):
    cfg = load_config(project / "project.yml")
    assert copy_to_target.source_tables(cfg) == sorted(COUNTS)
    pf = copy_to_target.preflight(cfg)
    assert pf["ready"] and pf["total_rows"] == sum(COUNTS.values())


@pytest.mark.parametrize("target, expected", [
    ("snowflake", ["OrderId NUMBER(38,0)", "OrderedAt TIMESTAMP_NTZ", "Total FLOAT", "Status VARCHAR"]),
    ("fabric", ["[OrderId] BIGINT", "[OrderedAt] DATETIME2(6)", "[Status] VARCHAR(8000)", "IF OBJECT_ID('dbo.Orders', 'U') IS NULL"]),
    ("bigquery", ["OrderId INT64", "OrderedAt DATETIME", "Total FLOAT64", "Status STRING"]),
    ("redshift", ["OrderId BIGINT", "OrderedAt TIMESTAMP", "Total DOUBLE PRECISION"]),
])
def test_create_table_in_each_platforms_types(project, target, expected):
    text = (project / "project.yml").read_text(encoding="utf-8").replace("target: local", f"target: {target}")
    text = text.replace("  path: target-test.db", "  schema: dbo\n  project: p\n  dataset: d\n  database: db\n  account: a\n  user: u\n  warehouse: w\n  server: s\n  host: h")
    (project / "project.yml").write_text(text, encoding="utf-8")
    cfg = load_config(project / "project.yml")
    conn = target_connections.CONNECTORS[target](target_connections.settings_of(cfg), "", project)
    sql = copy_to_target.create_sql(cfg, conn, "Orders", copy_to_target.columns_of(cfg, "dbo.Orders"))
    for part in expected:
        assert part in sql, sql


def test_a_platform_without_settings_or_driver_says_so(project):
    cfg = load_config(project / "project.yml")
    cfg.target = "snowflake"
    cfg.target_connection = {}
    res = target_connections.test_connection(cfg)
    assert not res["ok"] and "Fill in the connection first" in res["message"] and "Account identifier" in res["message"]
    cfg.target_connection = {"account": "x", "user": "u", "warehouse": "w", "database": "d", "schema": "s"}
    if importlib.util.find_spec("snowflake") is None:
        res = target_connections.test_connection(cfg, secret="x")
        assert not res["ok"] and "pip install snowflake-connector-python" in res["message"]
    res = target_connections.test_connection(cfg, secret="")  # no password: asked for, not tried
    assert not res["ok"]


def test_secrets_are_asked_for_only_where_needed():
    assert target_connections.needs_secret("snowflake") and target_connections.needs_secret("redshift")
    assert not target_connections.needs_secret("bigquery") and not target_connections.needs_secret("local")
    assert not target_connections.needs_secret("fabric", {"authentication": "interactive"})
    assert target_connections.needs_secret("fabric", {"authentication": "service-principal"})


# ---------------------------------------------------------------- pipelines: Fabric pipeline -> Snowflake tasks

def _snowflake_project(project):
    text = (project / "project.yml").read_text(encoding="utf-8").replace("target: local", "target: snowflake")
    text = text.replace("  path: target-test.db", "  account: a\n  user: u\n  warehouse: WISHBRIDGE_WH\n  database: WISHBRIDGE_TEST\n  schema: MIGRATION")
    (project / "project.yml").write_text(text, encoding="utf-8")
    return load_config(project / "project.yml")


def test_a_fabric_pipeline_becomes_a_snowflake_task_graph(project):
    from wishbridge.warehouses.fabric.convert import run_convert

    cfg = _snowflake_project(project)
    result = run_convert(cfg)
    pipe = next(f for f in result["files"] if f["file"].endswith("nightly_load.json"))
    assert pipe["kind"] == "pipeline"
    assert {s["step"]: s["result"] for s in pipe["steps"]} == {
        "Load daily orders": "converted", "Refresh sales summary": "needs review", "Copy partner file": "manual", "Score customers": "manual"}
    sql = Path(pipe["final"]).read_text(encoding="utf-8")
    assert "SCHEDULE = 'USING CRON 0 2 * * * Asia/Kolkata'" in sql and "WAREHOUSE = WISHBRIDGE_WH" in sql
    assert "CREATE OR REPLACE TASK MIGRATION.NIGHTLY_LOAD_REFRESH_SALES_SUMMARY" in sql
    assert "AFTER MIGRATION.NIGHTLY_LOAD_LOAD_DAILY_ORDERS" in sql  # waits for the step before it
    assert "AFTER MIGRATION.NIGHTLY_LOAD_REFRESH_SALES_SUMMARY, MIGRATION.NIGHTLY_LOAD_COPY_PARTNER_FILE" in sql  # two predecessors
    assert "CALL MIGRATION.usp_RefreshSummary(1)" in sql  # the procedure moves into the target schema
    assert "CURRENT_TIMESTAMP" in sql and "GETDATE" not in sql  # the SQL is in Snowflake's words
    assert "FIXME" in sql and "-- ALTER TASK MIGRATION.NIGHTLY_LOAD_START RESUME;" in sql  # nothing switched on by itself
    assert any(f["rule"] == "pipeline-manual" for f in pipe["findings"])


def test_a_pipeline_for_another_target_is_listed_for_manual_work(project):
    from wishbridge.warehouses.fabric.convert import run_convert

    cfg = _snowflake_project(project)
    cfg.target = "bigquery"
    pipe = next(f for f in run_convert(cfg)["files"] if f["file"].endswith("nightly_load.json"))
    assert pipe["status"] == "needs-fix" and "Snowflake tasks for now" in pipe["findings"][0]["message"]


def test_other_json_is_not_taken_for_a_pipeline(project):
    from wishbridge.warehouses.fabric.convert import run_convert

    (project / "input" / "notes.json").write_text('{"hello": 1}', encoding="utf-8")
    cfg = _snowflake_project(project)
    assert not any(f["file"].endswith("notes.json") for f in run_convert(cfg)["files"])


# ---------------------------------------------------------------- reading live from the source warehouse

def test_data_is_read_live_from_the_source_and_matches(project, monkeypatch):
    import pandas as pd

    src = sqlite3.connect(project / "source.db")
    for t in COUNTS:
        pd.read_csv(project / "data" / t / f"{t}.csv").to_sql(t, src, index=False)
    src.close()
    text = (project / "project.yml").read_text(encoding="utf-8").replace("method: files\n  files_root: data", "method: live")
    text += ("\nsource_connection:\n  server: x.datawarehouse.fabric.microsoft.com\n  database: wh\n  schema: dbo\n"
             "  authentication: interactive\n  path: source.db\n")
    (project / "project.yml").write_text(text, encoding="utf-8")
    monkeypatch.setitem(target_connections.SOURCE_CONNECTORS, "fabric", target_connections.LocalConnector)
    cfg = load_config(project / "project.yml")
    assert cfg.data_method == "live"
    assert copy_to_target.source_tables(cfg) == ["dbo." + t for t in sorted(COUNTS)]
    result = run_load(cfg, execute=True)
    assert result["summary"]["loaded"] == 5 and result["summary"]["failed"] == 0
    assert run_reconcile(cfg)["summary"] == {"tables": 5, "matched": 5, "mismatched": 0, "errors": 0}
    pf = copy_to_target.preflight(cfg)
    assert pf["ready"] and "(live)" in pf["source_message"] and pf["total_rows"] == sum(COUNTS.values())


def test_live_source_without_settings_or_driver_says_so(project):
    text = (project / "project.yml").read_text(encoding="utf-8").replace("method: files\n  files_root: data", "method: live")
    (project / "project.yml").write_text(text, encoding="utf-8")
    cfg = load_config(project / "project.yml")
    res = target_connections.test_source_connection(cfg)
    assert not res["ok"] and "Fill in the connection to Microsoft Fabric first" in res["message"]


def test_sql_types_become_what_the_column_holds():
    f = target_connections.logical_from_sql
    assert [f("int"), f("bigint"), f("bit"), f("date"), f("datetime2"), f("varchar"), f("float")] == ["int", "int", "bool", "date", "timestamp", "text", "float"]
    assert f("decimal", 12, 2) == "decimal(12,2)" and f("NUMBER", 38, 0) == "int" and f("NUMBER", 18, 4) == "decimal(18,4)"
    assert copy_to_target.render_type("snowflake", "decimal(12,2)") == "NUMBER(12,2)"
    assert copy_to_target.render_type("fabric", "decimal(12,2)") == "DECIMAL(12,2)"
    assert copy_to_target.render_type("bigquery", "decimal(12,2)") == "NUMERIC"


# ---------------------------------------------------------------- the converted code is created on the target

def test_converted_code_and_pipeline_are_created_on_the_target(project):
    from wishbridge.warehouses.fabric.deploy import run_deploy
    from wishbridge.warehouses.fabric.targets import run_convert, split_script, translate

    cfg = load_config(project / "project.yml")
    # the schema of the code follows the target's schema
    text, _ = translate("SELECT * FROM dbo.Orders o JOIN dbo.Customers c ON c.Id = o.CustomerId", "tsql", "snowflake", schema="MIGRATION")
    assert "MIGRATION.Orders" in text and "dbo." not in text
    # a body between $$ stays one statement, a FIXME comment is not a statement
    script = "-- FIXME by hand\nCREATE TABLE a (x INT);\nCREATE TASK t AS EXECUTE IMMEDIATE $$ BEGIN\n  SELECT 1;\n  SELECT 2;\nEND; $$;\n"
    assert [s.split()[1] for s in split_script(script)] == ["TABLE", "TASK"] and len(split_script(script)) == 2
    run_convert(cfg)
    result = run_deploy(cfg)  # the practice target: tables and views are created, data statements wait
    assert result["summary"]["statements"] >= 1
    assert all(r["ok"] for f in result["files"] if f["file"].endswith("01_create_tables.sql") for r in f["results"])


def _table(cfg, name):
    return next(t for t in cfg.tables if t.source.split(".")[-1] == name)


def test_upsert_repairs_changed_and_missing_rows_without_doubling(project):
    cfg = load_config(project / "project.yml")
    run_load(cfg, execute=True)
    db = sqlite3.connect(project / "target-test.db")
    db.execute("UPDATE Orders SET Total = 999999 WHERE OrderId = 5")
    db.execute("DELETE FROM Orders WHERE OrderId IN (6, 7)")
    db.commit()
    db.close()
    cfg.load_mode = "upsert"
    _table(cfg, "Orders").key = ["OrderId"]
    result = copy_to_target.run_load(cfg, execute=True, only=[_table(cfg, "Orders").target])
    row = next(t for t in result["tables"] if t["target"] == _table(cfg, "Orders").target)
    assert row["status"] == "loaded", row.get("error")
    db = sqlite3.connect(project / "target-test.db")
    assert db.execute("SELECT COUNT(*) FROM Orders").fetchone()[0] == 1200  # nothing doubled, the two missing rows are back
    assert db.execute("SELECT Total FROM Orders WHERE OrderId = 5").fetchone()[0] != 999999  # the changed row was updated
    assert not db.execute("SELECT name FROM sqlite_master WHERE name LIKE '%__wb_stg'").fetchone()  # the staging table is gone


def test_upsert_without_a_key_says_what_is_missing(project):
    cfg = load_config(project / "project.yml")
    run_load(cfg, execute=True)
    cfg.load_mode = "upsert"
    result = copy_to_target.run_load(cfg, execute=True, only=[_table(cfg, "Orders").target])
    t = next(t for t in result["tables"] if t["target"] == _table(cfg, "Orders").target)
    assert t["status"] == "failed" and "key" in t["error"]


def test_incremental_adds_only_rows_newer_than_the_target_has(project):
    cfg = load_config(project / "project.yml")
    run_load(cfg, execute=True)
    db = sqlite3.connect(project / "target-test.db")
    cut = db.execute("SELECT OrderedAt FROM Orders ORDER BY OrderedAt LIMIT 1 OFFSET 1000").fetchone()[0]
    gone = db.execute("DELETE FROM Orders WHERE OrderedAt > ?", (cut,)).rowcount
    db.commit()
    db.close()
    assert gone > 0
    cfg.load_mode = "incremental"
    _table(cfg, "Orders").since = "OrderedAt"
    result = copy_to_target.run_load(cfg, execute=True, only=[_table(cfg, "Orders").target])
    t = next(t for t in result["tables"] if t["target"] == _table(cfg, "Orders").target)
    assert t["status"] == "loaded" and t["rows"] == gone
    db = sqlite3.connect(project / "target-test.db")
    assert db.execute("SELECT COUNT(*) FROM Orders").fetchone()[0] == 1200


def test_the_merge_statement_updates_by_key_and_adds_the_new(project):
    cfg = load_config(project / "project.yml")
    cfg.target = "snowflake"
    class C:
        def qualified(self, t): return f"DB.S.{t}"
    sql = copy_to_target.merge_sql(cfg, C(), "Orders", "Orders__wb_stg", ["OrderId", "Total"], ["OrderId"])
    assert sql == ("MERGE INTO DB.S.Orders AS t USING DB.S.Orders__wb_stg AS s ON t.OrderId = s.OrderId "
                   "WHEN MATCHED THEN UPDATE SET Total = s.Total WHEN NOT MATCHED THEN INSERT (OrderId, Total) VALUES (s.OrderId, s.Total);")


def test_newer_compares_dates_as_dates_not_as_text():
    import datetime as dt

    from wishbridge.warehouses.ssis.copy_to_target import _newer

    boundary = dt.datetime(2026, 3, 31, 13, 24, 30)
    assert not _newer("2026-03-31T13:24:30", boundary)  # text with a T is the same moment, not a later one
    assert not _newer("2026-03-31 13:24:30", boundary)
    assert _newer("2026-03-31T13:24:31", boundary) and _newer("2026-04-01", boundary)
    assert not _newer(dt.date(2026, 3, 31), dt.datetime(2026, 3, 31))
    assert _newer(5, 3) and not _newer(3, 5) and _newer("b", "a")
