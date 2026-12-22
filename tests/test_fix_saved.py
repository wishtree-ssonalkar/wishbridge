"""A fix saved for a file (by hand or from the AI) counts as dealt with: the file list and the AI's counts show it."""

from pathlib import Path
from types import SimpleNamespace

from wishbridge.services import ai_assist, fixing

CONVERT = {"files": [
    {"file": "A.py", "status": "review", "findings": [], "final": ""},
    {"file": "B.py", "status": "review", "findings": [], "final": ""},
    {"file": "C.sql", "status": "needs-fix", "findings": [], "final": ""},
]}


def _project(tmp_path: Path, monkeypatch):
    (tmp_path / "overrides").mkdir()
    raw = {"source": "ssis", "overrides": "overrides", "input": "input"}
    cfg = SimpleNamespace()
    state = SimpleNamespace(load_state=lambda _cfg: {"convert": CONVERT})
    for module in (ai_assist, fixing):
        monkeypatch.setattr(module, "_load", lambda name: (tmp_path, raw, cfg))
    real = fixing._mod
    monkeypatch.setattr(ai_assist, "_mod", lambda r, n: state if n == "state" else real(r, n))
    monkeypatch.setattr(fixing, "_mod", lambda r, n: state if n == "state" else real(r, n))
    return raw


def test_saving_a_fix_takes_the_file_out_of_the_counts_and_marks_it_in_the_list(tmp_path, monkeypatch):
    raw = _project(tmp_path, monkeypatch)
    assert ai_assist.scope_counts("p") == {"fix": 1, "fix+review": 3, "saved": 0}
    rows = {r["file"]: r for r in fixing.fix_files("p")["files"]}
    assert not rows["A.py"]["manual"] and not rows["A.py"]["reviewed"]

    path = fixing._h(raw).override_path(tmp_path, "A.py", "overrides")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# fixed by the AI\n", encoding="utf-8")

    assert ai_assist.scope_counts("p") == {"fix": 1, "fix+review": 2, "saved": 1}  # one file less to fix, one saved
    listing = fixing.fix_files("p")["files"]
    rows = {r["file"]: r for r in listing}
    assert rows["A.py"]["manual"] and rows["A.py"]["reviewed"]  # a notebook that only needed a look is now fixed
    assert not rows["B.py"]["reviewed"]
    assert [r["file"] for r in listing][-1] == "A.py"  # files with a saved fix go after the ones that still need attention
