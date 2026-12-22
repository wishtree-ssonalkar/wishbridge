"""Sign-in, sessions and the Admin page of WishBridge's own web app.

Inside a Databricks App, Databricks signs people in and passes their email (mode "sso"). On a computer (or when
WISHBRIDGE_LOGIN=password), WishBridge keeps its own accounts: the first visit makes the administrator, who then adds
people and chooses which modules each may open (accounts.py). WISHBRIDGE_LOGIN=off switches sign-in off (one person on
their own computer).
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from .. import accounts, appsettings, modules, statestore

COOKIE = "wb_session"
PUBLIC = ("/login", "/setup", "/api/auth/", "/healthz", "/app/assets/")  # /app/assets/: the built files the login page needs
PLATFORM_HEADERS = (b"x-forwarded-email", b"x-forwarded-preferred-username")
REACT = Path(__file__).resolve().parents[3] / "frontend" / "dist" / "index.html"


def page() -> FileResponse:
    """The React app: it tells the pages (/login, /setup, /admin, /app/) apart by address."""
    return FileResponse(REACT)


def mode() -> str:
    """password, sso or off."""
    setting = (os.environ.get("WISHBRIDGE_LOGIN") or os.environ.get("SUITE_LOGIN") or "").strip().lower()
    if setting in ("off", "0", "false", "none"):
        return "off"
    if setting == "password":  # also inside a Databricks App: Databricks lets people in, then WishBridge asks who they are
        return "password"
    if setting == "sso" or os.environ.get("DATABRICKS_APP_NAME"):
        return "sso"
    return "password"


def identity(headers, cookies) -> str:
    """The signed-in person's email ('' if nobody is signed in)."""
    if mode() == "password":
        return accounts.read_session(cookies.get(COOKIE))
    return modules.person_email(headers)  # sso: what Databricks sent; off: the laptop's SUITE_LOCAL_USER, if set


def platform_email(headers) -> str:
    """The email Databricks confirmed, only inside a Databricks App (elsewhere a browser could send any header)."""
    return modules.person_email(headers) if os.environ.get("DATABRICKS_APP_NAME") else ""


def is_public(path: str) -> bool:
    return any(path == p.rstrip("/") or path.startswith(p) for p in PUBLIC)


def rewrite_identity(scope: dict, email: str) -> None:
    """Behind our own login, the only email that counts is the one we checked: whatever the browser sent is dropped."""
    kept = [(k, v) for k, v in scope["headers"] if k.lower() not in PLATFORM_HEADERS]
    if email:
        kept.append((b"x-forwarded-email", email.encode("utf-8")))
    scope["headers"] = kept


def redirect_to_login(request: Request):
    """What a person who is not signed in gets: the setup page on a first run, the login page after that."""
    path = request.url.path
    target = "/login" if not accounts.needs_setup() else "/setup"
    if request.method == "GET" and not path.startswith("/api/"):
        query = ("?next=" + quote(path + (("?" + request.url.query) if request.url.query else ""))) if target == "/login" \
            and path != "/" else ""
        return RedirectResponse(target + query, status_code=302)
    return JSONResponse({"detail": "Sign in first."}, status_code=401)


# ----------------------------------------------------------------- the routes

router = APIRouter()


class Credentials(BaseModel):
    email: str
    password: str = ""


class UserChange(BaseModel):
    email: str
    password: str | None = None
    modules: list[str] | None = None
    admin: bool | None = None
    disabled: bool | None = None


class Default(BaseModel):
    modules: list[str] = []


def _only_ours(listing: dict) -> dict:
    """WishBridge offers the three migration modules only (SupplyChain360 is the suite's)."""
    ours = list(modules.MIGRATION)
    people = {e: {**p, "modules": [m for m in p.get("modules", []) if m in ours]} for e, p in listing["users"].items()}
    return {**listing, "users": people, "modules": ours, "default": [m for m in listing["default"] if m in ours],
            "offered": [m for m in listing["offered"] if m in ours]}


def _me(request: Request) -> str:
    return identity(request.headers, request.cookies)


def _admin(request: Request) -> str:
    email = _me(request)
    if mode() == "off":
        raise HTTPException(403, "Sign-in is switched off (WISHBRIDGE_LOGIN=off), so there is no Admin page.")
    if not accounts.is_admin(email):
        raise HTTPException(403, "Only an administrator can do this.")
    return email


def _start_session(request: Request, response, email: str) -> None:
    response.set_cookie(COOKIE, accounts.make_session(email), max_age=accounts.SESSION_HOURS * 3600, httponly=True,
                        samesite="lax", secure=request.url.scheme == "https")


@router.get("/login", include_in_schema=False)
@router.get("/setup", include_in_schema=False)
def login_page():
    return page()


@router.get("/admin", include_in_schema=False)
def admin_page(request: Request):
    if not accounts.is_admin(_me(request)):
        return JSONResponse({"detail": "Only an administrator can open this page."}, status_code=403)
    return page()


