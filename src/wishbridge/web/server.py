"""WishBridge's own web server: the React app (frontend/) and the JSON API it talks to (web/api_v1.py).

    wishbridge web                 http://localhost:8501  (the browser opens)
    (Databricks App: app.yaml runs this; the platform gives the port in DATABRICKS_APP_PORT)

It does not depend on the Supply Chain Suite. The look of the screens is the same because the UI code is the same.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse, RedirectResponse

from . import api_v1, auth

ROOT = Path(__file__).resolve().parents[3]  # the repository (a checkout); the built UI is in frontend/dist
DIST = ROOT / "frontend" / "dist"

# WishBridge offers the three migration modules (SupplyChain360 belongs to the Supply Chain Suite).
os.environ.setdefault("SUITE_MODULES", "assessment,code-migration,data-migration")

app = FastAPI(title="Wishtree WishBridge", docs_url=None, redoc_url=None)


@app.on_event("startup")
def _startup() -> None:
    from .. import hosting

    if hosting.is_app():  # analyze and convert in the app: installs the toolkit in the background, once per start
        from .. import toolkit_setup

        toolkit_setup.ensure_started()


@app.middleware("http")
async def sign_in_and_modules(request, call_next):
    """Who is this? (WishBridge's own login, or Databricks.) The email checked here is the only one the rest of the app
    sees, and every part of the app answers "not found" to a person who was not given that module."""
    from .. import hosting, modules

    path = request.url.path
    if auth.mode() == "password":
        request.scope["platform_email"] = auth.platform_email(request.headers)  # before the rewrite drops it
        email = auth.identity(request.headers, request.cookies)
        auth.rewrite_identity(request.scope, email)  # behind our login only the checked email counts
        if not email and not auth.is_public(path):
            return auth.redirect_to_login(request)
    else:
        email = modules.person_email(request.headers)
    hosting.set_viewer(email)
    # (the built files of the sign-in page are public: without them /login is a blank page)
    if (path == "/app" or path.startswith("/app/")) and not auth.is_public(path) and not modules.for_person(email):
        return JSONResponse({"detail": "WishBridge is not available to you. Ask the administrator."}, status_code=404)
    return await call_next(request)


app.include_router(auth.router)
app.include_router(api_v1.router)  # the JSON API any UI talks to

if (DIST / "index.html").is_file():
    from fastapi.staticfiles import StaticFiles

    app.mount("/app", StaticFiles(directory=DIST, html=True), name="react-app")


@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/app/")


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"wishbridge": "ok", "ui": (DIST / "index.html").is_file()}
