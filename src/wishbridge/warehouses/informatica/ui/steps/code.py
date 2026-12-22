"""Step 2 - Code: the code overview, reading from the database, adding files."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from wishbridge.warehouses.informatica.staging import candidate_files, read_source
from wishbridge.warehouses.informatica.state import load_state
from wishbridge.warehouses.informatica.ui import helpers as h
from wishbridge.warehouses.informatica.ui.screens import warehouse_ui
from wishbridge.warehouses.informatica.ui.common import code_files_input, code_from_database, next_button
from wishbridge.warehouses.informatica.ui.database import database_tables

ss = st.session_state


def render(cfg, raw, packages) -> None:

    st.subheader("Code overview")
    ov = load_state(cfg).get("overview")
    if ov:
        st.markdown(f"**{ov['files']} files** · {ov['lines']:,} lines · {ov['tables']} tables · {ov['procedures']} "
                    f"procedures · {ov['views']} views · {ov['functions']} functions"
                    + (f" · schemas: {', '.join(ov['schemas'])}" if ov.get("schemas") else ""))
        if ov.get("headline"):
            st.caption(ov["headline"])
        ovf = Path(ov["file"])
        if ovf.is_file():
            st.download_button("📘 Open the code overview (structure, tables, procedures, data flows)",
                               ovf.read_bytes(), file_name=ovf.name, mime="text/html")
    else:
        st.caption("Run Analyze to get a description of the code base: structure, tables, procedures, data flows "
                   "and what needs attention.")

    database_tables(cfg, raw)
    warehouse_ui(cfg).code_extras(cfg, raw)  # per warehouse: ui/warehouses/
    # Folder projects add files here directly; projects that start from the database keep it folded away.
    with (st.expander("Optional: also add code files") if code_from_database(raw) else st.container()):
        uploads = st.file_uploader("Add files", accept_multiple_files=True, type=h.INPUT_EXTENSIONS)
        if uploads and st.button(f"Add {len(uploads)} file(s) to the project"):
            for up in uploads:
                h.save_upload(ss.project, up.name, up.getvalue(), code_files_input(raw))
            st.success(f"Added {len(uploads)} file(s)")
            st.rerun()
    files = h.input_files(ss.project, raw.get("input", "input"))
    if not files:
        st.info("No code yet. Read it from the database above, upload files, or copy them into the input folder.")
    else:
        next_button("Next: run →", "run", "next-code")
        _file_selection(cfg, files)
        pick = st.selectbox("Preview", [p.relative_to(cfg.input_dir).as_posix() for p in files])
        st.code(read_source(cfg.input_dir / pick)[:20000], language="sql" if Path(pick).suffix.lower() in CODE_TYPES else None)


CODE_TYPES = {".sql", ".ddl", ".prc", ".pls", ".pks", ".pkb", ".bteq", ".btq", ".xml", ".dsx", ".isx", ".dtsx"}


def _file_selection(cfg, files) -> None:
    """Which files are analysed and converted: a tick for every code file. Files that are not code (data files such as
    CSV, documents) are listed apart: they are kept in the project but not analysed or converted."""
    code = [p.as_posix() for p in candidate_files(cfg)]
    in_code = set(code)
    left_out = set(cfg.exclude) & in_code
    others = [p for p in files if p.relative_to(cfg.input_dir).as_posix() not in in_code]

    st.markdown("**Choose the code files to analyse and convert**")
    if code:
        table = pd.DataFrame([{"Process": f not in left_out, "file": f,
                               "size (KB)": round((cfg.input_dir / f).stat().st_size / 1024, 1)} for f in code])
        # no widget key: after a change the table is rebuilt from the saved choice, so edits are never applied twice
        edited = st.data_editor(
            table, hide_index=True, width="stretch", disabled=["file", "size (KB)"],
            column_config={"Process": st.column_config.CheckboxColumn(
                "Process", help="Untick a file to leave it out of the analysis and the conversion")})
        now_left_out = sorted(edited.loc[~edited["Process"], "file"])
        if now_left_out != sorted(left_out):
            h.set_excluded(ss.project, now_left_out)
            st.rerun()
        a, b, c = st.columns([1, 1, 3])
        if a.button("Process all", disabled=not left_out, key="process_all"):
            h.set_excluded(ss.project, [])
            st.rerun()
        if b.button("Process none", disabled=len(left_out) == len(code), key="process_none"):
            h.set_excluded(ss.project, code)
            st.rerun()
        c.caption(f"{len(code) - len(left_out)} of {len(code)} code files will be analysed and converted.")
        if not len(code) - len(left_out):
            st.warning("No code file is ticked: there is nothing to analyse or convert.")
    else:
        st.warning("None of the files in the project is a code file this source can convert.")
    if others:
        with st.expander(f"Other files in the project ({len(others)}): kept, not converted"):
            st.caption("WishBridge converts code (SQL scripts, ETL packages). Data files and documents are kept in the "
                       "project but are not analysed or converted. The data itself is copied in the Data migration phase: "
                       "read from the database, or from exported files in a Databricks volume.")
            st.dataframe(pd.DataFrame([{"file": p.relative_to(cfg.input_dir).as_posix(),
                                        "size (KB)": round(p.stat().st_size / 1024, 1)} for p in others]),
                         width="stretch", hide_index=True)
