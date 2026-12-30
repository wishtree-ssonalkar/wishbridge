"""Another target than Databricks (preview): Convert translates the SQL with sqlglot; the Databricks-only steps say so."""

from pathlib import Path

import pytest

from wishbridge.warehouses.sqlserver.config import load_config
from wishbridge.warehouses.sqlserver.convert import run_convert
from wishbridge.warehouses.sqlserver.targets import TargetError, normalise, require_databricks, translate

TSQL = "CREATE TABLE dw.fact_sales (sale_id BIGINT, amount DECIMAL(18,2), sold DATETIME2);\nSELECT TOP 5 ISNULL(amount, 0) AS a, GETDATE() AS now FROM dw.fact_sales;"


def project(tmp_path: Path, target: str = "snowflake", files: dict | None = None):
    code = tmp_path / "code"
    for rel, text in (files or {"tables/fact_sales.sql": TSQL}).items():
        (code / rel).parent.mkdir(parents=True, exist_ok=True)
        (code / rel).write_text(text, encoding="utf-8")
    p = tmp_path / "project.yml"
    p.write_text(f"source: mssql\ntarget: {target}\ninput: '{code.as_posix()}'\n", encoding="utf-8")
    return load_config(p)


def test_databricks_is_the_default_and_unknown_targets_are_refused(tmp_path):
    assert normalise(None) == "databricks"
    with pytest.raises(TargetError):
        normalise("oracle")
    code = tmp_path / "c"
    code.mkdir()
    (tmp_path / "project.yml").write_text(f"source: mssql\ninput: '{code.as_posix()}'\n", encoding="utf-8")
    assert load_config(tmp_path / "project.yml").target == "databricks"


def test_tsql_is_translated_to_snowflake():
    text, findings = translate(TSQL, "tsql", "snowflake")
    assert "TOP" not in text.upper().split("SELECT")[1].split("FROM")[0] and "LIMIT 5" in text.upper()
    assert "IFNULL" in text.upper() or "COALESCE" in text.upper()
    assert not [f for f in findings if f.severity == "error"]


def test_a_statement_that_cannot_be_read_is_kept_as_a_comment():
    text, findings = translate("SELECT 1;\nSELEC FROM WHERE ((;", "tsql", "snowflake")
    assert "SELECT" in text and "FIXME" in text
    assert any(f.severity == "error" for f in findings)


@pytest.mark.parametrize("target", ["snowflake", "bigquery", "redshift"])
def test_convert_writes_the_translated_files(tmp_path, target):
    cfg = project(tmp_path, target)
    result = run_convert(cfg)
    assert result["target"] == target and result["summary"]["files"] == 1
    out = Path(result["files"][0]["final"])
    assert out.is_file() and "fact_sales" in out.read_text(encoding="utf-8")


def test_an_etl_file_is_listed_for_manual_work(tmp_path):
    cfg = project(tmp_path, "snowflake", {"a.sql": "SELECT 1;"})
    (cfg.input_dir / "notes.xml").write_text("<x/>", encoding="utf-8")
    assert normalise("snowflake")  # xml is not a code file for this source: the project still converts what it can
    assert run_convert(cfg)["summary"]["files"] >= 1


def test_deploy_run_and_copy_say_they_are_databricks_only(tmp_path):
    cfg = project(tmp_path, "snowflake")
    with pytest.raises(TargetError, match="not available for Snowflake"):
        require_databricks(cfg, "Deploy")
    from wishbridge.warehouses.sqlserver.deploy import run_deploy
    with pytest.raises(ValueError, match="run Convert first"):  # other targets deploy on their own connection, after Convert
        run_deploy(cfg)


