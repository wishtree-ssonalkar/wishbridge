"""WishBridge's JSON API, version 1: what any user interface (the React app, a script, a future UI) talks to.

This file only turns HTTP into calls of wishbridge.services.* and back; there is no business logic here. Who may call it
is decided by the modules this installation offers (SUITE_MODULES, all by default).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel

from wishbridge import accounts, modules
from wishbridge.services import assessment, fixing, migration, settings as settings_svc, share, codedb, reporting, ai_assist
from wishbridge.services.assessment import ServiceError

MAX_ZIP = 200 * 1024 * 1024


def _module_needed(*needed: str):
    def check(request: Request) -> None:
        mods = modules.for_headers(request.headers)
        if not any(m in mods for m in needed):
            raise HTTPException(404, "This part of WishBridge is not available to you.")
    return check


def _project_phase_allowed(request: Request) -> None:
    """A project belongs to the phase it is in (assessment, code or data migration): only people who have that part may use it."""
    name = request.path_params.get("name")
    if not name:
        return
    from wishbridge.config import normalise_phase
    from wishbridge.ui import helpers as h

    mods = modules.for_headers(request.headers)
    try:
        phase = normalise_phase(h.read_raw(assessment._open(name)).get("phase"))
    except Exception:  # noqa: BLE001 - not found, unreadable: the route itself reports it
        return
    if phase in modules.MIGRATION and phase not in mods:
        raise HTTPException(404, "This part of WishBridge is not available to you.")


_ANY_MIGRATION = ("assessment", "code-migration", "data-migration")
router = APIRouter(prefix="/api/v1", tags=["v1"])
assess = APIRouter(prefix="/assessment", dependencies=[Depends(_module_needed(*_ANY_MIGRATION)), Depends(_project_phase_allowed)])


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ServiceError as problem:
        raise HTTPException(400, str(problem)) from None


@router.get("/me")
def me(request: Request):
    """Who is signed in and what they may open: the first call of every UI."""
    mods = [m for m in modules.for_headers(request.headers) if m in modules.MIGRATION]
    person = modules.person_email(request.headers)
    return {"person": person, "modules": mods, "admin": accounts.is_admin(person),
            "superadmin": accounts.is_superadmin(person)}


@assess.get("/sources")
def sources():
    return assessment.source_choices()


@assess.get("/projects")
def projects(request: Request):
    mods = modules.for_headers(request.headers)
    return [p for p in _call(assessment.list_projects) if not p["phase"] or p["phase"] not in modules.MIGRATION or p["phase"] in mods]


class FromGit(BaseModel):
    url: str
    branch: str = ""
    token: str = ""


@assess.post("/code/zip")
async def code_zip(file: UploadFile = File(...)):
    data = await file.read(MAX_ZIP + 1)
    if len(data) > MAX_ZIP:
        raise HTTPException(413, "The zip is larger than 200 MB: send a smaller folder, or use a Git repository.")
    return _call(assessment.code_from_zip, file.filename or "code.zip", data)


@assess.post("/code/git")
def code_git(body: FromGit):
    return _call(assessment.code_from_git, body.url, body.branch, body.token)


class FolderPath(BaseModel):
    path: str = ""


@assess.post("/code/pick-folder")
def pick_folder(body: FolderPath):
    return _call(assessment.pick_folder, body.path)


@assess.get("/code/volume")
def code_volume_info():
    return _call(assessment.volume_info)


@assess.post("/code/volume")
def code_volume(body: FolderPath):
    return _call(assessment.open_volume_folder, body.path)


@assess.post("/code/folder")
def code_folder(body: FolderPath):
    return _call(assessment.open_folder, body.path)


class BlankProject(BaseModel):
    name: str
    source: str
    goal: str = "assessment"


@assess.post("/projects/blank")
def blank_project(body: BlankProject, request: Request):
    if body.goal in modules.MIGRATION and body.goal not in modules.for_headers(request.headers):
        raise HTTPException(404, "This part of WishBridge is not available to you.")
    return _call(assessment.create_blank_project, body.name, body.source, body.goal)


@router.get("/system")
def system_state():
    return _call(assessment.system_state)


@router.post("/system/check")
def system_check():
    return _call(assessment.system_check)


@router.post("/system/install")
def system_install():
    return _call(assessment.system_install)


class NewProject(BaseModel):
    code_id: str
    name: str
    source: str


@assess.post("/projects")
def create_project(body: NewProject):
    return _call(assessment.create_project, body.code_id, body.name, body.source)


@assess.get("/projects/{name}")
def project(name: str):
    return _call(assessment.summary, name)


@assess.post("/projects/{name}/run", dependencies=[Depends(_module_needed("assessment"))])
def run(name: str):
    return _call(assessment.start_assessment, name)


@assess.get("/projects/{name}/status")
def status(name: str):
    return _call(assessment.status, name) or {"state": "none", "steps": []}




@assess.get("/projects/{name}/report", response_class=HTMLResponse)
def report(name: str):
    return HTMLResponse(_call(assessment.report_html, name), headers={"Content-Security-Policy": "sandbox allow-scripts"})


@assess.get("/projects/{name}/package")
def package(name: str):
    path = _call(assessment.package_path, name)
    return FileResponse(path, filename=path.name, media_type="application/zip")


router.include_router(assess)

# ----------------------------------------------------------------- code migration and data migration

mig = APIRouter(prefix="/migration", dependencies=[Depends(_module_needed(*_ANY_MIGRATION)), Depends(_project_phase_allowed)])


class Phase(BaseModel):
    phase: str


class RunRequest(BaseModel):
    what: str
    recreate: bool = False
    ai: bool = False
    only: list[str] | None = None
    steps: list[str] | None = None
    password: str = ""


class MapRows(BaseModel):
    rows: list[dict]


@mig.post("/open-zip")
async def open_zip(file: UploadFile = File(...)):
    data = await file.read(MAX_ZIP + 1)
    if len(data) > MAX_ZIP:
        raise HTTPException(413, "The zip is larger than 200 MB.")
    return _call(migration.open_assessment_zip, file.filename or "package.zip", data)


@mig.get("/projects/{name}")
def mig_overview(name: str):
    return _call(migration.overview, name)


@mig.put("/projects/{name}/phase")
def mig_phase(name: str, body: Phase, request: Request):
    if body.phase in modules.MIGRATION and body.phase not in modules.for_headers(request.headers):
        raise HTTPException(404, "This part of WishBridge is not available to you.")
    return _call(migration.set_phase, name, body.phase)


@mig.get("/projects/{name}/settings")
def mig_settings(name: str):
    return _call(migration.get_settings, name)


@mig.put("/projects/{name}/settings")
async def mig_save_settings(name: str, request: Request):
    body = await request.json()
    return _call(migration.save_settings, name, {k: v for k, v in body.items() if v is not None})


@mig.post("/projects/{name}/run")
def mig_run(name: str, body: RunRequest):
    return _call(migration.start_run, name, body.what, body.recreate, body.ai, body.only, body.steps, body.password)


class LoadChanges(BaseModel):
    changes: dict[str, dict[str, str]]


@mig.get("/projects/{name}/load-behavior")
def mig_load_behavior(name: str, refresh: bool = False):
    return _call(migration.load_behavior, name, refresh)


@mig.put("/projects/{name}/load-behavior")
def mig_load_behavior_save(name: str, body: LoadChanges):
    return _call(migration.load_behavior_save, name, body.changes)


class ScheduleBody(BaseModel):
    cron: str = ""
    timezone: str = ""
    enabled: bool = False
    allow_prod: bool = False


class PausedBody(BaseModel):
    paused: bool


@mig.get("/projects/{name}/schedule")
def mig_schedule(name: str):
    return _call(migration.schedule_status, name)


@mig.put("/projects/{name}/schedule")
def mig_schedule_save(name: str, body: ScheduleBody):
    return _call(migration.schedule_save, name, body.cron, body.timezone, body.enabled, body.allow_prod)


@mig.put("/projects/{name}/schedule/paused")
def mig_schedule_paused(name: str, body: PausedBody):
    return _call(migration.schedule_pause, name, body.paused)


@mig.post("/projects/{name}/schedule/run-now")
def mig_schedule_run_now(name: str):
    return _call(migration.schedule_run_now, name)


@mig.get("/projects/{name}/mapping")
def mig_mapping(name: str):
    return _call(migration.saved_mapping, name)


@mig.post("/projects/{name}/mapping/propose")
def mig_propose(name: str, propose: bool = True):
    return _call(migration.propose_mapping, name, propose)


class ColumnsBody(BaseModel):
    source: str
    columns: dict[str, str]


class ModeBody(BaseModel):
    mode: str


class PasswordBody(BaseModel):
    password: str = ""


@mig.get("/projects/{name}/mapping/info")
def mig_map_info(name: str):
    return _call(migration.map_info, name)


@mig.put("/projects/{name}/mapping/columns")
def mig_columns(name: str, body: ColumnsBody):
    return _call(migration.save_columns, name, body.source, body.columns)


@mig.put("/projects/{name}/load-mode")
def mig_load_mode(name: str, body: ModeBody):
    return _call(migration.set_load_mode, name, body.mode)


@mig.put("/projects/{name}/mapping")
def mig_save_mapping(name: str, body: MapRows):
    return _call(migration.save_mapping, name, body.rows)


@mig.post("/projects/{name}/preflight")
def mig_preflight(name: str, body: PasswordBody | None = None):
    return _call(migration.preflight, name, body.password if body else "")


@mig.post("/projects/{name}/test-connection")
def mig_test_connection(name: str, body: PasswordBody | None = None):
    return _call(migration.test_connection, name, body.password if body else "")


@mig.post("/projects/{name}/test-source-connection")
def mig_test_source_connection(name: str, body: PasswordBody | None = None):
    return _call(migration.test_source_connection, name, body.password if body else "")


@mig.get("/projects/{name}/copy-results")
def mig_copy_results(name: str):
    return {"tables": _call(migration.copy_results, name), "failed": _call(migration.failed_targets, name)}


# ----------------------------------------------------------------- the code files, fixing the code, sharing the zip

class Selection(BaseModel):
    process: list[str]


class FileText(BaseModel):
    text: str


class Replace(BaseModel):
    find: str
    replace: str = ""
    match_case: bool = False
    only_failed: bool = False
    apply: bool = False


class AskAi(BaseModel):
    current: str
    details: str = ""


class Recipients(BaseModel):
    to: list[str] = []
    cc: list[str] = []
    link: str = ""


@mig.get("/projects/{name}/code")
def code_overview(name: str):
    return _call(fixing.code_overview, name)


@mig.put("/projects/{name}/code/selection")
def code_selection(name: str, body: Selection):
    return _call(fixing.set_selection, name, body.process)


@mig.get("/projects/{name}/code/file")
def code_file(name: str, path: str):
    return _call(fixing.read_file, name, path)


@mig.post("/projects/{name}/code/files")
async def code_add(name: str, files: list[UploadFile] = File(...)):
    uploads = []
    for f in files:
        data = await f.read(MAX_ZIP + 1)
        if len(data) > MAX_ZIP:
            raise HTTPException(413, f"{f.filename} is larger than 200 MB.")
        uploads.append((f.filename or "file", data))
    return _call(fixing.add_files, name, uploads)


@mig.get("/projects/{name}/fix")
def fix_list(name: str):
    return _call(fixing.fix_files, name)


@mig.get("/projects/{name}/fix/file")
def fix_get(name: str, path: str):
    return _call(fixing.fix_file, name, path)


@mig.put("/projects/{name}/fix/file")
def fix_save(name: str, path: str, body: FileText):
    return _call(fixing.save_fix, name, path, body.text)


@mig.delete("/projects/{name}/fix/file")
def fix_remove(name: str, path: str):
    return _call(fixing.remove_fix, name, path)


@mig.post("/projects/{name}/fix/replace")
def fix_replace(name: str, body: Replace):
    return _call(fixing.replace_in_files, name, body.find, body.replace, body.match_case, body.only_failed, body.apply)


@mig.get("/projects/{name}/fix/ai")
def ai_status(name: str):
    return _call(fixing.ai_status, name)



# ----------------------------------------------------------------- the AI helper

class AiConn(BaseModel):
    via: str | None = None
    endpoint: str | None = None
    speed: str | None = None


class AiKeyBody(BaseModel):
    via: str
    value: str = ""
    use: bool = False


class AiBatch(BaseModel):
    scope: str = "fix"
    details: str = ""


class AiSave(BaseModel):
    files: list[str] = []


class AiQuestion(BaseModel):
    question: str
    file: str = ""


class AiProblem(BaseModel):
    page: str
    problems: list[str] = []
    targets: list[str] = []
    details: str = ""


class AiApply(BaseModel):
    page: str
    picked: list[int] = []


@mig.get("/projects/{name}/ai")
def ai_connection(name: str):
    return _call(ai_assist.connection, name)


@mig.put("/projects/{name}/ai")
def ai_connection_set(name: str, body: AiConn):
    return _call(ai_assist.set_connection, name, body.via, body.endpoint, body.speed)


@mig.get("/projects/{name}/ai/models")
def ai_models(name: str):
    return _call(ai_assist.find_models, name)


@mig.get("/projects/{name}/ai/claude-code")
def ai_claude_code(name: str, test: bool = False):
    return _call(ai_assist.claude_code_status, name, test)


@mig.post("/projects/{name}/ai/claude-code/sign-in")
def ai_claude_code_sign_in(name: str):
    return _call(ai_assist.claude_code_sign_in, name)


@mig.post("/projects/{name}/ai/key")
def ai_key(name: str, body: AiKeyBody):
    return _call(ai_assist.api_key, name, body.via, body.value, body.use)


@mig.get("/projects/{name}/ai/scopes")
def ai_scopes(name: str):
    return _call(ai_assist.scope_counts, name)


@mig.post("/projects/{name}/ai/batch")
def ai_batch_start(name: str, body: AiBatch):
    return _call(ai_assist.batch_start, name, body.scope, body.details)


@mig.get("/projects/{name}/ai/batch")
def ai_batch_status(name: str):
    return _call(ai_assist.batch_status, name)


@mig.post("/projects/{name}/ai/batch/cancel")
def ai_batch_cancel(name: str):
    return _call(ai_assist.batch_cancel, name)


@mig.post("/projects/{name}/ai/batch/save")
def ai_batch_save(name: str, body: AiSave):
    return _call(ai_assist.batch_save, name, body.files)


@mig.delete("/projects/{name}/ai/batch")
def ai_batch_discard(name: str):
    _call(ai_assist.batch_discard, name)
    return {"ok": True}


@mig.post("/projects/{name}/ai/question")
def ai_question(name: str, body: AiQuestion):
    return _call(ai_assist.ask_question, name, body.question, body.file)


@mig.get("/projects/{name}/ai/question")
def ai_question_state(name: str):
    return _call(ai_assist.question_state, name)


@mig.delete("/projects/{name}/ai/question")
def ai_question_clear(name: str):
    _call(ai_assist.clear_questions, name)
    return {"ok": True}


@mig.post("/projects/{name}/ai/question/{item}/use")
def ai_question_use(name: str, item: str):
    return _call(ai_assist.use_answer, name, item)


@mig.post("/projects/{name}/ai/cancel/{key}")
def ai_cancel(name: str, key: str):
    _call(ai_assist.cancel_job, name, key)
    return {"ok": True}


@mig.post("/projects/{name}/ai/problem")
def ai_problem(name: str, body: AiProblem):
    return _call(ai_assist.ask_problem, name, body.page, body.problems, body.targets, body.details)


@mig.get("/projects/{name}/ai/problem/{page}")
def ai_problem_state(name: str, page: str):
    return _call(ai_assist.problem_state, name, page)


@mig.post("/projects/{name}/ai/problem/apply")
def ai_problem_apply(name: str, body: AiApply):
    return _call(ai_assist.apply_problem, name, body.page, body.picked)


# ----------------------------------------------------------------- the supply chain view (any project)

class ScmArea(BaseModel):
    obj: str
    area: str


class ScmText(BaseModel):
    text: str = ""
    target_schema: str = ""
    entity: str = ""
    table: str = ""
    rows: list[dict] = []
    server: str = ""
    database: str = ""
    folder: str = ""
    home: str = ""
















































@mig.post("/projects/{name}/fix/ai/allow")
def ai_allow(name: str):
    return _call(fixing.ai_allow, name)


@mig.post("/projects/{name}/fix/ai/ask")
def ai_ask(name: str, path: str, body: AskAi):
    return _call(fixing.ai_ask, name, path, body.current, body.details)


@mig.get("/projects/{name}/fix/ai/result")
def ai_result(name: str, path: str):
    return _call(fixing.ai_result, name, path)


@mig.delete("/projects/{name}/fix/ai/result")
def ai_discard(name: str, path: str):
    fixing.ai_discard(name, path)
    return {"ok": True}


@mig.get("/projects/{name}/share")
def share_info(name: str, link: str = ""):
    return _call(share.info, name, link)


@mig.put("/projects/{name}/share")
def share_save(name: str, body: Recipients):
    return _call(share.save_recipients, name, body.to, body.cc)


@mig.post("/projects/{name}/share/mail")
def share_mail(name: str, body: Recipients):
    return _call(share.open_mail, name, body.to, body.cc, body.link)


@mig.post("/projects/{name}/share/show")
def share_show(name: str):
    return _call(share.show_in_folder, name)


@mig.post("/projects/{name}/share/onedrive")
def share_onedrive(name: str):
    return _call(share.copy_to_onedrive, name)


# ----------------------------------------------------------------- the Settings step (all of its fields)

class FullSettings(BaseModel):
    values: dict
    check_target: bool = False
    create_catalog: bool = False


class SignIn(BaseModel):
    host: str
    profile: str


class SourceDb(BaseModel):
    settings: dict
    password: str = ""


class LocalTest(BaseModel):
    local: dict
    password: str = ""


class FilesRoot(BaseModel):
    files_root: str


@mig.get("/projects/{name}/settings/full")
def set_full(name: str):
    return _call(settings_svc.get, name)


@mig.put("/projects/{name}/settings/full")
def set_full_save(name: str, body: FullSettings):
    return _call(settings_svc.save, name, body.values, body.check_target, body.create_catalog)


@mig.get("/projects/{name}/workspace/{profile}")
def set_workspace(name: str, profile: str):
    return _call(settings_svc.workspace, name, profile)


@mig.post("/projects/{name}/sign-in")
def set_sign_in(name: str, body: SignIn):
    return _call(settings_svc.sign_in, name, body.host, body.profile)


@mig.post("/projects/{name}/source-db")
def set_sdb_create(name: str, body: SourceDb):
    return _call(settings_svc.source_db_create, name, body.settings, body.password)


@mig.post("/projects/{name}/source-db/test")
def set_sdb_test(name: str):
    return _call(settings_svc.source_db_test, name)


@mig.delete("/projects/{name}/source-db")
def set_sdb_remove(name: str):
    return _call(settings_svc.source_db_remove, name)


@mig.post("/projects/{name}/test-local")
def set_test_local(name: str, body: LocalTest):
    return _call(settings_svc.test_local, name, body.local, body.password)


@mig.post("/projects/{name}/check-volume")
def set_check_volume(name: str, body: FilesRoot):
    return _call(settings_svc.check_volume, name, body.files_root)


@mig.post("/projects/{name}/check-files")
def set_check_files(name: str, body: FilesRoot):
    return _call(settings_svc.check_files, name, body.files_root)


# ----------------------------------------------------------------- the Code step: the database part

class LiveRead(BaseModel):
    server: str
    database: str
    kind: str = "sqlserver"
    login: str = "windows"
    user: str = ""
    password: str = ""
    trust: bool = False
    with_code: bool = False


class CodeSource(BaseModel):
    source: str


@mig.get("/projects/{name}/database")
def db_info(name: str):
    return _call(codedb.info, name)


@mig.post("/projects/{name}/database/read")
def db_read(name: str, body: LiveRead):
    return _call(codedb.read_live, name, body.model_dump())


@mig.get("/projects/{name}/database/dba-query")
def db_dba_query(name: str, db: str = "sqlserver"):
    fname, text = _call(codedb.dba_script, name, db)
    return PlainTextResponse(text, headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@mig.post("/projects/{name}/database/dba-import")
async def db_dba_import(name: str, db: str = "sqlserver", file: UploadFile = File(...)):
    data = await file.read(50 * 1024 * 1024)
    return _call(codedb.import_csv, name, db, file.filename or "inventory.csv", data)


@mig.put("/projects/{name}/database/code-source")
def db_code_source(name: str, body: CodeSource):
    return _call(codedb.set_code_source, name, body.source)


@mig.get("/projects/{name}/database/script")
def db_script(name: str, file: str, download: bool = False):
    fname, text = _call(codedb.script_text, name, file)
    headers = {"Content-Disposition": f'attachment; filename="{fname}"'} if download else {}
    return PlainTextResponse(text, headers=headers)


@mig.post("/projects/{name}/database/scripts")
def db_rebuild(name: str):
    return _call(codedb.rebuild_scripts, name)


@mig.post("/projects/{name}/database/use-tables")
def db_use_tables(name: str):
    return _call(codedb.use_tables_for_copy, name)


@mig.get("/projects/{name}/code-overview-file")
def db_overview_file(name: str):
    path = _call(codedb.overview_file, name)
    return FileResponse(path, media_type="text/html", filename=path.name)


# ----------------------------------------------------------------- the Report step

@mig.get("/projects/{name}/report-data")
def rep_data(name: str):
    return _call(reporting.get, name)


@mig.get("/projects/{name}/report-data/compare")
def rep_compare(name: str, file: str):
    return _call(reporting.compare, name, file)


@mig.get("/projects/{name}/report-data/dummy")
def rep_dummy(name: str, table: str):
    return _call(reporting.dummy_table, name, table)


@mig.get("/projects/{name}/report-data/dummy-sql")
def rep_dummy_sql(name: str):
    path = _call(reporting.dummy_sql, name)
    return FileResponse(path, media_type="text/plain", filename=f"{name}-dummy_data.sql")


@mig.get("/projects/{name}/report-data/overview-html")
def rep_overview_html(name: str):
    path = _call(reporting.overview_html, name)
    return FileResponse(path, media_type="text/html", filename=path.name)


@mig.get("/projects/{name}/report-data/phase-report")
def rep_phase_report(name: str, phase: str):
    path = _call(reporting.phase_report, name, phase)
    return FileResponse(path, media_type="text/html", filename=f"{name}-{phase}-report.html")


@mig.post("/projects/{name}/report-data/review-zip")
def rep_review_zip(name: str):
    path = _call(reporting.build_review_zip, name)
    return {"name": path.name}


@mig.get("/projects/{name}/report-data/review-zip")
def rep_review_zip_get(name: str):
    status = _call(assessment.package_path, name)
    return FileResponse(status, media_type="application/zip", filename=status.name)


@mig.post("/projects/{name}/report-data/complete-zip")
def rep_complete_zip(name: str):
    path = _call(reporting.build_complete_zip, name)
    return {"name": path.name}


@mig.get("/projects/{name}/report-data/complete-zip")
def rep_complete_zip_get(name: str):
    path = _call(reporting.complete_zip_path, name)
    return FileResponse(path, media_type="application/zip", filename=path.name)


@mig.post("/projects/{name}/report-data/signoff")
def rep_signoff(name: str):
    path = _call(reporting.build_signoff, name)
    return {"name": path.name}


@mig.get("/projects/{name}/report-data/signoff")
def rep_signoff_get(name: str):
    path = _call(reporting.signoff_path, name)
    return FileResponse(path, media_type="application/zip", filename=path.name)


router.include_router(mig)
