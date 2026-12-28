"""Save the tables of a Microsoft Fabric warehouse as Parquet files, so they can still be used when the Fabric trial is over.

    python tools/export_fabric_to_files.py <output folder> [--schema dbo]

One sub-folder per table (<output>/<table>/part-0.parquet): the layout WishBridge reads for "Exported files" (data method
"files"), so the saved data can be copied to Snowflake, BigQuery or Databricks later without Fabric. Read-only on Fabric.
The sign-in is the saved Microsoft sign-in of WishBridge (a browser window opens once if there is none).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

SERVER = "wz477xqbhmcepdcbmfa3tgdanm-dkuhvtshg3cehiz2q4hhz5nrg4.datawarehouse.fabric.microsoft.com"
DATABASE = "wishbridge_sample"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("output", help="folder to write to (created)")
    ap.add_argument("--schema", default="dbo")
    ap.add_argument("--server", default=SERVER)
    ap.add_argument("--database", default=DATABASE)
    a = ap.parse_args()

    import pandas as pd

    from wishbridge.warehouses.ssis.target_connections import FabricConnector

    out = Path(a.output)
    out.mkdir(parents=True, exist_ok=True)
    manifest = {"server": a.server, "database": a.database, "schema": a.schema, "tables": {}}
    with FabricConnector({"server": a.server, "database": a.database, "schema": a.schema, "authentication": "interactive"}) as c:
        for table in c.list_tables():
            cols = [name for name, _ in c.source_columns(table)]
            frames = [pd.DataFrame(batch, columns=cols) for batch in c.read(table, cols)]
            df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=cols)
            folder = out / table
            folder.mkdir(exist_ok=True)
            df.to_parquet(folder / "part-0.parquet", index=False)
            manifest["tables"][table] = {"rows": int(len(df)), "columns": cols}
            print(f"  {table}: {len(df)} rows, {len(cols)} columns", flush=True)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Saved {len(manifest['tables'])} table(s) to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
