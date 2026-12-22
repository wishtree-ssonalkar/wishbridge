"""WishBridge's own web server: the React app (frontend/) and the JSON API it talks to (web/api_v1.py).

    wishbridge web                 http://localhost:8501  (the browser opens)
    (Databricks App: app.yaml runs this; the platform gives the port in DATABRICKS_APP_PORT)

It does not depend on the Supply Chain Suite. The look of the screens is the same because the UI code is the same.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from . import api_v1

ROOT = Path(__file__).resolve().parents[3]  # the repository (a checkout); the built UI is in frontend/dist
DIST = ROOT / "frontend" / "dist"

app = FastAPI(title="Wishtree WishBridge", docs_url=None, redoc_url=None)


@app.on_event("startup")
def _startup() -> None:
    from .. import hosting

    if hosting.is_app():  # analyze and convert in the app: installs the toolkit in the background, once per start
        from .. import toolkit_setup

        toolkit_setup.ensure_started()


@app.middleware("http")
async def _who(request, call_next):
    from .. import hosting, modules

    hosting.set_viewer(modules.person_email(request.headers))
    return await call_next(request)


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
