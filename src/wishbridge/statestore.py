"""Where the suite keeps its own small files: the people (users.json), the session key and the Admin page's settings.

    On a laptop         a folder: next to SUITE_USERS_FILE if that is set, else in SC360_HOME.
    In a Databricks App the volume named by SUITE_STATE_VOLUME (/Volumes/<catalog>/<schema>/<volume>), because the
                        app's own disk is wiped at every deployment and restart. Read and written with the
                        Files API as the app's identity.

Files are read through a short cache (a few seconds), so every request can ask "who may do what" without a trip to
the volume, and are written all at once (never half a file).
"""

from __future__ import annotations

import io
import os
import tempfile
import threading
import time
from pathlib import Path

CACHE_SECONDS = 3.0
_LOCK = threading.RLock()
_CACHE: dict[str, tuple[float, str | None]] = {}


def volume() -> str:
    return os.environ.get("SUITE_STATE_VOLUME", "").strip().rstrip("/")


def local_dir() -> Path:
    named = os.environ.get("SUITE_USERS_FILE")
    return Path(named).parent if named else Path(os.environ.get("SC360_HOME") or ".")


def where() -> str:
    """A sentence for the Admin page: where the files are kept."""
    return f"the volume {volume()}" if volume() else f"the folder {local_dir()}"


def _client():
    from . import hosting

    return hosting.workspace_client()


def _key(name: str) -> str:
    return f"{volume() or local_dir()}::{name}"


def read_text(name: str) -> str | None:
    """The file's text, or None when it does not exist."""
    key = _key(name)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
    text: str | None
    if volume():
        try:
            text = _client().files.download(f"{volume()}/{name}").contents.read().decode("utf-8")
        except Exception as problem:  # noqa: BLE001 - not found is normal on the first run; anything else is reported
            said = str(problem).lower()
            if (type(problem).__name__ in ("NotFound", "ResourceDoesNotExist", "FileNotFoundError")
                    or "not_found" in said or "not found" in said or "does not exist" in said or "404" in said):
                text = None
            else:
                raise
    else:
        file = local_dir() / name
        text = file.read_text(encoding="utf-8") if file.is_file() else None
    with _LOCK:
        _CACHE[key] = (time.time(), text)
    return text


def write_text(name: str, text: str) -> None:
    if volume():
        _client().files.upload(f"{volume()}/{name}", io.BytesIO(text.encode("utf-8")), overwrite=True)
    else:
        folder = local_dir()
        folder.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=folder, prefix=".state-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temp, folder / name)  # all or nothing: a crash never leaves half a file
    with _LOCK:
        _CACHE[_key(name)] = (time.time(), text)


def forget() -> None:
    """Drops the cache (for tests, and after a change made outside this process)."""
    with _LOCK:
        _CACHE.clear()
