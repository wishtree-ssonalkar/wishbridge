"""Starts WishBridge inside a Databricks App (option 3). On a laptop, use `Start WishBridge Web.cmd` instead.

Databricks Apps gives the port in DATABRICKS_APP_PORT and puts the app behind its own sign-in. The app is WishBridge's
own React web app (frontend/dist) and its JSON API (src/wishbridge/web). The Streamlit app is still there (`wishbridge ui`).
"""

import os
import sys

here = os.path.dirname(os.path.abspath(__file__))
# The WishBridge package is in src/ at the root of the repository (a Git deployment and deploy-databricks-app.ps1
# upload the same layout). Background runs (python -m wishbridge) find it the same way.
src = os.path.join(os.path.dirname(here), "src")
os.environ["PYTHONPATH"] = src + os.pathsep + os.environ.get("PYTHONPATH", "")
os.environ.setdefault("WISHBRIDGE_HOME", os.path.join(os.path.expanduser("~"), "wishbridge"))
# Start from src/: a stray copy of the package elsewhere (e.g. left over from an older upload) can never be imported
# instead of this one.
python = os.path.abspath(sys.executable)  # before changing folder: it can be a relative path
os.chdir(src)

os.execv(python, [
    python, "-m", "uvicorn", "wishbridge.web.server:app",
    "--host", "0.0.0.0", "--port", os.environ.get("DATABRICKS_APP_PORT", "8000"),
    "--proxy-headers", "--forwarded-allow-ips", "*", "--log-level", "warning",
])
