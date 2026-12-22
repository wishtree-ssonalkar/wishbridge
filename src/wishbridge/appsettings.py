"""The settings an administrator changes on the Admin page, kept in settings.json (see statestore.py).

Only settings that take effect at once, in every part of the suite, live here:

    modules          which modules this installation offers at all (empty = what SUITE_MODULES says, else all four)
    genie_space_id   the Databricks Genie space SupplyChain360 asks, for businesses that do not name their own

What is fixed when the app is deployed (the SQL warehouse, the volumes, the app's name) is shown on the Admin page
but changed by deploying again.
"""

from __future__ import annotations

import json
import re

from . import statestore

NAME = "settings.json"
_SPACE = re.compile(r"^[A-Za-z0-9_\-]{8,64}$")
DEFAULTS = {"modules": [], "genie_space_id": ""}


class SettingsError(ValueError):
    pass


def get() -> dict:
    raw = statestore.read_text(NAME)
    data = json.loads(raw) if raw else {}
    return {**DEFAULTS, **{k: data[k] for k in DEFAULTS if k in data}}


def save(changes: dict) -> dict:
    """Changes only the settings that are given; refuses values that cannot work."""
    from . import modules

    current = get()
    if "modules" in changes:
        names = modules.parse(",".join(changes["modules"] or []))
        unknown = names[1]
        if unknown:
            raise SettingsError(f"Not modules: {', '.join(unknown)}")
        chosen = [m for m in modules.MODULES if m in [str(x).strip().lower() for x in changes["modules"] or []]]
        current["modules"] = chosen if chosen != list(modules.MODULES) else []  # all four = no limit
    if "genie_space_id" in changes:
        space = str(changes["genie_space_id"] or "").strip()
        if space and not _SPACE.match(space):
            raise SettingsError("That is not a Genie space id (letters, digits, - and _, 8 or more characters).")
        current["genie_space_id"] = space
    statestore.write_text(NAME, json.dumps(current, indent=2))
    return current
