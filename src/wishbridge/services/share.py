"""Share the assessment zip with Wishtree, as plain functions. WishBridge never sends the zip itself: the person shares it
the way they prefer. These functions give the zip, who it goes to, a ready-made message and (on a person's own computer
only) open a mail draft or copy the zip into OneDrive.
"""

from __future__ import annotations

from typing import Any

from wishbridge import hosting
from wishbridge.services import assessment as base
from wishbridge.services.assessment import ServiceError
from wishbridge.services.migration import _load, _mod
from wishbridge.ui import helpers as h


def info(name: str, link: str = "") -> dict[str, Any]:
    folder, raw, cfg = _load(name)
    mailer = _mod(raw, "mailer")
    pkg = base._package_file(name)
    share = raw.get("share") or {}
    out: dict[str, Any] = {"has_zip": pkg is not None, "to": share.get("to", []), "cc": share.get("cc", []),
                           "contents": [{"item": a, "what": b} for a, b in mailer.CONTENTS],
                           "max_mb": mailer.MAX_ATTACHMENT_MB, "laptop": not hosting.is_app()}
    if pkg is None:
        return out
    size_mb = pkg.stat().st_size / (1024 * 1024)
    too_big = size_mb > mailer.MAX_ATTACHMENT_MB
    state = _mod(raw, "state").load_state(cfg)
    subject, body = mailer.default_message(cfg.name, state, pkg.name, link if too_big else "")
    out.update(file=pkg.name, size_mb=round(size_mb, 1), location=str(pkg) if not hosting.is_app() else "", too_big=too_big,
               subject=subject, body=body, onedrive=bool(not hosting.is_app() and mailer.onedrive_folder() is not None))
    return out


def save_recipients(name: str, to: list[str], cc: list[str]) -> dict[str, Any]:
    folder, raw, _ = _load(name)
    mailer = _mod(raw, "mailer")
    bad = mailer.invalid_addresses(list(to) + list(cc))
    if bad:
        raise ServiceError("Not a valid e-mail address: " + ", ".join(bad))
    new = dict(raw)
    new["share"] = {"to": list(to), "cc": list(cc)}
    h.save_raw(folder, new)
    base._save(folder)
    return info(name)


def _laptop_only() -> None:
    if hosting.is_app():
        raise ServiceError(f"{hosting.LAPTOP_ONLY}: this opens a program on a person's computer. Download the zip and share it from there.")


def open_mail(name: str, to: list[str], cc: list[str], link: str = "") -> dict[str, Any]:
    """Open a mail draft (nothing is sent until the person presses Send in their mail program)."""
    _laptop_only()
    folder, raw, _ = _load(name)
    mailer = _mod(raw, "mailer")
    data = info(name, link)
    if not data["has_zip"]:
        raise ServiceError("No zip yet: run the assessment first.")
    bad = mailer.invalid_addresses(list(to) + list(cc))
    if not to or bad:
        raise ServiceError("Enter a valid Wishtree e-mail address." if not bad else "Not a valid e-mail address: " + ", ".join(bad))
    if data["too_big"] and not link.lower().startswith("https://"):
        raise ServiceError("The zip is too big for e-mail: paste the OneDrive link first (it starts with https://).")
    attach = None if data["too_big"] else base._package_file(name)
    ok, msg = mailer.open_mail_draft(list(to), list(cc), data["subject"], data["body"], attach)
    if not ok:
        raise ServiceError(msg)
    return {"message": msg}


def copy_to_onedrive(name: str) -> dict[str, Any]:
    _laptop_only()
    folder, raw, _ = _load(name)
    pkg = base._package_file(name)
    if pkg is None:
        raise ServiceError("No zip yet: run the assessment first.")
    try:
        dest = _mod(raw, "mailer").copy_to_onedrive(pkg)
    except OSError as e:
        raise ServiceError(f"Could not copy it: {e}") from None
    return {"message": f"Copied to {dest}. OneDrive is uploading it: share it once the upload has finished."}


def show_in_folder(name: str) -> dict[str, Any]:
    """Open the folder that holds the zip with the zip selected (laptop only)."""
    import subprocess
    import sys
    _laptop_only()
    pkg = base._package_file(name)
    if pkg is None:
        raise ServiceError("No zip yet: run the assessment first.")
    if sys.platform.startswith("win"):
        subprocess.Popen(["explorer", "/select,", str(pkg)])
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(pkg.parent)])
    return {"message": f"Opened the folder of {pkg.name}."}
