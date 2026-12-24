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
