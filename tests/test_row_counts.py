"""The exact counts the data migration report shows: tables and rows, source against Databricks."""

from wishbridge.warehouses.ssis.reconcile import row_counts


def table(name, source, target, status="match"):
    return {"source": f"dbo.{name}", "target": f"c.s.{name}", "status": status,
            "checks": [{"check": "row_count", "source": source, "target": target, "match": source == target},
                       {"check": "sum(x)", "source": 1, "target": 1, "match": True}]}


def test_counts_tables_and_rows():
    got = row_counts([table("a", 10, 10), table("b", "5", "4", "mismatch"),
                      {"source": "dbo.c", "target": "c.s.c", "status": "error", "error": "no such table"}])
    assert (got["source_tables"], got["databricks_tables"]) == (3, 2)  # the failed table is not in Databricks
    assert (got["source_rows"], got["databricks_rows"]) == (15, 14)
    assert [(r["table"], r["source"], r["databricks"], r["difference"]) for r in got["rows"]] == [
        ("c.s.a", 10, 10, 0), ("c.s.b", 5, 4, -1), ("c.s.c", None, None, None)]


def test_nothing_reconciled_gives_zeros():
    got = row_counts([])
    assert got["rows"] == [] and got["source_rows"] == 0 and got["databricks_rows"] == 0


def test_the_run_page_lists_every_table_with_both_counts():
    from wishbridge.warehouses.ssis.runner import _reconcile_lines

    lines = _reconcile_lines({"tables": [table("a", 1200, 1200), table("b", 5, 4, "mismatch")]})
    assert lines == ["✅ c.s.a: 1,200 rows in the source, 1,200 in Databricks",
                     "❌ c.s.b: 5 rows in the source, 4 in Databricks (mismatch)"]
