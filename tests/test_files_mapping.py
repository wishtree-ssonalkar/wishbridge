"""Data migration from exported files: the table list comes from the folders under files_root."""

import pytest

from wishbridge.warehouses.ssis import mapping
from wishbridge.warehouses.ssis.config import load_config
from wishbridge.warehouses.ssis.dbx import SqlError, SqlResult

YML = """source: ssis
databricks: {catalog: c, schema: s}
data:
  method: files
  file_format: CSV
  files_root: /Volumes/c/app/projects/Demo/data/tables
"""


def _cfg(tmp_path):
    (tmp_path / "project.yml").write_text(YML, encoding="utf-8")
    return load_config(tmp_path / "project.yml")


class Wh:
    def __init__(self, rows):
        self.rows, self.sql = rows, []

    def run(self, sql, catalog=None, schema=None):
        self.sql.append(sql)
        return SqlResult(self.rows, [])


def test_files_method_lists_table_folders(tmp_path):
    wh = Wh([["/Volumes/x/MARA/", "MARA/", 0, 1], ["/Volumes/x/VBAP/", "VBAP/", 0, 1], ["/Volumes/x/readme.txt", "readme.txt", 5, 1]])
    assert mapping.source_tables(_cfg(tmp_path), wh) == ["MARA", "VBAP"]
    assert wh.sql == ["LIST '/Volumes/c/app/projects/Demo/data/tables'"]


def test_files_method_without_folders_says_so(tmp_path):
    with pytest.raises(SqlError, match="no table folders"):
        mapping.source_tables(_cfg(tmp_path), Wh([]))