@router.get("/api/auth/state", include_in_schema=False)
def auth_state(request: Request):
    email = _me(request)
    return {"confirmed_email": request.scope.get("platform_email", ""),
            "mode": mode(), "has_admin": not accounts.needs_setup(), "named_admins": bool(accounts.admins_from_env()),
            "person": email,
            "admin": accounts.is_admin(email), "superadmin": accounts.is_superadmin(email), "min_password": accounts.MIN_PASSWORD}


@router.post("/api/auth/login", include_in_schema=False)
def login(body: Credentials, request: Request):
    if mode() != "password":
        raise HTTPException(400, "Sign-in is handled by Databricks here.")
    try:
        email = accounts.check_login(body.email, body.password)
    except accounts.AccountError as problem:
        raise HTTPException(401, str(problem)) from None
    response = JSONResponse({"ok": True})
    _start_session(request, response, email)
    return response


@router.post("/api/auth/setup", include_in_schema=False)
def setup(body: Credentials, request: Request):
    if mode() != "password":
        raise HTTPException(400, "In a Databricks App the administrators are named in SUITE_ADMINS.")
    try:
        accounts.create_first_admin(body.email, body.password, request.scope.get("platform_email", ""))
    except accounts.AccountError as problem:
        raise HTTPException(400, str(problem)) from None
    response = JSONResponse({"ok": True})
    _start_session(request, response, body.email.strip().lower())
    return response


class NewPassword(BaseModel):
    email: str
    password: str


def _signed_in(request: Request, email: str):
    response = JSONResponse({"ok": True})
    _start_session(request, response, email.strip().lower())
    return response


@router.post("/api/auth/signup", include_in_schema=False)
def signup(body: NewPassword, request: Request):
    if mode() != "password":
        raise HTTPException(400, "Sign-in is handled by Databricks here.")
    try:
        accounts.sign_up(body.email, body.password, request.scope.get("platform_email", ""))
    except accounts.AccountError as problem:
        raise HTTPException(400, str(problem)) from None
    return _signed_in(request, body.email)


@router.post("/api/auth/reset", include_in_schema=False)
def reset(body: NewPassword, request: Request):
    if mode() != "password":
        raise HTTPException(400, "Sign-in is handled by Databricks here.")
    try:
        accounts.reset_password(body.email, body.password, request.scope.get("platform_email", ""))
    except accounts.AccountError as problem:
        raise HTTPException(400, str(problem)) from None
    return _signed_in(request, body.email)


@router.post("/api/auth/logout", include_in_schema=False)
def logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE)
    return response


@router.get("/api/admin/users", include_in_schema=False)
def admin_users(request: Request):
    _admin(request)
    me = _me(request)
    return {**_only_ours(accounts.listing()), "mode": mode(), "me": me, "superadmin": accounts.is_superadmin(me),
            "can_manage_admins": accounts.can_manage_admins(me)}


@router.post("/api/admin/users", include_in_schema=False)
def admin_save(body: UserChange, request: Request):
    me = _admin(request)
    try:
        return accounts.change_user(me, body.email, password=body.password or None, mods=body.modules,
                                    admin=body.admin, disabled=body.disabled)
    except accounts.AccountError as problem:
        raise HTTPException(400, str(problem)) from None


@router.delete("/api/admin/users/{email}", include_in_schema=False)
def admin_delete(email: str, request: Request):
    me = _admin(request)
    if email.strip().lower() == me:
        raise HTTPException(400, "You cannot delete yourself.")
    try:
        accounts.remove_user(me, email)
    except accounts.AccountError as problem:
        raise HTTPException(400, str(problem)) from None
    return {"ok": True}


@router.put("/api/admin/default", include_in_schema=False)
def admin_default(body: Default, request: Request):
    _admin(request)
    accounts.set_default(body.modules)
    return {"default": _only_ours(accounts.listing())["default"]}


class Settings(BaseModel):
    modules: list[str] | None = None
    genie_space_id: str | None = None


def _installation() -> dict:
    """What was fixed when the app was deployed: shown to the administrator, changed by deploying again."""
    return {"app": os.environ.get("DATABRICKS_APP_NAME", "") or "(running on a computer)",
            "login": mode(), "state": statestore.where(),
            "projects": os.environ.get("WISHBRIDGE_PROJECTS_VOLUME", ""),
            "warehouse": os.environ.get("SC360_WAREHOUSE_ID") or os.environ.get("WISHBRIDGE_WAREHOUSE_ID", ""),
            "modules_from_deploy": os.environ.get("SUITE_MODULES", "") or "all"}


@router.get("/api/admin/settings", include_in_schema=False)
def admin_settings(request: Request):
    _admin(request)
    return {**appsettings.get(), "installation": _installation(), "all_modules": list(modules.MIGRATION),
            "labels": modules.LABELS, "in_effect": modules.enabled()}


@router.put("/api/admin/settings", include_in_schema=False)
def admin_save_settings(body: Settings, request: Request):
    _admin(request)
    changes = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        appsettings.save(changes)
    except appsettings.SettingsError as problem:
        raise HTTPException(400, str(problem)) from None
    return admin_settings(request)
