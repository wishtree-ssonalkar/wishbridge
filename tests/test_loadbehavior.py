"""Load behaviour: what the old ETL does with the data, read from its code."""

import shutil

import pytest

from wishbridge.warehouses.informatica import loadbehavior as lb_inf
from wishbridge.warehouses.informatica.config import load_config as load_inf
from wishbridge.warehouses.ssis import loadbehavior as lb
from wishbridge.warehouses.ssis.config import load_config


def kind(sql, rel="a.sql"):
    return lb.analyze_file(rel, sql, etl=False)


def test_full_reload():
    r = kind("TRUNCATE TABLE dw.DimProduct;\nINSERT INTO dw.DimProduct SELECT * FROM stg.Product;")
    assert r["pattern"] == "full" and r["writes"][0] == "dw.DimProduct"


def test_append():
    assert kind("INSERT INTO dw.Log SELECT * FROM stg.Log;")["pattern"] == "append"


def test_upsert_with_merge():
    r = kind("MERGE INTO dw.Cust AS t USING stg.Cust AS s ON t.id=s.id WHEN MATCHED THEN UPDATE SET t.n=s.n WHEN NOT MATCHED THEN INSERT (id,n) VALUES (s.id,s.n);")
    assert r["pattern"] == "upsert"


def test_incremental_by_last_run_variable():
    r = kind("DECLARE @LastRunDate datetime = (SELECT MAX(RunDate) FROM etl.Control);\n"
             "INSERT INTO dw.Sales SELECT * FROM src.Sales WHERE ModifiedDate > @LastRunDate;")
    assert r["pattern"] == "incremental" and "LastRunDate" in r["key"]


def test_incremental_by_modified_date_filter():
    r = kind("INSERT INTO dw.Orders SELECT * FROM src.Orders WHERE last_modified_date >= '2026-01-01';")
    assert r["pattern"] == "incremental" and r["key"] == "last_modified_date"


def test_change_tracking_is_incremental():
    assert kind("INSERT INTO dw.T SELECT * FROM cdc.fn_cdc_get_all_changes_dbo_T(@from, @to, 'all');")["pattern"] == "incremental"


def test_recent_window_reload():
    r = kind("DELETE FROM dw.FactDailySales WHERE OrderDate >= DATEADD(DAY, -7, CAST(GETDATE() AS DATE));\nINSERT INTO dw.FactDailySales SELECT 1;")
    assert r["pattern"] == "window" and r["window_days"] == 7


def test_comments_are_not_evidence():
    r = kind("-- TRUNCATE TABLE dw.X; MERGE INTO dw.X\nINSERT INTO dw.X SELECT 1;")
    assert r["pattern"] == "append"


def test_a_view_or_definition_is_not_a_load():
    assert kind("CREATE VIEW v AS SELECT * FROM t;") is None
    assert kind("CREATE TABLE dw.T (id int);") is None


def test_in_code_schedule_is_noticed():
    r = kind("EXEC msdb.dbo.sp_add_jobschedule @freq_type=4, @freq_interval=1;\nINSERT INTO dw.T SELECT 1;")
    assert r["scheduled_in_code"]


@pytest.fixture
def ssis(tmp_path):
    shutil.copytree("examples/ssis-demo", tmp_path / "p")
    return load_config(tmp_path / "p" / "project.yml")


def test_ssis_demo_packages(ssis):
    out = lb.analyze(ssis)
    by = {r["file"].split("/")[-1]: r for r in out["files"]}
    assert by["LoadFactSales.dtsx"]["pattern"] == "window" and by["LoadFactSales.dtsx"]["window_days"] == 7
    assert by["LoadDimCustomer.dtsx"]["pattern"] == "upsert"
    assert "dw.FactDailySales" in by["LoadFactSales.dtsx"]["writes"]


def test_corrections_are_kept_when_read_again(ssis):
    lb.analyze(ssis)
    out = lb.confirm(ssis, {"SalesDW_ETL/LoadFactSales.dtsx": {"pattern": "incremental", "key": "OrderDate"}})
    row = next(r for r in out["files"] if r["file"].endswith("LoadFactSales.dtsx"))
    assert row["pattern"] == "incremental" and row["key"] == "OrderDate" and row["confirmed"] and row["detected"] == "window"
    again = lb.analyze(ssis)  # reading the code again keeps what the person said
    assert next(r for r in again["files"] if r["file"].endswith("LoadFactSales.dtsx"))["pattern"] == "incremental"
    with pytest.raises(ValueError):
        lb.confirm(ssis, {"x": {"pattern": "nonsense"}})


def test_informatica_mapping_names_source_and_target(tmp_path):
    shutil.copytree("examples/informatica-demo", tmp_path / "p")
    out = lb_inf.analyze(load_inf(tmp_path / "p" / "project.yml"))
    row = out["files"][0]
    assert row["writes"] == ["ORDERS_CLEAN"] and "ORDERS" in row["reads"] and "Oracle" in row["sources"][0]
