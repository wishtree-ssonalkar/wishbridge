"""Write a small sample warehouse, as a Microsoft Fabric project would hand it over: T-SQL code and exported data files.

    python tools/make_fabric_sample.py            -> examples/fabric-sample/  and  examples/fabric-sample.zip

The data is made up and always the same (fixed seed), with the things that break copies: missing values, commas and
quotes in text, accents, dates, timestamps, yes/no columns and decimals. Use it to try Fabric -> Snowflake / BigQuery /
Redshift (or the local test database) without a real project.
"""

from __future__ import annotations

import csv
import json
import random
import sys
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "examples" / "fabric-sample"

SCHEMA = """-- Sample warehouse (Microsoft Fabric / T-SQL)
CREATE TABLE dbo.Customers (
    CustomerId   INT          NOT NULL,
    FullName     VARCHAR(100) NOT NULL,
    Email        VARCHAR(150) NULL,
    Country      VARCHAR(40)  NULL,
    IsActive     BIT          NOT NULL,
    JoinedOn     DATE         NOT NULL
);

CREATE TABLE dbo.Products (
    ProductId    INT           NOT NULL,
    Name         VARCHAR(120)  NOT NULL,
    Category     VARCHAR(40)   NULL,
    UnitPrice    DECIMAL(10,2) NOT NULL
);

CREATE TABLE dbo.Orders (
    OrderId      INT          NOT NULL,
    CustomerId   INT          NOT NULL,
    OrderedAt    DATETIME2(6) NOT NULL,
    Status       VARCHAR(20)  NOT NULL,
    Total        DECIMAL(12,2) NULL
);

CREATE TABLE dbo.OrderItems (
    OrderId      INT           NOT NULL,
    LineNo       INT           NOT NULL,
    ProductId    INT           NOT NULL,
    Quantity     INT           NOT NULL,
    LinePrice    DECIMAL(12,2) NOT NULL
);

CREATE TABLE dbo.Payments (
    PaymentId    INT           NOT NULL,
    OrderId      INT           NOT NULL,
    PaidAt       DATETIME2(6)  NULL,
    Amount       DECIMAL(12,2) NOT NULL,
    Method       VARCHAR(20)   NULL
);
"""

REPORTS = """-- Reports over the sample warehouse
CREATE VIEW dbo.vw_SalesByCountry AS
SELECT c.Country,
       COUNT(DISTINCT o.OrderId)  AS Orders,
       SUM(oi.Quantity * oi.LinePrice) AS Revenue
FROM dbo.Orders o
JOIN dbo.Customers c ON c.CustomerId = o.CustomerId
JOIN dbo.OrderItems oi ON oi.OrderId = o.OrderId
WHERE o.OrderedAt >= DATEADD(month, -12, GETDATE())
GROUP BY c.Country;

SELECT TOP 10 p.Name, SUM(oi.Quantity) AS Sold
FROM dbo.OrderItems oi
JOIN dbo.Products p ON p.ProductId = oi.ProductId
GROUP BY p.Name
ORDER BY Sold DESC;
"""

PROCEDURE = """-- A stored procedure: moved by hand (listed as a manual task for the other platforms)
CREATE PROCEDURE dbo.usp_CloseOldOrders @DaysOld INT
AS
BEGIN
    UPDATE dbo.Orders
    SET Status = 'Closed'
    WHERE Status = 'Shipped' AND OrderedAt < DATEADD(day, -@DaysOld, GETDATE());
END;
"""

# A Fabric (Data Factory) pipeline as it is exported: activities and what each one waits for
PIPELINE = {
    "properties": {
        "activities": [
            {"name": "Load daily orders", "type": "Script", "dependsOn": [],
             "typeProperties": {"scripts": [{"type": "NonQuery", "text":
                 "INSERT INTO dbo.OrdersDaily SELECT OrderId, CustomerId, OrderedAt, Total FROM dbo.Orders WHERE OrderedAt >= DATEADD(day, -1, GETDATE())"}]}},
            {"name": "Refresh sales summary", "type": "SqlServerStoredProcedure",
             "dependsOn": [{"activity": "Load daily orders", "dependencyConditions": ["Succeeded"]}],
             "typeProperties": {"storedProcedureName": "[dbo].[usp_RefreshSummary]",
                                "storedProcedureParameters": {"DaysBack": {"value": "1", "type": "Int32"}}}},
            {"name": "Copy partner file", "type": "Copy", "dependsOn": [],
             "typeProperties": {"source": {"type": "DelimitedTextSource"}, "sink": {"type": "DataWarehouseSink"}}},
            {"name": "Score customers", "type": "TridentNotebook",
             "dependsOn": [{"activity": "Refresh sales summary", "dependencyConditions": ["Succeeded"]},
                           {"activity": "Copy partner file", "dependencyConditions": ["Succeeded"]}],
             "typeProperties": {"notebookId": "00000000-0000-0000-0000-000000000000"}},
        ]
    }
}

COUNTRIES = ["India", "Germany", "Brazil", "United States", "Côte d'Ivoire", "Japan", "Norway"]
CATEGORIES = ["Books", "Toys", "Garden", "Kitchen", "Sports", None]
STATUSES = ["New", "Paid", "Shipped", "Closed", "Cancelled"]
METHODS = ["card", "bank", "wallet", None]
FIRST = ["Asha", "Bruno", "Chloé", "Dev", "Elena", "Farid", "Greta", "Hiro", "Ines", "Jonas", "Kavya", "Liam"]
LAST = ["Rao", "Silva", "Müller", "Patel", "Nakamura", "Haugen", "O'Neil", "Traoré", "Kim", "Costa"]


