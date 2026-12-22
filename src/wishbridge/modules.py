"""Which of the four modules this installation offers.

    assessment       read and assess the client's code, share one zip          (WishBridge SCM)
    code-migration   convert and deploy the code to Databricks, fix what is left  (WishBridge SCM)
    data-migration   copy the data, prove it matches                              (WishBridge SCM)
    insights         SupplyChain360: supply chain analytics on the data

One setting decides, per installation: SUITE_MODULES, a comma-separated list. Empty or not set: all four. A customer
who is given the application for an assessment only gets  SUITE_MODULES=assessment  and cannot see or reach the others:
the pages are not shown and their addresses answer "not found". The same list works for WishBridge SCM on its own
(`wishbridge ui`) and for the whole suite.
"""

from __future__ import annotations

import os

MODULES = ("assessment", "code-migration", "data-migration", "insights")
MIGRATION = ("assessment", "code-migration", "data-migration")
LABELS = {"assessment": "Assessment", "code-migration": "Code migration", "data-migration": "Data migration",
          "insights": "SupplyChain360"}


def parse(value: str | None) -> tuple[list[str], list[str]]:
    """(the modules named, the words that are not modules). An empty value means all four."""
    names = [w.strip().lower().replace("_", "-") for w in (value or "").replace(";", ",").split(",") if w.strip()]
    wanted = [n for n in MODULES if n in names]  # always in the standard order
    unknown = [n for n in names if n not in MODULES]
    return (wanted or list(MODULES)), unknown


def enabled() -> list[str]:
    """The modules on this installation: the Admin page's setting if one was made, else SUITE_MODULES, else all four.
    A list with only mistakes in it gives all four, never none."""
    from . import appsettings

    try:
        chosen = appsettings.get()["modules"]
    except Exception:  # noqa: BLE001 - settings that cannot be read must never lock everybody out
        chosen = []
    if chosen:
        return parse(",".join(chosen))[0]
    return parse(os.environ.get("SUITE_MODULES"))[0]


def is_enabled(module: str) -> bool:
    return module in enabled()


def migration_phases() -> list[str]:
    """The WishBridge SCM goals this installation offers (empty when only SupplyChain360 is on)."""
    return [m for m in MIGRATION if is_enabled(m)]


# ----------------------------------------------------------------- per person
#
# One shared installation can show each person only their modules. Who gets which is a small file, kept by the
# administrator (SUITE_ACCESS_FILE, default <SC360_HOME>/access.yaml; no file = nobody is restricted):
#
#     users:
#       anna@customer.com: [assessment]           # exactly these modules
#       "*@wishtree.com": all                     # everyone from a domain
#     default: none                               # people not listed: none (default), all, or a list
#
# The person is the signed-in user: in a Databricks App the platform puts their email in the x-forwarded-email
# header of every request (it cannot be set by the browser). A person is never given more than the installation
# offers (SUITE_MODULES). On a laptop there is no header and no sign-in: the person is the owner and gets everything
# the installation offers - unless SUITE_LOCAL_USER names someone, to try what that person would see.

EMAIL_HEADERS = ("x-forwarded-email", "x-forwarded-preferred-username")


def access_file() -> "Path":
    """access.yaml: SUITE_ACCESS_FILE if set, else in the SupplyChain360 folder (SC360_HOME), else in the suite folder."""
    from pathlib import Path

    named = os.environ.get("SUITE_ACCESS_FILE")
    if named:
        return Path(named)
    candidates = [Path(os.environ["SC360_HOME"]) / "access.yaml"] if os.environ.get("SC360_HOME") else []
    candidates.append(Path(__file__).resolve().parents[3] / "access.yaml")  # the suite folder
    return next((c for c in candidates if c.is_file()), candidates[0])


def _names(value) -> list[str]:
    if isinstance(value, str):
        value = ["all"] if value.strip().lower() == "all" else ([] if value.strip().lower() in ("", "none") else [value])
    given = [str(v).strip().lower().replace("_", "-") for v in (value or [])]
    if "all" in given:
        return list(MODULES)
    return [m for m in MODULES if m in given]


def read_access() -> dict | None:
    """The access file as {'users': {email: [modules]}, 'default': [modules]}, or None when there is no file."""
    import yaml

    file = access_file()
    if not file.is_file():
        return None
    raw = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
    users = {str(k).strip().lower(): _names(v) for k, v in (raw.get("users") or {}).items()}
    return {"users": users, "default": _names(raw.get("default", "none"))}


def person_email(headers) -> str:
    """The signed-in person's email from the request headers ('' when there is none, e.g. on a laptop)."""
    lowered = {str(k).lower(): v for k, v in dict(headers or {}).items()}
    for name in EMAIL_HEADERS:
        if lowered.get(name):
            return str(lowered[name]).strip().lower()
    # No sign-in (a laptop): to try the access file, run as someone: SUITE_LOCAL_USER=anna@customer.com
    return os.environ.get("SUITE_LOCAL_USER", "").strip().lower()


def for_person(email: str) -> list[str]:
    """The modules this person may use: what the access file gives them, within what the installation offers."""
    offered = enabled()
    email = (email or "").strip().lower()
    from . import accounts  # the Admin page's users win over the access file once an admin manages access

    if accounts.configured():
        return accounts.user_modules(email) if email else []  # someone who is not signed in gets nothing
    access = read_access()
    if access is None or not email:  # no access file, or no sign-in (a laptop): not restricted
        return offered
    granted = access["users"].get(email)
    if granted is None:
        granted = access["users"].get("*@" + email.rpartition("@")[2])
    if granted is None:
        granted = access["default"]
    return [m for m in offered if m in granted]


def for_headers(headers) -> list[str]:
    return for_person(person_email(headers))


def phases_for(headers) -> list[str]:
    return [m for m in for_headers(headers) if m in MIGRATION]


def for_session() -> list[str]:
    """The modules of the person using this WishBridge SCM page (their email comes with every page request)."""
    try:
        import streamlit as st

        return for_headers(st.context.headers)
    except Exception:  # no page context (a test, a script): the installation's modules
        return enabled()
