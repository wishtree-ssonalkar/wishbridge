"""The people who may use this installation, and which modules each of them was given.

An administrator manages this in the suite's Admin page (suite/server.py); the file is `users.json` next to the
businesses (SUITE_USERS_FILE, or <SC360_HOME>/users.json). It holds, per person (by email):

    modules    which of the four modules they may use (see modules.py)
    admin      may open the Admin page; an admin may use every module
    disabled   cannot sign in or use anything
    password   a salted scrypt hash, for installations with their own login. Never the password itself.
               (In a Databricks App people sign in through Databricks: no password is kept.)

`default` is what a person who is signed in but not listed gets: nothing, unless an admin changes it.
Passwords are never written anywhere else, and the file is kept out of git.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from . import modules, statestore

_LOCK = threading.RLock()
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD = 8
DEFAULT_MODULES = ("assessment",)


class AccountError(ValueError):
    """A message for the administrator or the person signing in."""


def users_file() -> Path:
    """Where users.json is when the suite runs on a laptop (in a Databricks App it is on the state volume)."""
    return statestore.local_dir() / "users.json"


def _read() -> dict:
    text = statestore.read_text("users.json")
    data = json.loads(text) if text else {}
    # Until an administrator changes it, a person without an entry (or who creates their own account) gets the assessment only.
    return {"users": data.get("users") or {}, "default": modules._names(data.get("default", list(DEFAULT_MODULES)))}


def _write(data: dict) -> None:
    statestore.write_text("users.json", json.dumps(data, indent=2))


# ----------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def _password_ok(password: str, stored: str) -> bool:
    try:
        _kind, salt, digest = stored.split("$")
        again = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(again.hex(), digest)
    except (ValueError, TypeError):
        return False


def _clean_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not _EMAIL.match(email):
        raise AccountError("Enter a valid email address.")
    return email


def _check_password(password: str) -> None:
    if len(password or "") < MIN_PASSWORD:
        raise AccountError(f"The password needs at least {MIN_PASSWORD} characters.")


# ----------------------------------------------------------------- who is there

def _emails(var: str) -> list[str]:
    return [e.strip().lower() for e in os.environ.get(var, "").replace(";", ",").split(",") if e.strip()]


def superadmins_from_env() -> list[str]:
    """Super administrators (SUITE_SUPERADMINS): fixed at deployment, so nobody can change their access from the
    Admin page. They have every module, can make other administrators and decide which modules those may use."""
    return _emails("SUITE_SUPERADMINS")


def is_superadmin(email: str) -> bool:
    return (email or "").strip().lower() in superadmins_from_env()


def admins_from_env() -> list[str]:
    """Administrators named by the installer (SUITE_ADMINS, and the super administrators): how the first admin
    exists in a Databricks App."""
    return list(dict.fromkeys(_emails("SUITE_ADMINS") + superadmins_from_env()))


def can_manage_admins(email: str) -> bool:
    """Only a super administrator may change other administrators - or anybody, when none is set (a laptop)."""
    return is_superadmin(email) or not superadmins_from_env()


def has_admin() -> bool:
    with _LOCK:
        return bool(admins_from_env()) or any(u.get("admin") and not u.get("disabled") for u in _read()["users"].values())


def needs_setup() -> bool:
    """True until an administrator who can sign in with a password exists (the first run of the suite's own login)."""
    with _LOCK:
        return not any(u.get("admin") and not u.get("disabled") and u.get("password") for u in _read()["users"].values())


def configured() -> bool:
    """True once an admin manages access here: from then on, a person gets only what they were given."""
    return has_admin() or bool(_read()["users"])


def get(email: str) -> dict | None:
    with _LOCK:
        return _read()["users"].get((email or "").strip().lower())


def is_admin(email: str) -> bool:
    email = (email or "").strip().lower()
    if not email:
        return False
    if email in admins_from_env():
        return True
    user = get(email)
    return bool(user and user.get("admin") and not user.get("disabled"))


def user_modules(email: str) -> list[str]:
    """The modules of a person, within what the installation offers; an admin has all of them."""
    offered = modules.enabled()
    email = (email or "").strip().lower()
    user = get(email)
    if user and user.get("disabled"):
        return []
    if is_superadmin(email) or (is_admin(email) and not (user or {}).get("limited")):
        return offered  # an administrator the super administrator has limited gets only the modules given
    granted = modules._names(user.get("modules")) if user else _read()["default"]
    return [m for m in offered if m in granted]


def listing() -> dict:
    """What the Admin page shows. Password hashes never leave this module."""
    with _LOCK:
        data = _read()
    people = {e: {"modules": modules._names(u.get("modules")), "admin": bool(u.get("admin")),
                  "disabled": bool(u.get("disabled")), "has_password": bool(u.get("password")),
                  "limited": bool(u.get("limited")), "created": u.get("created", "")} for e, u in sorted(data["users"].items())}
    for email in admins_from_env():
        people.setdefault(email, {"modules": [], "admin": True, "disabled": False, "has_password": False,
                                  "limited": False, "created": ""})
        people[email]["from_installer"] = True
        people[email]["admin"] = True
    for email in people:
        people[email]["superadmin"] = is_superadmin(email)
    return {"users": people, "default": data["default"], "modules": list(modules.MODULES),
            "labels": modules.LABELS, "offered": modules.enabled()}


# ----------------------------------------------------------------- changes (the Admin page)

def _admins_left(data: dict, leaving: str = "") -> bool:
    others = [e for e, u in data["users"].items() if e != leaving and u.get("admin") and not u.get("disabled")]
    return bool(others) or bool([e for e in admins_from_env() if e != leaving])


def save_user(email: str, *, password: str | None = None, mods=None, admin: bool | None = None,
              disabled: bool | None = None) -> dict:
    """Creates the person, or changes only what is given. Refuses to leave the installation without an admin."""
    email = _clean_email(email)
    with _LOCK:
        data = _read()
        user = data["users"].get(email) or {"created": time.strftime("%Y-%m-%d %H:%M"), "modules": []}
        if password:
            _check_password(password)
            user["password"] = hash_password(password)
        if mods is not None:
            user["modules"] = modules._names(mods)
        if admin is not None:
            user["admin"] = bool(admin)
        if disabled is not None:
            user["disabled"] = bool(disabled)
        data["users"][email] = user
        if not _admins_left(data):
            raise AccountError("There must always be one administrator who is not disabled.")
        _write(data)
    return listing()["users"][email]


def _is_admin_person(email: str, data: dict) -> bool:
    user = data["users"].get(email) or {}
    return bool(user.get("admin")) or email in admins_from_env()


def change_user(actor: str, email: str, *, password: str | None = None, mods=None, admin: bool | None = None,
                disabled: bool | None = None) -> dict:
    """What the Admin page does: save_user with the rules of who may change whom."""
    actor, target = (actor or "").strip().lower(), _clean_email(email)
    boss = can_manage_admins(actor)
    if is_superadmin(target):
        if password and target == actor and mods is None and admin is None and disabled is None:
            return save_user(target, password=password)  # a super administrator may change their own password
        raise AccountError("A super administrator's access is fixed and cannot be changed here.")
    with _LOCK:
        data = _read()
        is_admin_target = _is_admin_person(target, data)
    if not boss:
        if is_admin_target:
            raise AccountError("Only a super administrator can change another administrator.")
        if admin:
            raise AccountError("Only a super administrator can make someone an administrator.")
        if mods is not None:  # never more than the administrator has themselves
            mods = [m for m in modules._names(mods) if m in user_modules(actor)]
    # an administrator the super administrator makes or edits is limited to the modules ticked (none to begin with)
    limit = boss and ((bool(admin) and not is_admin_target) or (is_admin_target and mods is not None))
    if limit and mods is None:
        mods = []
    result = save_user(target, password=password, mods=mods, admin=admin, disabled=disabled)
    if limit:
        with _LOCK:
            data = _read()
            data["users"][target]["limited"] = True
            _write(data)
        result = listing()["users"][target]
    return result


def remove_user(actor: str, email: str) -> None:
    target = (email or "").strip().lower()
    if is_superadmin(target):
        raise AccountError("A super administrator cannot be deleted.")
    with _LOCK:
        is_admin_target = _is_admin_person(target, _read())
    if is_admin_target and not can_manage_admins(actor):
        raise AccountError("Only a super administrator can delete an administrator.")
    delete_user(target)


def delete_user(email: str) -> None:
    email = (email or "").strip().lower()
    with _LOCK:
        data = _read()
        if email not in data["users"]:
            raise AccountError("No such person.")
        del data["users"][email]
        if not _admins_left(data) and (has_admin() or data["users"]):
            raise AccountError("There must always be one administrator.")
        _write(data)


def sign_up(email: str, password: str, verified: str = "") -> None:
    """A person makes their own account: they get what 'anyone not in the list' gets (normally nothing until an
    administrator ticks modules). `verified` is the email Databricks has confirmed (a Databricks App); where there is
    none (a laptop) an account that an administrator already made cannot be taken over this way."""
    email = _clean_email(email)
    verified = (verified or "").strip().lower()
    if verified and verified != email:
        raise AccountError(f"Use the email you are signed in to Databricks with ({verified}).")
    with _LOCK:
        data = _read()
        user = data["users"].get(email)
        if user and user.get("password"):
            raise AccountError("This email already has an account. Sign in, or use Forgot password.")
        if user and not verified:
            raise AccountError("An administrator already added this email: ask them to set your password.")
    _check_password(password)
    if user:  # added by an administrator, no password yet: keep what they were given
        save_user(email, password=password)
    else:
        save_user(email, password=password, mods=list(listing()["default"]))


def reset_password(email: str, password: str, verified: str = "") -> None:
    """Forgot password: only the person Databricks has confirmed can choose a new one for their own account."""
    email = _clean_email(email)
    if not verified or verified.strip().lower() != email:
        raise AccountError("We cannot confirm that this is you here. Ask your administrator to reset your password.")
    if not get(email) and email not in admins_from_env():
        raise AccountError("This email has no account yet. Use Create account.")
    _check_password(password)
    save_user(email, password=password)


def set_default(mods) -> None:
    with _LOCK:
        data = _read()
        data["default"] = modules._names(mods)
        _write(data)


def create_first_admin(email: str, password: str, verified: str = "") -> None:
    """The first run: whoever opens the setup page makes the administrator (only while there is none). In a Databricks
    App `verified` is the email Databricks confirmed: nobody can take another administrator's account."""
    if verified and verified.strip().lower() != (email or "").strip().lower():
        raise AccountError(f"Use the email you are signed in to Databricks with ({verified.strip().lower()}).")
    with _LOCK:
        named = admins_from_env()  # in a Databricks App only the people the installer named may take these accounts
        mine = (email or "").strip().lower()
        if named:
            existing = _read()["users"].get(mine) or {}
            if mine not in named or existing.get("password"):
                raise AccountError("Use the administrator email set up for this app." if mine not in named
                                   else "This administrator already has a password. Sign in instead.")
        elif not needs_setup():
            raise AccountError("An administrator already exists.")
    save_user(email, password=password, admin=True, mods=list(modules.MODULES))


# ----------------------------------------------------------------- signing in

_FAILS: dict[str, list[float]] = {}
LOCK_AFTER, LOCK_SECONDS = 5, 15 * 60


def _locked(email: str) -> bool:
    now = time.time()
    recent = [t for t in _FAILS.get(email, []) if now - t < LOCK_SECONDS]
    _FAILS[email] = recent
    return len(recent) >= LOCK_AFTER


def check_login(email: str, password: str) -> str:
    """The person's email if the password is right; otherwise AccountError (same message for every reason)."""
    email = (email or "").strip().lower()
    if _locked(email):
        raise AccountError("Too many wrong attempts. Try again in 15 minutes.")
    user = get(email)
    ok = bool(user and user.get("password") and not user.get("disabled") and _password_ok(password or "", user["password"]))
    if not ok:
        _FAILS.setdefault(email, []).append(time.time())
        raise AccountError("The email or password is not right.")
    _FAILS.pop(email, None)
    return email


# ----------------------------------------------------------------- the session cookie

SESSION_HOURS = 12


def _secret() -> bytes:
    with _LOCK:
        key = statestore.read_text("session.key")
        if not key:
            key = secrets.token_hex(32)
            statestore.write_text("session.key", key)
        return key.strip().encode("utf-8")


def make_session(email: str) -> str:
    body = f"{email}|{int(time.time()) + SESSION_HOURS * 3600}"
    return f"{body}|{hmac.new(_secret(), body.encode('utf-8'), hashlib.sha256).hexdigest()}"


def read_session(cookie: str | None) -> str:
    """The email in a valid, unexpired session cookie ('' otherwise, also when the person was since disabled)."""
    try:
        email, expires, signature = (cookie or "").rsplit("|", 2)
        good = hmac.new(_secret(), f"{email}|{expires}".encode("utf-8"), hashlib.sha256).hexdigest()
        if hmac.compare_digest(good, signature) and int(expires) > time.time():
            user = get(email)
            if (user and not user.get("disabled")) or email in admins_from_env():
                return email
    except (ValueError, TypeError):
        pass
    return ""
