"""WishBridge's own web app: it starts without the suite, offers the migration API only, and the schedule routes work."""

from fastapi.testclient import TestClient

from wishbridge.services import migration
from wishbridge.web import server

client = TestClient(server.app)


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