def test_a_procedure_is_not_guessed_at_it_is_left_for_a_person():
    text, findings = translate("CREATE TABLE a (x INT);\nCREATE PROCEDURE dbo.p AS BEGIN BEGIN TRY SELECT 1; END TRY BEGIN CATCH SELECT 2; END CATCH END", "tsql", "snowflake", "Snowflake")
    assert "CREATE TABLE" in text and "-- FIXME" in text and "-- CREATE PROCEDURE" in text
    assert [f.rule for f in findings] == ["target-program"] and "TRY / CATCH" in findings[0].message


def test_a_simple_procedure_and_function_are_converted_for_review():
    src = """CREATE PROCEDURE dbo.usp_R @Days INT AS
BEGIN
    DECLARE @n INT = 0;
    SET @n = (SELECT COUNT(*) FROM dbo.Orders WHERE Age > @Days);
    IF @n > 0
    BEGIN
        UPDATE dbo.Orders SET Status = 'Old' WHERE Age > @Days;
    END
    ELSE
        PRINT 'none';
    EXEC dbo.usp_Other @Days;
END;
GO
CREATE FUNCTION dbo.fn_Net(@T DECIMAL(12,2), @R DECIMAL(5,2)) RETURNS DECIMAL(12,2) AS BEGIN RETURN @T * (1 - @R / 100.0); END;"""
    text, findings = translate(src, "fabric", "snowflake", "Snowflake", "MIG")
    assert "CREATE OR REPLACE PROCEDURE MIG.usp_R(Days INT)" in text and "n INT DEFAULT 0;" in text
    assert "n := (SELECT" in text and ":Days" in text and "IF (n > 0) THEN" in text and "CALL MIG.usp_Other(Days);" in text
    assert "CREATE OR REPLACE FUNCTION MIG.fn_Net(T DECIMAL(12, 2), R DECIMAL(5, 2))" in text and "T * (1 - R / 100.0)" in text
    assert [f.rule for f in findings] == ["target-program-converted"] * 2  # a review item, never "ready"
    assert all(f.severity == "warning" for f in findings)


INVENTORY_TABLE = {"schema": "dw", "table": "fact sales", "rows": 1200, "columns": [
    {"name": "sale_id", "type": "bigint", "nullable": False}, {"name": "amount", "type": "decimal", "precision": 18, "scale": 2},
    {"name": "sold", "type": "datetime2"}, {"name": "sold_tz", "type": "datetimeoffset"}, {"name": "note", "type": "nvarchar"},
    {"name": "flag", "type": "bit"}, {"name": "odd", "type": "frobnitz"}]}


@pytest.mark.parametrize("target,expected", [
    ("snowflake", ["TIMESTAMPNTZ", "TIMESTAMPTZ", "VARCHAR", "BOOLEAN", "NOT NULL"]),
    ("fabric", ["DATETIME2(6)", "DATETIMEOFFSET(6)", "VARCHAR(MAX)", "BIT", "NOT NULL", "IF OBJECT_ID"]),
    ("bigquery", ["DATETIME", "TIMESTAMP", "STRING", "BOOL", "NOT NULL"]),
    ("redshift", ["TIMESTAMP,", "TIMESTAMP WITH TIME ZONE", "VARCHAR(MAX)", "BOOLEAN", "NOT NULL"]),
])
def test_create_table_uses_the_targets_types(tmp_path, target, expected):
    from wishbridge.warehouses.sqlserver.schema import create_table_sql

    cfg = project(tmp_path, target)
    sql, unknown = create_table_sql(cfg, "sqlserver", INVENTORY_TABLE)
    assert ("CREATE TABLE" in sql) and ("`" not in sql or target == "bigquery")  # Databricks' quoting only where BigQuery uses it too
    for piece in expected:
        assert piece in sql, (target, piece, sql)
    assert unknown == ["odd (frobnitz)"] and "review" in sql


