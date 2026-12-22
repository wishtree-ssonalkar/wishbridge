"""The Report step as plain functions: what the original screen shows for each phase (at a glance, fit check, files, open
items, deployment errors, reconciliation, dummy data, original next to converted, the zips and the reports)."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from wishbridge import hosting
from wishbridge.services import assessment as base
from wishbridge.services.assessment import ServiceError
from wishbridge.services.migration import _load, _mod, _json_safe

STATUS = {"ready": "✅ ready", "review": "🟡 review", "needs-fix": "🔴 needs fix"}


def _open_items(c: dict) -> list[dict]:
    return [{"file": f["file"], "line": x["line"], "severity": x["severity"], "what": x["message"]}
            for f in c["files"] for x in f["findings"] if not x["fixed"] and x["severity"] != "info"]


def _recon_rows(r: dict) -> list[dict]:
    return [{"table": t["target"], "result": t["status"],
             "details": t.get("error") or ", ".join(f"{ch['check']}: {ch['source']} → {ch['target']}" for ch in t.get("checks", [])
                                                   if not ch["match"]) or "all checks equal"} for t in r.get("tables", [])]


def get(name: str) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    state = _mod(raw, "state").load_state(cfg)
    recon = _mod(raw, "reconcile")
    fit_mod = _mod(raw, "fit")
    a, c, d, ld, r, fit, ov = (state.get(k) for k in ("analyze", "convert", "deploy", "load", "reconcile", "fit", "overview"))
    out: dict[str, Any] = {"phase": cfg.phase, "has_state": bool(state), "scope": cfg.scope, "in_app": hosting.is_app(),
                           "name": cfg.name, "overview": ov, "fit": None, "analyze": None, "convert": None, "deploy": None,
                           "load": None, "reconcile": None, "dummy": None, "report_html": (cfg.output_dir / "report.html").exists(),
                           "overview_file": bool(ov and ov.get("file") and Path(ov["file"]).is_file())}
    if a:
        out["analyze"] = {"programs": len(a["programs"]), "hours": a["estimated_hours_baseline"]}
    if c:
        out["convert"] = {"summary": c["summary"],
                          "files": [{"file": f["file"], "status": f["status"], "label": STATUS.get(f["status"], f["status"]),
                                     "manual": bool(f.get("manual_override")), "fixed": f["fixed"],
                                     "errors": sum(1 for x in f["findings"] if not x["fixed"] and x["severity"] == "error"),
                                     "warnings": sum(1 for x in f["findings"] if not x["fixed"] and x["severity"] == "warning")}
                                    for f in c["files"]],
                          "items": _open_items(c)}
    if d:
        out["deploy"] = {"summary": d["summary"],
                         "files": [{"file": f["file"], "ok": f["ok"], "passed": f["passed"], "statements": f["statements"],
                                    "notes": "; ".join(f"#{x['n']} {x['error']}" for x in f["results"] if not x["ok"])
                                    or next((x.get("note", "") for x in f["results"] if x.get("note")), "")} for f in d["files"]],
                         "errors": [{"file": f["file"], "statement": x["n"], "error": x["error"]}
                                    for f in d["files"] for x in f["results"] if not x["ok"]],
                         "auto_fixed": d.get("auto_fixed")}
    if fit:
        out["fit"] = {"verdict": fit["verdict"], "headline": fit["headline"], "advice": fit["advice"], "counts": fit["counts"],
                      "labels": fit_mod.CATEGORY_LABELS, "app_evidence": fit.get("app_evidence") or [],
                      "warehouse_evidence": fit.get("warehouse_evidence") or [],
                      "objects": [{"file": o["file"], "type": o["type"], "category": o["category"],
                                   "recommendation": fit_mod.CATEGORY_LABELS[o["category"]], "why": "; ".join(o["reasons"])}
                                  for o in fit["objects"]]}
    quick = r if r and r.get("mode") == "quick" else None
    if r and r.get("summary"):
        counts = recon.row_counts(r.get("tables", [])) if quick else None
        out["reconcile"] = {"summary": r["summary"], "quick": bool(quick), "counts": counts,
                            "rows": _recon_rows(r) if quick else []}
    if ld and ld.get("executed"):
        copied = [t for t in ld["tables"] if not t.get("compare_only")]
        out["load"] = {"tables": [{"source": t["source"], "target": t["target"], "status": t["status"], "rows": t.get("rows"),
                                   "error": t.get("error", "")} for t in copied]}
    dummy = state.get("dummy_data")
    if dummy and Path(dummy["folder"]).is_dir():
        out["dummy"] = {"rows": dummy["rows"], "origin": dummy["origin"], "tables": [t["table"] for t in dummy["tables"]],
                        "sql": (Path(dummy["folder"]) / "dummy_data.sql").is_file()}
    try:
        reports = _mod(raw, "report").phase_reports(cfg)
    except Exception:  # noqa: BLE001 - the reports are rebuilt on request
        reports = []
    out["reports"] = [{"phase": ph, "title": title} for ph, title, _ in reports]
    pkg = _mod(raw, "package")
    z = pkg.latest_complete_package(cfg)
    out["complete_zip"] = ({"name": z.name, "mb": round(z.stat().st_size / 1_048_576, 1),
                            "made": __import__("datetime").datetime.fromtimestamp(z.stat().st_mtime).strftime("%d %b %Y %H:%M")}
                           if z is not None and z.is_file() else None)
    return _json_safe(out)


def compare(name: str, file: str) -> dict[str, Any]:
    """Read-only: the client's original next to the Databricks version of one file."""
    folder, raw, cfg = _load(name)
    state = _mod(raw, "state").load_state(cfg)
    c = state.get("convert")
    f = next((x for x in (c or {}).get("files", []) if x["file"] == file), None)
    if f is None:
        raise ServiceError("That file is not in the conversion.")
    conv, staging, ui = _mod(raw, "convert"), _mod(raw, "staging"), _mod(raw, "ui.helpers")
    out: dict[str, Any] = {"file": file, "status": f["status"], "findings": [x for x in f["findings"] if not x["fixed"] and x["severity"] != "info"],
                           "original": None, "original_note": "", "original_kind": "sql", "converted": None, "converted_kind": "", "converted_note": ""}
    orig = Path(f["input"]) if f.get("input") else None
    if f.get("converter") != "database" and (orig is None or not orig.is_file()):
        orig = conv.original_file(cfg, f["file"])
    if f.get("converter") == "database":
        out["original_note"] = "Made from the table definitions read from the database: there is no original file."
    elif orig is None or not orig.is_file():
        out["original_note"] = f"The original of {f['file']} is not in this project's input folder."
    else:
        out["original"] = staging.read_source(orig)[:100000]
        out["original_kind"] = "xml" if orig.suffix.lower() in (".dtsx", ".xml", ".dtproj") else "sql"
    ovr = ui.override_path(folder, f["file"], raw.get("overrides", "overrides"))
    final = Path(f["final"]) if f.get("final") else None
    if ovr.exists():
        out["converted"], out["converted_kind"] = ovr.read_text(encoding="utf-8-sig"), "manual fix"
    elif final is not None and final.exists():
        out["converted"], out["converted_kind"] = final.read_text(encoding="utf-8-sig"), "converted"
    else:
        out["converted_note"] = "The converted file is not on disk (a convert may be running, or this project was opened from a zip without it). Run Convert again, then come back."
    return out


