"""Microsoft Fabric Warehouse: T-SQL (a subset of SQL Server's), stored in OneLake as Delta tables.

Everything WishBridge knows about this warehouse is in this file; the shared steps (convert, deploy,
report...) read it through wishbridge.sources. See sources/__init__.py for what each name means.
"""

from __future__ import annotations

from .base import DbType, Source

# The converters take it as T-SQL (their "synapse" dialect); WishBridge's own translator reads it as Fabric (targets.py).
SOURCES = [Source("fabric", "Synapse", "morph", "synapse")]
LABELS = {"fabric": "Microsoft Fabric"}
HINTS = {"fabric": [r"\bOneLake\b", r"\bFabric\b", r"\bwarehouse\.dbo\.", r"\bVARCHAR\s*\(\s*\d+\s*\)\s+COLLATE\s+Latin1_General_100_BIN2_UTF8"]}  # Fabric code is T-SQL too: only these markers make it Fabric
DEFAULT_DB = {"fabric": "fabric"}
FEDERATION = None  # Lakehouse Federation has no Fabric connection: the data comes as exported files
FEDERATION_FOR = {"fabric": None}

DATABASE = "fabric"  # database type
INVENTORY_QUERY = """SELECT s.name AS schema_name, t.name AS table_name, c.name AS column_name, c.column_id AS ordinal,
       ty.name AS data_type, c.max_length, c.precision, c.scale,
       CASE WHEN c.is_nullable = 1 THEN 'YES' ELSE 'NO' END AS is_nullable,
       CAST(NULL AS BIGINT) AS row_count,
       CAST(NULL AS DECIMAL(18, 2)) AS size_mb
FROM sys.tables t
JOIN sys.schemas s ON s.schema_id = t.schema_id
JOIN sys.columns c ON c.object_id = t.object_id
JOIN sys.types ty ON ty.user_type_id = c.user_type_id
ORDER BY s.name, t.name, c.column_id;"""
HOW_TO_SAVE = "Fabric SQL query editor: run, then choose Download as CSV."
TYPES = {"timestamp": "BINARY"}  # where a type name means something else here than in the shared type map

# The T-SQL checks and tidy-ups are shared with SQL Server (sqlserver.py).
