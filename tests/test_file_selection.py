"""Choosing which files are analysed and converted: the files left out are kept in project.yml (`exclude:`), every step
starts from the files that are not left out, and files that are not code (data files such as CSV) are never converted."""

import shutil
from pathlib import Path

import pytest

st_testing = pytest.importorskip("streamlit.testing.v1")

APP = str(Path(__file__).parents[1] / "src" / "wishbridge" / "ui" / "app.py")
DEMO = Path(__file__).parents[1] / "examples" / "mssql-demo"


@pytest.fixture
def project(tmp_path):
    dest = tmp_path / "proj"
    shutil.copytree(DEMO, dest, ignore=shutil.ignore_patterns("output"))
    (dest / "input" / "data").mkdir(parents=True, exist_ok=True)
    (dest / "input" / "data" / "sap.MARA.csv").write_text("MATNR,MTART\n1,FERT\n", encoding="utf-8")  # a data file
    (dest / "input" / "data" / "notes.md").write_text("not code\n", encoding="utf-8")
    return dest


def _cfg(project):
    from wishbridge.warehouses.sqlserver.config import load_config

    return load_config(project / "project.yml")


def test_data_files_are_never_candidates_for_conversion(project):
    from wishbridge.warehouses.sqlserver.staging import candidate_files, source_files

    names = [p.as_posix() for p in candidate_files(_cfg(project))]
    assert names and all(n.lower().endswith((".sql", ".ddl", ".prc", ".pls", ".pks", ".pkb", ".bteq", ".btq")) for n in names)
    assert not any(n.endswith((".csv", ".md")) for n in names)
    assert source_files(_cfg(project)) == candidate_files(_cfg(project))  # nothing left out yet


def test_a_file_left_out_is_not_analysed_or_converted_and_is_remembered(project):
    from wishbridge.warehouses.sqlserver.staging import candidate_files, source_files, staged
    from wishbridge.warehouses.sqlserver.ui import helpers as h

    candidates = [p.as_posix() for p in candidate_files(_cfg(project))]
    assert len(candidates) >= 2
    left = candidates[0]
    h.set_excluded(project, [left, left.replace("/", "\\")])  # a Windows-style path means the same file
    cfg = _cfg(project)
    assert cfg.exclude == [left]
    assert (project / "project.yml").read_text(encoding="utf-8").count("exclude:") == 1
    assert left not in [p.as_posix() for p in source_files(cfg)]
    assert [p.as_posix() for p in candidate_files(cfg)] == candidates  # still offered, so it can be ticked again
    staged_cfg = staged(cfg)
    assert not (staged_cfg.input_dir / left).exists()
    assert all((staged_cfg.input_dir / c).exists() for c in candidates[1:])
    assert (cfg.input_dir / left).exists()  # the file itself is untouched
    h.set_excluded(project, [])  # all ticked again: the setting disappears
    assert "exclude" not in (project / "project.yml").read_text(encoding="utf-8") and _cfg(project).exclude == []


def test_the_code_screen_counts_and_lists_other_files(project):
    at = st_testing.AppTest.from_file(APP, default_timeout=120)
    from wishbridge.system import Status

    at.session_state["system"] = [Status("cli", "Databricks CLI", True, "x", "", "")]
    at.session_state["project"] = str(project)
    at.session_state["settings_done:" + str(project)] = True
    at.session_state["go_step"] = "code"
    at.run()
    assert not at.exception
    n = len(__import__("wishbridge.warehouses.sqlserver.staging", fromlist=["x"]).candidate_files(_cfg(project)))
    assert any(f"{n} of {n} code files will be analysed and converted" in c.value for c in at.caption)
    other = [e for e in at.expander if e.label.startswith("Other files in the project")]
    assert other and "2" in other[0].label  # the CSV and the note
    assert any("not analysed or converted" in c.value for c in at.caption)
    # leaving everything out, then ticking everything again
    next(b for b in at.button if b.key == "process_none").click().run()
    assert any(f"0 of {n} code files will be analysed" in c.value for c in at.caption)
    assert any("nothing to analyse or convert" in w.value for w in at.warning)
    assert len(_cfg(project).exclude) == n
    next(b for b in at.button if b.key == "process_all").click().run()
    assert _cfg(project).exclude == [] and any(f"{n} of {n} code files" in c.value for c in at.caption)