def dummy_table(name: str, table: str) -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    dummy = _mod(raw, "state").load_state(cfg).get("dummy_data")
    if not dummy:
        raise ServiceError("There is no dummy data yet.")
    t = next((x for x in dummy["tables"] if x["table"] == table), None)
    f = Path(dummy["folder"]) / t["file"] if t else None
    if not f or not f.is_file():
        raise ServiceError("That table's dummy data is not there.")
    with f.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))
    return {"columns": rows[0] if rows else [], "rows": rows[1:301], "total": max(len(rows) - 1, 0)}


def dummy_sql(name: str) -> Path:
    _, raw, cfg = _load(name)
    dummy = _mod(raw, "state").load_state(cfg).get("dummy_data")
    f = Path(dummy["folder"]) / "dummy_data.sql" if dummy else None
    if not f or not f.is_file():
        raise ServiceError("There is no dummy_data.sql.")
    return f


def overview_html(name: str) -> Path:
    _, raw, cfg = _load(name)
    ov = (_mod(raw, "state").load_state(cfg).get("overview") or {}).get("file")
    if not ov or not Path(ov).is_file():
        raise ServiceError("The code overview is made by the analysis: run it first.")
    return Path(ov)


def phase_report(name: str, phase: str) -> Path:
    _, raw, cfg = _load(name)
    for ph, _t, path in _mod(raw, "report").phase_reports(cfg):
        if ph == phase:
            return path
    raise ServiceError("That report is not made yet.")


def _wrap(fn, *a):
    try:
        return fn(*a)
    except ServiceError:
        raise
    except Exception as e:  # noqa: BLE001 - STEP_ERRORS, OSError, ValueError: shown as they are
        raise ServiceError((str(e).splitlines() or [type(e).__name__])[0][:300]) from None


def build_review_zip(name: str) -> Path:
    folder, raw, cfg = _load(name)
    z = _wrap(_mod(raw, "package").build_package, cfg)
    base._save(folder)
    return Path(z)


def build_complete_zip(name: str) -> Path:
    folder, raw, cfg = _load(name)
    z = _wrap(_mod(raw, "package").build_complete_package, cfg)
    base._save(folder)
    return Path(z)


def complete_zip_path(name: str) -> Path:
    _, raw, cfg = _load(name)
    z = _mod(raw, "package").latest_complete_package(cfg)
    if z is None or not Path(z).is_file():
        raise ServiceError("Make the zip first.")
    return Path(z)


def build_signoff(name: str) -> Path:
    folder, raw, cfg = _load(name)
    z = Path(_wrap(_mod(raw, "package").build_signoff, cfg))
    _SIGNOFF[name] = z
    base._save(folder)
    return z


_SIGNOFF: dict[str, Path] = {}


def signoff_path(name: str) -> Path:
    z = _SIGNOFF.get(name)
    if z is None or not z.is_file():
        raise ServiceError("Make the sign-off file first.")
    return z


def start_phase(name: str, phase: str) -> dict[str, Any]:
    """Move the project on to its next phase (same folder, every result kept)."""
    from wishbridge.services import migration as mig

    return mig.set_phase(name, phase)