def _write(folder: Path, name: str, header: list[str], rows: list[list]) -> None:
    d = folder / "data" / name
    d.mkdir(parents=True, exist_ok=True)
    with (d / f"{name}.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(["" if v is None else v for v in r] for r in rows)


def build(folder: Path = OUT, customers: int = 300, orders: int = 1200) -> dict[str, int]:
    rnd = random.Random(42)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "input").mkdir(exist_ok=True)
    (folder / "input" / "01_create_tables.sql").write_text(SCHEMA, encoding="utf-8")
    (folder / "input" / "02_reports.sql").write_text(REPORTS, encoding="utf-8")
    (folder / "input" / "03_procedure.sql").write_text(PROCEDURE, encoding="utf-8")
    (folder / "input" / "pipelines").mkdir(exist_ok=True)
    (folder / "input" / "pipelines" / "nightly_load.json").write_text(json.dumps(PIPELINE, indent=2), encoding="utf-8")

    cust = []
    for i in range(1, customers + 1):
        name = f"{rnd.choice(FIRST)} {rnd.choice(LAST)}"
        email = None if i % 17 == 0 else f"{name.lower().replace(' ', '.').replace(chr(39), '')}{i}@example.com"
        cust.append([i, name, email, rnd.choice(COUNTRIES), rnd.choice(["true", "true", "false"]),
                     (date(2022, 1, 1) + timedelta(days=rnd.randint(0, 1000))).isoformat()])
    prods = [[i, f'{rnd.choice(["Deluxe", "Basic", "Pro"])} item, size {i}' + (' "limited"' if i % 9 == 0 else ""),
              rnd.choice(CATEGORIES), f"{rnd.uniform(2, 250):.2f}"] for i in range(1, 61)]
    ords, items, pays = [], [], []
    pid = 1
    for o in range(1, orders + 1):
        placed = datetime(2025, 1, 1) + timedelta(seconds=rnd.randint(0, 600 * 24 * 3600))
        lines, total = rnd.randint(1, 4), 0.0
        for ln in range(1, lines + 1):
            p = rnd.choice(prods)
            q, price = rnd.randint(1, 5), float(p[3])
            items.append([o, ln, p[0], q, f"{price:.2f}"])
            total += q * price
        status = rnd.choice(STATUSES)
        ords.append([o, rnd.randint(1, customers), placed.strftime("%Y-%m-%d %H:%M:%S.%f"), status,
                     None if o % 41 == 0 else f"{total:.2f}"])
        if status in ("Paid", "Shipped", "Closed"):
            paid = placed + timedelta(hours=rnd.randint(1, 72))
            pays.append([pid, o, None if pid % 23 == 0 else paid.strftime("%Y-%m-%d %H:%M:%S.%f"), f"{total:.2f}", rnd.choice(METHODS)])
            pid += 1
    _write(folder, "Customers", ["CustomerId", "FullName", "Email", "Country", "IsActive", "JoinedOn"], cust)
    _write(folder, "Products", ["ProductId", "Name", "Category", "UnitPrice"], prods)
    _write(folder, "Orders", ["OrderId", "CustomerId", "OrderedAt", "Status", "Total"], ords)
    _write(folder, "OrderItems", ["OrderId", "LineNo", "ProductId", "Quantity", "LinePrice"], items)
    _write(folder, "Payments", ["PaymentId", "OrderId", "PaidAt", "Amount", "Method"], pays)

    tables = ["Customers", "Products", "Orders", "OrderItems", "Payments"]
    (folder / "project.yml").write_text(
        "# Sample: Microsoft Fabric -> a local test database (change `target:` to snowflake / bigquery / redshift / fabric\n"
        "# and fill in target_connection to try the real platform). Paths are relative to this file.\n"
        "name: fabric-sample\nsource: fabric\ntarget: local\ninput: input\noutput: output\nphase: data-migration\n\n"
        "target_connection:\n  path: target-test.db\n\n"
        "# Fabric pipeline schedules are not in the pipeline file: say when each pipeline runs\n"
        "pipeline_schedules:\n  nightly_load: {cron: \"0 2 * * *\", timezone: Asia/Kolkata}\n\n"
        "data:\n  method: files\n  files_root: data\n  mode: overwrite\n  tables:\n"
        + "".join(f"    - {{source: dbo.{t}, target: main.wishbridge.{t}}}\n" for t in tables), encoding="utf-8")
    return {t: len(r) for t, r in zip(tables, [cust, prods, ords, items, pays])}


def zip_it(folder: Path = OUT) -> Path:
    z = folder.parent / f"{folder.name}.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(folder.rglob("*")):
            if p.is_file() and "output" not in p.relative_to(folder).parts and p.suffix != ".db":
                zf.write(p, p.relative_to(folder.parent).as_posix())
    return z


if __name__ == "__main__":
    counts = build()
    print("Rows:", ", ".join(f"{k} {v}" for k, v in counts.items()))
    print("Written:", OUT)
    print("Zip:", zip_it())
    sys.exit(0)