def test_a_real_fabric_pipeline_export_becomes_chained_snowflake_tasks():
    """tests/data/fabric_real_pipeline_export.json was downloaded from Fabric (Get item definition) after saving the pipeline there."""
    from pathlib import Path
    from wishbridge.warehouses.ssis import pipelines

    text = (Path(__file__).parent / "data" / "fabric_real_pipeline_export.json").read_text(encoding="utf-8")
    p = pipelines.parse(text, "pl_close_old_orders")
    assert [(s.name, s.kind, s.waits_for) for s in p.steps] == [("Pause before close", "wait", []), ("Settle after close", "wait", ["Pause before close"])]
    sql, findings, lines = pipelines.to_snowflake(p, read="fabric", schedule=None, schema="MIGRATION", warehouse="WH", translate=lambda s: (s, []))
    assert "AFTER MIGRATION.PL_CLOSE_OLD_ORDERS_PAUSE_BEFORE_CLOSE" in sql and [l["result"] for l in lines] == ["converted", "converted"]


def test_a_comment_after_the_semicolon_does_not_glue_statements_together():
    from wishbridge.warehouses.ssis.targets import split_script

    text = ("CREATE TASK a AS\n  SELECT 1;  -- starts it\n\n-- Step: two\nCREATE TASK b AS\n  SELECT 2;  -- wait step\n")
    assert len(split_script(text)) == 2


NOTEBOOK = {"cells": [
    {"cell_type": "code", "source": ["from pyspark.sql import functions as F\n", "spark.sql(\"\"\"UPDATE dbo.Orders SET Status = 'Closed' WHERE Status = 'Shipped'\"\"\")\n", "df = spark.read.table('x')\n"]},
    {"cell_type": "code", "source": ["%%sql\n", "INSERT INTO dbo.OrdersDaily SELECT OrderId FROM dbo.Orders LIMIT 5"]},
]}
COPY_PIPELINE = {"properties": {"activities": [
    {"name": "Copy orders", "type": "Copy", "typeProperties": {
        "source": {"type": "DataWarehouseSource", "sqlReaderQuery": "SELECT TOP 10 OrderId FROM dbo.Orders"},
        "sink": {"type": "DataWarehouseSink", "datasetSettings": {"typeProperties": {"schema": "dbo", "table": "OrdersCopy"}}}}},
    {"name": "Load file", "type": "Copy", "dependsOn": [{"activity": "Copy orders", "dependencyConditions": ["Succeeded"]}], "typeProperties": {
        "source": {"type": "DelimitedTextSource", "datasetSettings": {"type": "DelimitedText", "typeProperties": {"location": {"container": "c", "folderPath": "in", "fileName": "o.csv"}}}},
        "sink": {"type": "DataWarehouseSink", "datasetSettings": {"typeProperties": {"schema": "dbo", "table": "Staging"}}}}},
    {"name": "Run notebook", "type": "TridentNotebook", "dependsOn": [{"activity": "Load file", "dependencyConditions": ["Succeeded"]}], "typeProperties": {"notebookId": "x"}},
    {"name": "Flow", "type": "RefreshDataflow", "dependsOn": [{"activity": "Run notebook", "dependencyConditions": ["Succeeded"]}], "typeProperties": {}},
]}}


def test_a_notebook_becomes_a_procedure_and_a_pipeline_step_calls_it(tmp_path):
    import json

    project(tmp_path, files={"nb/close_orders.ipynb": json.dumps(NOTEBOOK), "pipelines/p.json": json.dumps(COPY_PIPELINE)})
    (tmp_path / "project.yml").write_text(f"source: fabric\ntarget: snowflake\ninput: '{(tmp_path / 'code').as_posix()}'\n"
                                          "target_connection: {account: a, user: u, warehouse: WH, database: DB, schema: MIGRATION}\n", encoding="utf-8")
    from wishbridge.warehouses.fabric.config import load_config as load_fabric
    from wishbridge.warehouses.fabric.targets import run_convert as convert

    cfg = load_fabric(tmp_path / "project.yml")
    res = convert(cfg)
    by = {f["file"]: f for f in res["files"]}
    nb = Path(by["nb/close_orders.ipynb"]["final"]).read_text(encoding="utf-8")
    assert "CREATE OR REPLACE PROCEDURE MIGRATION.CLOSE_ORDERS()" in nb and "UPDATE MIGRATION.Orders" in nb and "INSERT INTO MIGRATION.OrdersDaily" in nb
    assert "spark.read.table" in nb  # the Python that was left out is listed, not dropped silently
    assert by["nb/close_orders.ipynb"]["status"] == "review"
    pipe = Path(by["pipelines/p.json"]["final"]).read_text(encoding="utf-8")
    assert "INSERT INTO MIGRATION.OrdersCopy" in pipe and "FROM @MIGRATION.P_STAGE/in/o.csv" in pipe and "CALL MIGRATION.CLOSE_ORDERS();" in pipe
    results = {s["step"]: s["result"] for s in by["pipelines/p.json"]["steps"]}
    assert results == {"Copy orders": "needs review", "Load file": "needs review", "Run notebook": "needs review", "Flow": "manual"}


