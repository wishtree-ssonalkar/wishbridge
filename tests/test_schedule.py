"""Scheduling the converted ETL notebooks as a Databricks job (a fake workspace; nothing reaches Databricks)."""

from types import SimpleNamespace as NS

import pytest

from wishbridge.warehouses.informatica import schedule as sch
from wishbridge.warehouses.informatica.config import load_config
from wishbridge.warehouses.informatica.dbx import SqlError
from wishbridge.warehouses.informatica.state import save_step


class FakeJobs:
    def __init__(self):
        self.created, self.reset_calls, self.runs_started, self.deleted_ids = [], [], [], set()

    def create(self, **kw):
        self.created.append(kw)
        return NS(job_id=700 + len(self.created))

    def reset(self, job_id, new_settings):
        if job_id in self.deleted_ids:
            raise RuntimeError("RESOURCE_DOES_NOT_EXIST: Job does not exist")
        self.reset_calls.append((job_id, new_settings))

    def run_now(self, job_id):
        self.runs_started.append(job_id)
        return NS(run_id=9001)

    def list_runs(self, job_id, limit):
        return [NS(run_id=9001, start_time=1, run_page_url="https://x/run/9001",
                   state=NS(life_cycle_state=NS(value="TERMINATED"), result_state=NS(value="SUCCESS")))]


class FakeWh:
    def __init__(self):
        self.w = NS(jobs=FakeJobs(), config=NS(host="https://dbc-x.cloud.databricks.com/"))


@pytest.fixture
def cfg(tmp_path):
    p = tmp_path / "project.yml"
    p.write_text("source: informatica\ndatabricks: {catalog: main, schema: dev}\n", encoding="utf-8")
    c = load_config(p)
    save_step(c, "deploy", {"files": [
        {"file": "load_customers.xml", "results": [{"kind": "notebook", "action": "upload", "ok": True, "path": "/Workspace/x/load_customers"}]},
        {"file": "load_sales.xml", "results": [{"kind": "notebook", "action": "upload", "ok": True, "path": "/Workspace/x/load_sales"}]}]})
    return c


def test_the_job_is_created_paused_with_every_notebook_as_a_task(cfg):
    wh = FakeWh()
    res = sch.run_schedule(cfg, wh=wh)
    assert res["action"] == "created" and res["paused"] and res["tasks"] == 2 and res["job_id"] == 701
    made = wh.w.jobs.created[0]
    assert made["name"] == "WishBridge - " + cfg.name and made["max_concurrent_runs"] == 1
    assert [t.notebook_task.notebook_path for t in made["tasks"]] == ["/Workspace/x/load_customers", "/Workspace/x/load_sales"]
    assert made["schedule"].quartz_cron_expression == "0 0 2 * * ?" and made["schedule"].pause_status.value == "PAUSED"
    assert res["url"] == "https://dbc-x.cloud.databricks.com/#job/701"


def test_running_it_again_changes_the_same_job_and_the_timetable_can_be_switched_on(cfg):
    wh = FakeWh()
    sch.run_schedule(cfg, wh=wh)
    res = sch.run_schedule(cfg, "0 30 1 * * ?", "Asia/Kolkata", paused=False, wh=wh)
    assert res["action"] == "updated" and res["job_id"] == 701 and len(wh.w.jobs.created) == 1
    settings = wh.w.jobs.reset_calls[0][1]
    assert settings.schedule.quartz_cron_expression == "0 30 1 * * ?" and settings.schedule.timezone_id == "Asia/Kolkata"
    assert settings.schedule.pause_status.value == "UNPAUSED"
    off = sch.set_paused(cfg, True, wh=wh)
    assert off["paused"] and off["cron"] == "0 30 1 * * ?"


def test_a_job_deleted_in_the_workspace_is_made_again(cfg):
    wh = FakeWh()
    sch.run_schedule(cfg, wh=wh)
    wh.w.jobs.deleted_ids.add(701)
    res = sch.run_schedule(cfg, wh=wh)
    assert res["action"] == "created" and res["job_id"] == 702


@pytest.mark.parametrize("cron", ["", "* * * * *", "* * * * * ?", "0 * * * * ?", "0 0/2 * * * ?", "0 0 2 * * ? * extra", "0 0 2 ; drop * ?"])
def test_a_timetable_that_is_wrong_or_far_too_frequent_is_refused(cfg, cron):
    with pytest.raises(SqlError):
        sch.run_schedule(cfg, cron, wh=FakeWh())


def test_ready_made_timetables_are_all_accepted_and_an_unknown_zone_is_refused(cfg):
    for cron, _ in sch.PRESETS.values():
        assert sch.check_cron(cron) == cron
    assert sch.check_timezone("Asia/Kolkata") == "Asia/Kolkata"
    with pytest.raises(SqlError, match="Unknown time zone"):
        sch.check_timezone("Mars/Base")


def test_nothing_to_schedule_before_the_notebooks_are_deployed(tmp_path):
    p = tmp_path / "project.yml"
    p.write_text("source: informatica\ndatabricks: {catalog: main, schema: dev}\n", encoding="utf-8")
    with pytest.raises(SqlError, match="No uploaded notebooks"):
        sch.run_schedule(load_config(p), wh=FakeWh())


def test_a_production_looking_schema_needs_permission(tmp_path):
    p = tmp_path / "project.yml"
    p.write_text("source: informatica\ndatabricks: {catalog: main, schema: prod_sales}\n", encoding="utf-8")
    with pytest.raises(SqlError, match="production"):
        sch.run_schedule(load_config(p), wh=FakeWh())


def test_run_now_and_status_need_the_job_first_then_show_the_runs(cfg):
    wh = FakeWh()
    with pytest.raises(SqlError, match="no scheduled job"):
        sch.run_now(cfg, wh=wh)
    assert sch.status(cfg, wh=wh)["scheduled"] is False
    sch.run_schedule(cfg, wh=wh)
    assert sch.run_now(cfg, wh=wh) == {"run_id": 9001, "job_id": 701}
    info = sch.status(cfg, wh=wh)
    assert info["scheduled"] and info["runs"][0]["result"] == "SUCCESS" and info["runs"][0]["url"].endswith("/9001")


def test_the_job_file_written_by_execute_carries_a_paused_timetable(cfg):
    from wishbridge.warehouses.informatica.orchestration import write_job_definition
    import json

    out = write_job_definition(cfg, [{"key": "a", "file": "a.xml", "path": "/p/a", "depends_on": []}])
    assert json.loads(out.read_text(encoding="utf-8"))["schedule"]["pause_status"] == "PAUSED"
