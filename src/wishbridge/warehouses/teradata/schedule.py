"""Step 4c - Schedule: run the converted ETL notebooks on a timetable, as ONE Databricks job.

`execute` runs the notebooks once. The legacy tool (SSIS agent job, Informatica workflow schedule, DataStage sequence)
ran them every night; the converted notebooks must too. This step creates a real Databricks job in the workspace:
the same tasks and the same order as `execute`, plus a cron timetable. It starts PAUSED, so nothing runs until the
person switches it on. Running it again changes the existing job (it is found again from the saved job id); it never
makes a second one.
"""

from __future__ import annotations

import re
from typing import Any

from .config import ProjectConfig, looks_like_prod
from .dbx import SqlError, Warehouse
from .state import load_state, save_step

# Databricks uses Quartz cron: seconds minutes hours day-of-month month day-of-week [year]
PRESETS: dict[str, tuple[str, str]] = {
    "hourly": ("0 0 * * * ?", "Every hour"),
    "daily": ("0 0 2 * * ?", "Every day at 02:00"),
    "weekdays": ("0 0 2 ? * MON-FRI", "Monday to Friday at 02:00"),
    "weekly": ("0 0 2 ? * MON", "Every Monday at 02:00"),
    "monthly": ("0 0 2 1 * ?", "On the 1st of every month at 02:00"),
}
DEFAULT_CRON = PRESETS["daily"][0]
DEFAULT_TIMEZONE = "UTC"
_FIELD = re.compile(r"^[0-9A-Za-z*?/,\-#LW]+$")


def check_cron(cron: str) -> str:
    """The cron text, or a SqlError saying what is wrong. A job that starts every second would run up the bill."""
    text = " ".join((cron or "").split())
    fields = text.split(" ")
    if len(fields) not in (6, 7) or not all(_FIELD.match(f) for f in fields):
        raise SqlError("The timetable must be a Quartz cron with 6 or 7 fields, for example '0 0 2 * * ?' (every day at 02:00).")
    seconds, minutes = fields[0], fields[1]
    every = re.match(r"^(?:\*|\d+)/(\d+)$", minutes)
    if not seconds.isdigit() or minutes == "*" or (every and int(every.group(1)) < 5):
        raise SqlError("The timetable is too frequent: it may run at most every 5 minutes, and the seconds must be a fixed number.")
    return text


def check_timezone(zone: str) -> str:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    zone = (zone or DEFAULT_TIMEZONE).strip()
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        if zone != "UTC":
            raise SqlError(f"Unknown time zone '{zone}'. Use a name like Asia/Kolkata or America/New_York.") from None
    return zone


def _tasks(cfg: ProjectConfig) -> list[dict[str, Any]]:
    from .execute import notebooks_to_run
    from .orchestration import job_tasks

    todo = notebooks_to_run(cfg)
    if not todo:
        raise SqlError("No uploaded notebooks - run `wishbridge convert` and `wishbridge deploy` first "
                       "(notebooks come from ETL sources such as Informatica).")
    return job_tasks(cfg, todo)[0]


def job_settings(cfg: ProjectConfig, tasks: list[dict[str, Any]], cron: str, timezone: str, paused: bool):
    """The Databricks job: the tasks in their legacy order, the timetable, and one run at a time."""
    from databricks.sdk.service.jobs import CronSchedule, JobSettings, NotebookTask, PauseStatus, Task, TaskDependency

    return JobSettings(
        name=f"WishBridge - {cfg.name}",
        tasks=[Task(task_key=t["key"], notebook_task=NotebookTask(notebook_path=t["path"]),
                    depends_on=[TaskDependency(task_key=d) for d in t["depends_on"]] or None) for t in tasks],
        schedule=CronSchedule(quartz_cron_expression=cron, timezone_id=timezone,
                              pause_status=PauseStatus.PAUSED if paused else PauseStatus.UNPAUSED),
        max_concurrent_runs=1,
        tags={"created_by": "wishbridge", "project": cfg.name},
    )


def saved(cfg: ProjectConfig) -> dict[str, Any]:
    return load_state(cfg).get("schedule") or {}