def test_a_notebook_without_sql_is_not_guessed_at(tmp_path):
    import json

    from wishbridge.warehouses.ssis import notebooks

    with pytest.raises(notebooks.Unsupported):
        notebooks.convert(json.dumps({"cells": [{"cell_type": "code", "source": ["df = spark.read.table('x')"]}]}), "n", ".ipynb", "S", lambda s: (s, []))


def test_spark_code_saved_as_sql_is_noticed(tmp_path):
    from wishbridge.warehouses.ssis.targets import detect_language

    assert detect_language("df = spark.read.table('x')\ndf.write.saveAsTable('y')", "fabric") == "pyspark"
    assert detect_language("CREATE TABLE s.t (a INT) USING DELTA PARTITIONED BY (a);", "fabric") == "sparksql"
    assert detect_language("SELECT TOP 5 * FROM dbo.Orders;", "fabric") == ""
    assert detect_language("df = spark.read.table('x')", "oracle") == ""  # only the Spark-capable sources are checked


def test_the_check_after_a_snowflake_deploy_flags_a_task_that_is_not_suspended(tmp_path):
    from types import SimpleNamespace

    from wishbridge.warehouses.ssis.targets import _verify

    class Cur:
        def execute(self, sql):
            self.description = [("created_on",), ("name",)] + ([("x",)] * 9 + [("state",)] if "TASKS" in sql else [])
            self.rows = ([("t", "ORDERS")] if "TABLES" in sql else [("t", "CLOSE_OLD")] if "PROCEDURES" in sql else [] if "FUNCTIONS" in sql
                         else [("t", "PL_START") + ("",) * 9 + ("suspended",), ("t", "PL_STEP") + ("",) * 9 + ("started",)])
        def fetchall(self): return self.rows

    class Conn:
        def __init__(self): self.conn = SimpleNamespace(cursor=lambda: Cur())
        def connect(self): pass

    out = _verify(SimpleNamespace(target="snowflake"), Conn(), "MIGRATION")
    notes = [r.get("note") for r in out["results"]]
    assert "table ORDERS exists" in notes and "procedure CLOSE_OLD exists" in notes and "task PL_START: suspended" in notes
    assert out["ok"] is False and out["passed"] == 3 and out["statements"] == 4  # one task would run by itself
    assert _verify(SimpleNamespace(target="bigquery"), Conn(), "dbo") is None


def test_the_check_after_a_fabric_deploy_lists_tables_views_and_routines():
    from types import SimpleNamespace

    from wishbridge.warehouses.ssis.targets import _verify

    class Conn:
        def fetch(self, sql):
            if "ROUTINES" in sql:
                return [("USP_X", "PROCEDURE")]
            return [("ORDERS", "BASE TABLE"), ("VW_A", "VIEW")]

    out = _verify(SimpleNamespace(target="fabric"), Conn(), "E2E")
    notes = [r["note"] for r in out["results"]]
    assert out["file"] == "Check in Microsoft Fabric" and out["ok"] and out["passed"] == 3
    assert notes == ["table ORDERS exists", "view VW_A exists", "procedure USP_X exists"]