# ------------------------------------------------- the original next to the converted code, in the Report
def _converted_project(project, status="ready"):
    from wishbridge.warehouses.sqlserver.config import load_config
    from wishbridge.warehouses.sqlserver.state import save_step

    cfg = load_config(project / "project.yml")
    original = next(p for p in sorted((project / "input").rglob("*.sql")))
    rel = original.relative_to(project / "input").as_posix()
    final = project / "output" / "final" / rel
    final.parent.mkdir(parents=True, exist_ok=True)
    final.write_text("CREATE OR REPLACE PROCEDURE converted_marker() LANGUAGE SQL AS BEGIN SELECT 1; END;", encoding="utf-8")
    summary = {"files": 1, "ready": 1, "review": 0, "needs_fix": 0, "auto_fixed": 0, "open_errors": 0, "open_warnings": 0}
    save_step(cfg, "convert", {"summary": summary, "transpiler": "morph", "final_dir": str(final.parent), "files": [{
        "file": rel, "input": str(original), "final": str(final), "status": status, "fixed": 0,
        "findings": [{"line": 3, "severity": "warning", "message": "check this line", "fixed": False}]}]})
    return rel, original


def _report_app(project, phase="assessment"):
    from wishbridge.system import Status
    from wishbridge.warehouses.sqlserver.ui import helpers as h

    raw = h.read_raw(project)
    raw["phase"] = phase  # the assessment's Report: no deployment is needed to read the converted code
    h.save_raw(project, raw)

    at = st_testing.AppTest.from_file(APP, default_timeout=120)
    at.session_state["system"] = [Status("cli", "Databricks CLI", True, "x", "", "")]
    at.session_state["project"] = str(project)
    at.session_state["settings_done:" + str(project)] = True
    at.session_state["go_step"] = "results"
    return at


def test_the_report_shows_the_original_and_the_converted_code(project):
    rel, original = _converted_project(project)
    at = _report_app(project).run()
    assert not at.exception
    assert any(m.value == "#### Original and converted code" for m in at.markdown)
    assert any("Original (as received)" in m.value for m in at.markdown) and any("(converted)" in m.value for m in at.markdown)
    shown = [c.value for c in at.code]
    assert original.read_text(encoding="utf-8-sig").strip() in [v.strip() for v in shown]  # the original, untouched
    assert any("converted_marker" in v for v in shown)  # and the Databricks version beside it
    assert any("check this line" in w.value for w in at.warning)  # the open item for this file


def test_a_manual_fix_is_shown_as_the_databricks_version(project):
    from wishbridge.warehouses.sqlserver.ui import helpers as h

    rel, _ = _converted_project(project)
    fix = h.override_path(str(project), rel, "overrides")
    fix.parent.mkdir(parents=True, exist_ok=True)
    fix.write_text("-- fixed by hand\nSELECT 42;", encoding="utf-8")
    at = _report_app(project).run()
    assert not at.exception
    assert any("(manual fix)" in m.value for m in at.markdown) and any("fixed by hand" in c.value for c in at.code)


def test_a_missing_converted_file_is_explained(project):
    rel, _ = _converted_project(project)
    (project / "output" / "final" / rel).unlink()
    at = _report_app(project).run()
    assert not at.exception
    assert any("not on disk" in i.value for i in at.info)


def test_find_and_replace_text_is_plain_and_counted():
    from wishbridge.warehouses.ssis.ui.steps.fix import replace_text

    text, n = replace_text("select * from DW.Sales join dw.Items (a.b)", "dw.", "main.sales.", False)
    assert n == 2 and "main.sales.Sales" in text and "main.sales.Items" in text
    _, n = replace_text("DW.x dw.y", "dw.", "m.", True)
    assert n == 1
    text, n = replace_text("a.b a-b", "a.b", "$1", False)  # not a pattern, and no group references
    assert n == 1 and text == "$1 a-b"


