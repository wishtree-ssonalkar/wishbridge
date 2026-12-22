"""Client code kept as plain folders on the project volume (the sample demo) can be listed and opened in the app."""

import io
from types import SimpleNamespace as NS

import pytest

from wishbridge import hosting

TREE = {
    "/Volumes/c/s/projects": [("DemoOriginal", True), ("supplychain360", True), ("old.zip", False), (".hidden", True)],
    "/Volumes/c/s/projects/DemoOriginal": [("code", True), ("ssis", True), ("data", True), ("README.md", False)],
    "/Volumes/c/s/projects/DemoOriginal/code": [("dw", True), ("a.sql", False)],
    "/Volumes/c/s/projects/DemoOriginal/code/dw": [("b.sql", False)],
}


class Files:
    def list_directory_contents(self, path):
        return [NS(name=n, is_directory=d) for n, d in TREE[path]]

    def download(self, path):
        return NS(contents=io.BytesIO(path.encode()))


@pytest.fixture
def w(monkeypatch):
    monkeypatch.setenv("WISHBRIDGE_PROJECTS_VOLUME", "/Volumes/c/s/projects")
    return NS(files=Files())


def test_lists_code_folders_not_data_or_other_modules(w):
    assert hosting.code_folders(w) == ["DemoOriginal/code", "DemoOriginal/ssis"]


def test_copies_a_folder_with_its_sub_folders(w, tmp_path):
    dest = hosting.fetch_code_folder("DemoOriginal/code", tmp_path, w)
    assert dest.name == "DemoOriginal-code"
    assert (dest / "a.sql").read_text().endswith("DemoOriginal/code/a.sql")
    assert (dest / "dw" / "b.sql").is_file()
    assert hosting.fetch_code_folder("DemoOriginal/code", tmp_path, w).name == "DemoOriginal-code-2"


@pytest.mark.parametrize("bad", ["../x", "a/../b", "/etc", "a/b/c", "a b"])
def test_refuses_paths_outside_the_volume(w, tmp_path, bad):
    with pytest.raises(ValueError):
        hosting.fetch_code_folder(bad, tmp_path, w)
