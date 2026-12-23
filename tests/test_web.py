"""WishBridge's own web app: it starts without the suite, offers the migration API only, and the schedule routes work."""

import pytest
from fastapi.testclient import TestClient

from wishbridge.services import migration
from wishbridge.web import server

client = TestClient(server.app)


@pytest.fixture(autouse=True)
def _no_login_unless_asked(monkeypatch, tmp_path):
    monkeypatch.setenv("WISHBRIDGE_LOGIN", "off")
    monkeypatch.delenv("DATABRICKS_APP_NAME", raising=False)
    monkeypatch.setenv("SC360_HOME", str(tmp_path))
    monkeypatch.delenv("SUITE_USERS_FILE", raising=False)


def test_the_app_is_standalone_and_answers():
    assert client.get("/healthz").json()["wishbridge"] == "ok"
    me = client.get("/api/v1/me").json()
    assert set(me["modules"]) <= {"assessment", "code-migration", "data-migration"}  # no SupplyChain360 here
    assert client.get("/", follow_redirects=False).status_code in (302, 307)


def test_no_supply_chain_routes_and_no_suite_import():
    paths = set(server.app.openapi()["paths"])
    assert not [p for p in paths if "/scm" in p or "supply-chain" in p or "insights" in p]
    import sys

    assert not [m for m in sys.modules if m.startswith(("suite", "sc360", "supplychain360"))]


def test_schedule_routes_pass_the_values_on(monkeypatch):
    seen = {}
    info = {"scheduled": True, "paused": True, "runs": [], "presets": [], "default_cron": "x", "default_timezone": "UTC"}
    monkeypatch.setattr(migration, "schedule_status", lambda name: info)
    monkeypatch.setattr(migration, "schedule_save", lambda name, cron, tz, enabled, allow_prod=False: seen.update(save=(name, cron, tz, enabled, allow_prod)) or info)
    monkeypatch.setattr(migration, "schedule_pause", lambda name, paused: seen.update(pause=(name, paused)) or info)
    monkeypatch.setattr(migration, "schedule_run_now", lambda name: seen.update(now=name) or {"run_id": 5})
    base = "/api/v1/migration/projects/demo/schedule"
    assert client.get(base).json()["scheduled"] is True
    assert client.put(base, json={"cron": "0 0 3 * * ?", "timezone": "Asia/Kolkata", "enabled": True}).status_code == 200
    assert seen["save"] == ("demo", "0 0 3 * * ?", "Asia/Kolkata", True, False)
    assert client.put(base + "/paused", json={"paused": False}).status_code == 200 and seen["pause"] == ("demo", False)
    assert client.post(base + "/run-now").json()["run_id"] == 5 and seen["now"] == "demo"


def test_sign_in_first_admin_and_who_sees_what(monkeypatch):
    monkeypatch.setenv("WISHBRIDGE_LOGIN", "password")
    c = TestClient(server.app)
    assert c.get("/api/v1/me").status_code == 401  # nobody signed in: nothing is shown
    assert c.get("/login").status_code == 200 and c.get("/healthz").status_code == 200  # the login page itself is open
    assert c.get("/api/auth/state").json()["has_admin"] is False
    assert c.post("/api/auth/setup", json={"email": "boss@x.com", "password": "correct horse 1"}).status_code == 200
    me = c.get("/api/v1/me").json()
    assert me["person"] == "boss@x.com" and me["admin"] is True
    assert me["modules"] == ["assessment", "code-migration", "data-migration"]
    users = c.get("/api/admin/users").json()
    assert users["modules"] == ["assessment", "code-migration", "data-migration"]  # no SupplyChain360 on this admin page
    # the administrator adds an assessment-only person
    r = c.post("/api/admin/users", json={"email": "anna@x.com", "password": "another pass 22", "modules": ["assessment"]})
    assert r.status_code == 200
    anna = TestClient(server.app)
    assert anna.post("/api/auth/login", json={"email": "anna@x.com", "password": "another pass 22"}).status_code == 200
    assert anna.get("/api/v1/me").json()["modules"] == ["assessment"]
    assert anna.get("/api/admin/users").status_code == 403  # not an administrator
    assert anna.get("/admin").status_code == 403
    # her pages: assessment yes, the code migration phase no
    assert anna.post("/api/v1/assessment/projects/blank", json={"name": "t1", "source": "ssis", "goal": "code-migration"}).status_code == 404


def test_a_forged_email_header_means_nothing_behind_the_login(monkeypatch):
    monkeypatch.setenv("WISHBRIDGE_LOGIN", "password")
    c = TestClient(server.app)
    assert c.get("/api/v1/me", headers={"X-Forwarded-Email": "boss@x.com"}).status_code == 401


def test_load_behavior_routes_pass_the_values_on(monkeypatch):
    seen = {}
    monkeypatch.setattr(migration, "load_behavior", lambda name, refresh=False: seen.update(get=(name, refresh)) or {"files": []})
    monkeypatch.setattr(migration, "load_behavior_save", lambda name, changes: seen.update(save=(name, changes)) or {"files": []})
    base = "/api/v1/migration/projects/demo/load-behavior"
    assert client.get(base + "?refresh=true").status_code == 200 and seen["get"] == ("demo", True)
    assert client.put(base, json={"changes": {"a.dtsx": {"pattern": "full", "key": ""}}}).status_code == 200
    assert seen["save"] == ("demo", {"a.dtsx": {"pattern": "full", "key": ""}})


def test_the_sign_in_page_gets_its_files_before_anyone_has_signed_in(monkeypatch):
    """Once the app has people, someone not signed in has no modules: /login must still get its built files, or it is blank."""
    import re

    from wishbridge import modules

    dist = server.DIST / "index.html"
    if not dist.is_file():
        pytest.skip("the screens are not built")
    asset = re.search(r'/app/assets/[^"]+\.css', dist.read_text(encoding="utf-8")).group(0)
    monkeypatch.setenv("WISHBRIDGE_LOGIN", "password")
    monkeypatch.setattr(modules, "for_person", lambda email: [])
    assert client.get("/login").status_code == 200
    assert client.get(asset).status_code == 200
    assert client.get("/app/", follow_redirects=False).status_code in (302, 307, 404)  # the app itself still needs a person