def test_find_and_replace_saves_every_changed_file_as_a_manual_fix(project):
    rel, _ = _converted_project(project)
    final = project / "output" / "final" / rel
    final.write_text("INSERT INTO dw.Customers SELECT * FROM dw.Orders;", encoding="utf-8")
    at = _report_app(project, "code-migration")
    at.session_state["go_step"] = "fix"
    at.run()
    assert not at.exception
    next(t for t in at.text_input if t.key == "rep_find").set_value("dw.").run()
    next(t for t in at.text_input if t.key == "rep_new").set_value("main.sales.").run()
    next(b for b in at.button if b.key == "rep_save").click().run()
    assert not at.exception
    saved = project / "overrides" / rel
    assert saved.read_text(encoding="utf-8") == "INSERT INTO main.sales.Customers SELECT * FROM main.sales.Orders;"


def test_schemas_are_read_from_the_code_not_from_table_aliases():
    from wishbridge.warehouses.sqlserver.deploy import code_schemas

    sql = """-- from old.thing in a comment
    IF SCHEMA_ID('etl') IS NULL EXEC('CREATE SCHEMA etl');
    CREATE TABLE [dw].[DimX] (a INT);
    CREATE OR ALTER PROCEDURE sap.usp_Load AS
    BEGIN
        INSERT INTO dw.DimX SELECT o.Amount FROM sap.EKKO o JOIN [stg].[T] t ON t.id = o.id;
        SELECT * FROM msdb.dbo.sysjobs; SELECT * FROM sys.tables;
    END"""
    assert code_schemas(sql) == {"etl", "dw", "sap", "stg"}  # not o / t (aliases), msdb, sys, or the commented one


def test_deploy_maps_every_schema_the_code_uses_to_the_target(project):
    from wishbridge.warehouses.sqlserver.deploy import deploy_schema_map

    (project / "input" / "extra.sql").write_text("CREATE TABLE dw.DimA (a INT);\nCREATE TABLE sap.MARA (m INT);\n",
                                                encoding="utf-8")
    cfg = _cfg(project)
    smap = deploy_schema_map(cfg)
    assert smap["dw"] == smap["sap"] == cfg.target_schema


def test_a_folder_that_mixes_sql_and_ssis_gets_the_right_source_per_project(tmp_path):
    from wishbridge import discover  # the module the app uses

    root = tmp_path / "client"
    (root / "code").mkdir(parents=True)
    for i in range(3):
        (root / "code" / f"{i}.sql").write_text("CREATE TABLE dbo.T%d (a INT);\nGO\n" % i, encoding="utf-8")
    (root / "ssis").mkdir()
    for n in ("A", "B", "C"):
        (root / "ssis" / f"{n}.dtsx").write_text('<?xml version="1.0"?><DTS:Executable xmlns:DTS="www.microsoft.com/SqlServer/Dts"/>',
                                                 encoding="utf-8")
    info = discover.inspect(root)
    assert info.detection.source == "ssis"  # the .dtsx files decide for the whole folder
    parts = {n: k for n, _, _, k in discover.database_sources(info, info.detection.source)}
    assert parts == {"code": "mssql", "ssis": "ssis"}
    kept = {n: k for n, _, _, k in discover.database_sources(info, "oracle")}  # chosen by hand: kept for every part
    assert set(kept.values()) == {"oracle"}
    made = discover.create_projects_for_code(info, tmp_path / "out", "demo", info.detection.source, True)
    assert sorted((p.name, "ssis" if "source: ssis" in (p / "project.yml").read_text(encoding="utf-8") else "other") for p in made) \
        == [("demo-code", "other"), ("demo-ssis", "ssis")]


def test_the_create_screen_lists_each_part_of_a_mixed_folder_with_its_source(tmp_path):
    from wishbridge import discover
    from wishbridge.system import Status

    root = tmp_path / "client"
    (root / "code").mkdir(parents=True)
    for i in range(3):
        (root / "code" / f"{i}.sql").write_text("CREATE TABLE dbo.T%d (a INT);\nGO\n" % i, encoding="utf-8")
    (root / "ssis").mkdir()
    for n in ("A", "B", "C"):
        (root / "ssis" / f"{n}.dtsx").write_text('<?xml version="1.0"?><DTS:Executable xmlns:DTS="www.microsoft.com/SqlServer/Dts"/>',
                                                 encoding="utf-8")
    at = st_testing.AppTest.from_file(APP, default_timeout=120)
    at.session_state["system"] = [Status("cli", "Databricks CLI", True, "x", "", "")]
    at.session_state["code_info"] = discover.inspect(root)
    at.run()
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    assert "code (3 files, " in text and "ssis (3 files, " in text and "SSIS" in text