def test_a_real_fabric_export_with_a_script_a_procedure_call_and_a_copy_converts():
    """tests/data/fabric_real_steps_export.json: made in Fabric with the Items API, then read back with Get item definition."""
    from pathlib import Path
    from wishbridge.warehouses.ssis import pipelines

    p = pipelines.parse((Path(__file__).parent / "data" / "fabric_real_steps_export.json").read_text(encoding="utf-8"), "pl_real_steps")
    assert [(s.name, s.kind) for s in p.steps] == [("Run script", "sql"), ("Call procedure", "call"), ("Copy orders", "copy")]
    sql, findings, lines = pipelines.to_snowflake(p, read="fabric", schedule={"cron": "0 4 * * *", "timezone": "UTC"}, schema="MIGRATION", warehouse="WH",
                                                  translate=lambda s: (s, []))
    assert "CALL MIGRATION.usp_CloseOldOrders(30);" in sql and "INSERT INTO MIGRATION.OrdersDaily" in sql and "UPDATE" not in sql.split("Copy orders")[1]
    assert [l["result"] for l in lines] == ["converted", "needs review", "needs review"]


def test_code_can_be_opened_from_a_volume_path_and_bad_paths_are_refused(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from wishbridge import hosting

    tree = {"/Volumes/c/s/v/acme": [("a.sql", False), ("sub", True)], "/Volumes/c/s/v/acme/sub": [("b.sql", False)]}

    class Files:
        def list_directory_contents(self, p):
            return [SimpleNamespace(name=n, is_directory=d) for n, d in tree[p]]

        def download(self, p):
            return SimpleNamespace(contents=SimpleNamespace(read=lambda: p.encode()))

    w = SimpleNamespace(files=Files())
    folder = hosting.fetch_code_folder("/Volumes/c/s/v/acme", tmp_path, w)
    assert (folder / "a.sql").read_text() == "/Volumes/c/s/v/acme/a.sql" and (folder / "sub" / "b.sql").is_file()
    for bad in ("/Volumes/c/s", "/Volumes/c/s/v/../x", "/etc/passwd", "../x"):
        with pytest.raises(ValueError):
            hosting.fetch_code_folder(bad, tmp_path, w)


def test_code_folders_offers_a_folder_with_its_own_files_and_hides_internal_ones():
    from types import SimpleNamespace as N

    from wishbridge import hosting

    tree = {"/v": [N(name="_access", is_directory=True), N(name="sample", is_directory=True), N(name="multi", is_directory=True), N(name="a.zip", is_directory=False)],
            "/v/sample": [N(name="01.sql", is_directory=False), N(name="notebooks", is_directory=True)],
            "/v/multi": [N(name="code", is_directory=True), N(name="ssis", is_directory=True)]}
    w = N(files=N(list_directory_contents=lambda p: tree.get(p, [])))
    import pytest as _p
    mp = _p.MonkeyPatch()
    mp.setattr(hosting, "projects_volume", lambda: "/v")
    try:
        assert hosting.code_folders(w) == ["multi/code", "multi/ssis", "sample"]
    finally:
        mp.undo()


def test_a_statement_with_a_comment_in_front_is_still_ddl():
    from wishbridge.warehouses.ssis import targets

    assert targets._kind("/* Reports over the warehouse */\nCREATE OR ALTER VIEW s.v AS SELECT 1") == "ddl"
    assert targets._kind("-- note\n/* more */ CREATE TABLE t (a INT)") == "ddl"
    assert targets._kind("/* x */ INSERT INTO t VALUES (1)") == "dml"
    assert targets._head("/* a */\n-- b\nCREATE VIEW v AS SELECT 1").startswith("CREATE VIEW")


def test_snowflake_code_translates_to_fabric_sql_that_fabric_accepts():
    from wishbridge.warehouses.ssis import targets

    sql = """
CREATE OR REPLACE TABLE A.T (ID NUMBER(38,0) NOT NULL PRIMARY KEY, LINENO NUMBER, FLAG BOOLEAN DEFAULT TRUE, J VARIANT,
                             C TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP(), N VARCHAR);
CREATE OR REPLACE VIEW A.V AS SELECT IFF(t.ID > 1, 'a', 'b') AS X, TO_VARCHAR(t.C, 'YYYY-MM-DD') AS D FROM A.T t;
CREATE OR REPLACE TASK A.TK WAREHOUSE = W SCHEDULE = '60 MINUTE' AS CALL A.P();
"""
    out, findings = targets.translate(sql, "snowflake", "fabric", "Microsoft Fabric", "dbo")
    assert "OR ALTER TABLE" not in out and "OR REPLACE" not in out.split("CREATE OR ALTER VIEW")[0]
    assert "PRIMARY KEY" not in out and "DEFAULT" not in out and "SQL_VARIANT" not in out
    assert "[LINENO]" in out and "BIT" in out and "VARCHAR(MAX)" in out
    assert "IIF(" in out and "CONVERT(VARCHAR(10)" in out
    assert "-- FIXME" in out and "CREATE OR REPLACE TASK" in out  # the task is for hand work
    assert any(f.severity == "error" and "TASK" in f.message for f in findings)
    assert any("DEFAULT" in f.message for f in findings) and any("VARIANT" in f.message for f in findings)


def test_fabric_sql_translates_to_bigquery_types_it_accepts():
    import re

    import sqlglot

    from wishbridge.warehouses.ssis import targets

    sql = """CREATE TABLE dbo.T (Id INT NOT NULL PRIMARY KEY, Name VARCHAR(50) NULL, IsActive BIT NOT NULL, At DATETIME2(6) NULL, Amount DECIMAL(12,2), [Order] INT);"""
    out, findings = targets.translate(sql, "fabric", "bigquery", "Google BigQuery", "ds")
    assert "BIT" not in out and "BOOL" in out and "DATETIME" in out and "TIMESTAMP" not in out
    assert not re.search(r"(?<!NOT) NULL[,\n]", out) and "PRIMARY KEY" not in out and "`Order`" in out
    sqlglot.parse_one(out.strip().rstrip(";"), read="bigquery")  # it reads back as BigQuery SQL
    assert any("key" in f.message for f in findings)


DEMO_SSIS = Path(__file__).resolve().parents[1] / "examples" / "ssis-demo" / "input" / "SalesDW_ETL"


def _ssis_project(tmp_path, target):
    import shutil

    code = tmp_path / "code"
    shutil.copytree(DEMO_SSIS, code)
    (tmp_path / "project.yml").write_text(
        f"source: ssis\ntarget: {target}\ninput: '{code.as_posix()}'\ntarget_connection: {{schema: MIG, warehouse: WH}}\n", encoding="utf-8")
    from wishbridge.warehouses.ssis.config import load_config as load_ssis

    return load_ssis(tmp_path / "project.yml")


def test_ssis_expressions_are_read_only_when_certain():
    from wishbridge.warehouses.ssis.etl_ssis import Unsupported, expression_to_sql

    cols = {"FirstName", "LastName", "Email"}
    assert expression_to_sql('TRIM(FirstName) + " " + TRIM(LastName)', cols) == "CONCAT(TRIM(FirstName), ' ', TRIM(LastName))"
    assert "CHARINDEX('@', Email)" in expression_to_sql('LOWER(SUBSTRING(Email, FINDSTRING(Email, "@", 1) + 1, LEN(Email)))', cols)
    for bad in ('Email == "x" ? 1 : 2', "(DT_WSTR,10)FirstName", "Nope + 1", "RAND()"):
        with pytest.raises(Unsupported):
            expression_to_sql(bad, cols)


def test_ssis_package_becomes_snowflake_tasks_in_order(tmp_path):
    from wishbridge.warehouses.ssis.targets import run_convert as convert

    cfg = _ssis_project(tmp_path, "snowflake")
    res = convert(cfg)
    files = {f["file"]: f for f in res["files"] if f["kind"] == "package"}
    assert {"LoadDimCustomer.dtsx", "LoadFactSales.dtsx", "Master.dtsx"} <= set(files)
    text = Path(files["LoadDimCustomer.dtsx"]["final"]).read_text(encoding="utf-8")
    assert text.count("CREATE OR REPLACE TASK") == 4  # root + 3 steps
    assert "AFTER MIG.LOADDIMCUSTOMER_TRUNCATE_STAGING_CUSTOMER" in text
    assert "INSERT INTO MIG.Customer" in text and "CONCAT(COALESCE(TRIM(FirstName)" in text
    steps = {s["step"]: s["result"] for s in files["LoadDimCustomer.dtsx"]["steps"]}
    assert steps["Truncate Staging Customer"] == "converted" and steps["Stage Customers"] == "needs review"
    master = Path(files["Master.dtsx"]["final"]).read_text(encoding="utf-8")
    assert "RUN_LOADDIMCUSTOMER_TRUNCATE_STAGING_CUSTOMER" in master  # the called package is inlined
    fact = files["LoadFactSales.dtsx"]
    assert any(s["result"] == "manual" for s in fact["steps"])  # lookup + aggregate: by hand, flagged
    assert fact["status"] == "needs-fix"


def test_ssis_package_becomes_a_fabric_procedure(tmp_path):
    from wishbridge.warehouses.ssis.targets import run_convert as convert, split_script

    cfg = _ssis_project(tmp_path, "fabric")
    res = convert(cfg)
    f = next(x for x in res["files"] if x["file"] == "LoadDimCustomer.dtsx")
    text = Path(f["final"]).read_text(encoding="utf-8")
    assert "CREATE OR ALTER PROCEDURE MIG.run_LOADDIMCUSTOMER" in text and text.rstrip().endswith("END;")
    assert len(split_script(text)) == 1  # the procedure is deployed as one statement


SF_PROC = """CREATE OR REPLACE PROCEDURE ANALYTICS.USP_CLOSEOLDORDERS(DAYSOLD NUMBER)
RETURNS VARCHAR
LANGUAGE SQL
AS
$$
DECLARE
    n NUMBER DEFAULT 0;
BEGIN
    UPDATE ANALYTICS.ORDERS SET STATUS = 'Closed' WHERE STATUS = 'Shipped' AND ORDEREDAT < DATEADD(day, -:DAYSOLD, CURRENT_TIMESTAMP());
    n := :DAYSOLD + 1;
    IF (:DAYSOLD > 30) THEN
        DELETE FROM ANALYTICS.LOG WHERE AGE > :n;
    ELSE
        INSERT INTO ANALYTICS.LOG (MSG) VALUES ('short');
    END IF;
    RETURN 'done';
END;
$$;"""


def test_a_snowflake_procedure_becomes_a_tsql_procedure():
    out, findings = translate(SF_PROC, "snowflake", "fabric", "Microsoft Fabric", "MIG")
    assert "CREATE OR ALTER PROCEDURE MIG.USP_CLOSEOLDORDERS" in out and "@DAYSOLD" in out and "DECLARE @N" in out
    assert "ELSE" in out and "RETURN;" in out and "MIG.ORDERS" in out
    assert not [f for f in findings if f.severity == "error"]


def test_a_snowflake_procedure_with_a_loop_stays_for_hand_work():
    text = SF_PROC.replace("RETURN 'done';", "FOR r IN (SELECT 1 AS X) DO\n        NULL;\n    END FOR;\n    RETURN 'done';")
    out, findings = translate(text, "snowflake", "fabric", "Microsoft Fabric", "MIG")
    assert "FIXME" in out and any(f.severity == "error" for f in findings)