def run_schedule(cfg: ProjectConfig, cron: str = DEFAULT_CRON, timezone: str = DEFAULT_TIMEZONE, paused: bool = True,
                 allow_prod: bool = False, wh: Warehouse | None = None) -> dict[str, Any]:
    """Create the scheduled job, or change the one made before. Returns what was done and where to see it."""
    if looks_like_prod(cfg.target_schema) and not allow_prod:
        raise SqlError(f"Target {cfg.target_schema} looks like production. Pass --allow-prod to schedule notebooks there.")
    cron, timezone = check_cron(cron), check_timezone(timezone)
    tasks = _tasks(cfg)
    wh = wh or Warehouse(cfg)
    settings = job_settings(cfg, tasks, cron, timezone, paused)
    previous = saved(cfg).get("job_id")
    action = "created"
    job_id = None
    if previous:
        try:
            wh.w.jobs.reset(int(previous), settings)
            job_id, action = int(previous), "updated"
        except Exception as e:  # the job was deleted in the workspace: make it again
            if "does not exist" not in str(e).lower() and "not found" not in str(e).lower() and "RESOURCE_DOES_NOT_EXIST" not in str(e):
                raise SqlError(f"Could not update job {previous}: {str(e).strip().splitlines()[0][:300]}") from None
    if job_id is None:
        try:
            job_id = int(wh.w.jobs.create(name=settings.name, tasks=settings.tasks, schedule=settings.schedule,
                                          max_concurrent_runs=1, tags=settings.tags).job_id)
        except Exception as e:
            raise SqlError(f"Could not create the Databricks job: {str(e).strip().splitlines()[0][:300]}") from None
    host = (getattr(getattr(wh.w, "config", None), "host", "") or "").rstrip("/")
    result = {"job_id": job_id, "action": action, "cron": cron, "timezone": timezone, "paused": paused,
              "tasks": len(tasks), "url": f"{host}/#job/{job_id}" if host else ""}
    save_step(cfg, "schedule", result)
    return result


def set_paused(cfg: ProjectConfig, paused: bool, wh: Warehouse | None = None) -> dict[str, Any]:
    """Switch the timetable on or off without touching the tasks."""
    info = saved(cfg)
    if not info.get("job_id"):
        raise SqlError("There is no scheduled job yet: create the schedule first.")
    return run_schedule(cfg, info.get("cron") or DEFAULT_CRON, info.get("timezone") or DEFAULT_TIMEZONE, paused,
                        allow_prod=True, wh=wh)


def run_now(cfg: ProjectConfig, wh: Warehouse | None = None) -> dict[str, Any]:
    info = saved(cfg)
    if not info.get("job_id"):
        raise SqlError("There is no scheduled job yet: create the schedule first.")
    wh = wh or Warehouse(cfg)
    try:
        run_id = wh.w.jobs.run_now(int(info["job_id"])).run_id
    except Exception as e:
        raise SqlError(f"Could not start the job: {str(e).strip().splitlines()[0][:300]}") from None
    return {"run_id": int(run_id), "job_id": int(info["job_id"])}


def status(cfg: ProjectConfig, runs: int = 5, wh: Warehouse | None = None) -> dict[str, Any]:
    """What is saved, plus the latest runs read from the workspace (an empty list when it cannot be reached)."""
    info = dict(saved(cfg))
    info["scheduled"] = bool(info.get("job_id"))
    info["runs"] = []
    if info["scheduled"]:
        try:
            wh = wh or Warehouse(cfg)
            for r in wh.w.jobs.list_runs(job_id=int(info["job_id"]), limit=runs):
                state = r.state
                info["runs"].append({
                    "run_id": r.run_id, "started": getattr(r, "start_time", None),
                    "state": (state.life_cycle_state.value if state and state.life_cycle_state else ""),
                    "result": (state.result_state.value if state and state.result_state else ""),
                    "url": getattr(r, "run_page_url", "") or ""})
        except Exception as e:  # not signed in, or no access: the saved part is still useful
            info["runs_error"] = str(e).strip().splitlines()[0][:200] if str(e).strip() else type(e).__name__
    return info
