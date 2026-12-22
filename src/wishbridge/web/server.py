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
