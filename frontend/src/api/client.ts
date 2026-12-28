// The only file that knows the server's addresses. Screens call these functions and never use fetch themselves, so a
// different backend address, an auth change or a mock for tests is a change here and nowhere else.

const BASE = "/api/v1";

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

// A dropped connection (the server stopped or restarted) would otherwise show the browser's bare "Failed to fetch".
async function send(url: string, init?: RequestInit): Promise<Response> {
  try {
    return await fetch(url, init);
  } catch {
    throw new ApiError("The connection to the app was lost. Start it again, then repeat what you were doing. A run that was in progress has to be started again.", 0);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await send(BASE + path, { credentials: "same-origin", ...init });
  if (res.redirected && new URL(res.url).pathname.startsWith("/login")) {
    window.location.href = res.url; // the session ended: sign in again
    throw new ApiError("Sign in first.", 401);
  }
  if (!res.ok) {
    let message = res.statusText;
    try {
      const body = await res.json();
      message = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* not JSON */
    }
    throw new ApiError(message, res.status);
  }
  return (await res.json()) as T;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

// ------------------------------------------------------------------ types (the contract with the server)

export type Me = { person: string; modules: string[]; admin: boolean; superadmin: boolean };
export type Source = { key: string; label: string };
export type ProjectRow = { name: string; source: string; phase: string; saved_only: boolean; status: string };
export type Step = { name: string; label: string; state: string; summary: string; error: string };
export type RunStatus = { state: string; started?: string; finished?: string; steps: Step[]; log?: string };
export type ProjectSummary = {
  name: string;
  source: string;
  phase: string;
  code_files: number;
  status: RunStatus | null;
  report: boolean;
  package: boolean;
};
export type CodeInfo = {
  code_id: string;
  name: string;
  files: number;
  sql_files: number;
  source: string;
  confidence: string;
  reason: string;
  suggested_name: string;
  databases: { name: string; files: number }[];
};
export type SystemItem = { key: string; name: string; ok: boolean; detail: string; fix: string; version?: string; group?: string };
export type SystemState = { app: boolean; ready: boolean; checked: boolean; installing: string; items: SystemItem[] };
export type FolderResult = { kind: "project"; project: ProjectSummary } | { kind: "code"; code: CodeInfo };
export type Area = { area: string; title: string; icon: string; wave: number; objects: number; tables: number; code: number; hours: number | null };
export type SupplyChain = { summary: Record<string, unknown> & { objects: number; supply_chain_objects: number; tables: number }; areas: Area[]; waves: { wave: number; title: string; objects: number; examples: string[] }[] };

// ------------------------------------------------------------------ calls

export const api = {
  me: () => request<Me>("/me"),
  sources: () => request<Source[]>("/assessment/sources"),
  projects: () => request<ProjectRow[]>("/assessment/projects"),
  project: (name: string) => request<ProjectSummary>(`/assessment/projects/${encodeURIComponent(name)}`),
  codeFromZip: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<CodeInfo>("/assessment/code/zip", { method: "POST", body: form });
  },
  codeFromGit: (url: string, branch: string, token: string) => request<CodeInfo>("/assessment/code/git", json({ url, branch, token })),
  pickFolder: (path: string) => request<{ path: string; note: string }>("/assessment/code/pick-folder", json({ path })),
  volumeInfo: () => request<{ volume: string; folders: string[]; note?: string }>("/assessment/code/volume"),
  openVolumeFolder: (path: string) => request<CodeInfo>("/assessment/code/volume", json({ path })),
  openFolder: (path: string) => request<FolderResult>("/assessment/code/folder", json({ path })),
  blankProject: (name: string, source: string, goal: string) => request<ProjectSummary>("/assessment/projects/blank", json({ name, source, goal })),
  system: () => request<SystemState>("/system"),
  systemCheck: () => request<SystemState>("/system/check", { method: "POST" }),
  systemInstall: () => request<SystemState>("/system/install", { method: "POST" }),
  createProject: (code_id: string, name: string, source: string) => request<ProjectSummary>("/assessment/projects", json({ code_id, name, source })),
  run: (name: string) => request<RunStatus>(`/assessment/projects/${encodeURIComponent(name)}/run`, { method: "POST" }),
  status: (name: string) => request<RunStatus>(`/assessment/projects/${encodeURIComponent(name)}/status`),
  supplyChain: (name: string) => request<SupplyChain>(`/assessment/projects/${encodeURIComponent(name)}/supply-chain`),
  reportUrl: (name: string) => `${BASE}/assessment/projects/${encodeURIComponent(name)}/report`,
  packageUrl: (name: string) => `${BASE}/assessment/projects/${encodeURIComponent(name)}/package`,
};

// ------------------------------------------------------------------ sign-in, home and admin (the suite's own endpoints)

async function raw<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await send(url, {
    method,
    credentials: "same-origin",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(typeof data.detail === "string" ? data.detail : "Something went wrong", res.status);
  return data as T;
}

export type AuthState = {
  mode: string;
  has_admin: boolean;
  named_admins: boolean;
  person: string;
  confirmed_email: string;
  admin: boolean;
  superadmin: boolean;
  min_password: number;
};
export type AdminUser = { modules: string[]; admin: boolean; disabled: boolean; superadmin: boolean; limited: boolean; from_installer?: boolean };
export type AdminData = {
  users: Record<string, AdminUser>;
  modules: string[];
  labels: Record<string, string>;
  offered: string[];
  default: string[];
  mode: string;
  me: string;
  can_manage_admins: boolean;
};
export type AdminSettings = {
  modules: string[];
  all_modules: string[];
  labels: Record<string, string>;
  genie_space_id: string;
  installation: Record<string, string>;
};

export const suite = {
  authState: () => raw<AuthState>("GET", "/api/auth/state"),
  login: (email: string, password: string) => raw("POST", "/api/auth/login", { email, password }),
  signup: (email: string, password: string) => raw("POST", "/api/auth/signup", { email, password }),
  reset: (email: string, password: string) => raw("POST", "/api/auth/reset", { email, password }),
  setup: (email: string, password: string) => raw("POST", "/api/auth/setup", { email, password }),
  logout: () => raw("POST", "/api/auth/logout"),
  admin: {
    users: () => raw<AdminData>("GET", "/api/admin/users"),
    save: (body: { email: string; password?: string | null; modules?: string[]; admin?: boolean; disabled?: boolean }) => raw("POST", "/api/admin/users", body),
    remove: (email: string) => raw("DELETE", `/api/admin/users/${encodeURIComponent(email)}`),
    setDefault: (modules: string[]) => raw("PUT", "/api/admin/default", { modules }),
    settings: () => raw<AdminSettings>("GET", "/api/admin/settings"),
    saveSettings: (body: { modules: string[]; genie_space_id: string }) => raw("PUT", "/api/admin/settings", body),
  },
};


// ------------------------------------------------------------------ code migration and data migration

export type Overview = {
  name: string;
  target_label?: string;
  source: string;
  phase: "assessment" | "code-migration" | "data-migration" | string;
  converted: boolean;
  analyzed: boolean;
  deployed: boolean;
  deploy: Record<string, number>;
  load: { executed: boolean; summary: Record<string, number> };
  reconcile: Record<string, number>;
  running: boolean;
  status: RunStatus | null;
  report: boolean;
  reconvert: boolean;
  package: boolean;
  mapped: number;
  target: string;
  source_label: string;
  from_package: boolean;
  has_code: boolean;
  has_results: boolean;
  ai_enabled: boolean;
  auto_converter: boolean;
  code_from_database: boolean;
};
export type MigSettings = {
  catalog: string;
  schema: string;
  schema_map: Record<string, string>;
  warehouse_id: string;
  host: string;
  ai: boolean;
  data_method: string;
  source_catalog: string;
  files_root: string;
  file_format: string;
  load_mode: string;
  in_app: boolean;
  options: { data_methods: string[]; file_formats: string[]; load_modes: string[] };
};
export type MapRow = { copy: boolean; source: string; target: string; filter: string; key?: string; since?: string; exists?: boolean };
export type ColumnCheck = { source: string; target: string; status: string; detail?: string; pairs?: Record<string, string>; target_columns?: string[]; source_columns?: string[]; target_without_source?: string[]; source_not_copied?: string[] };
export type MapInfo = { password_label?: string; target?: string; target_label?: string; data_method: string; source_catalog: string; target_schema: string; catalog: string; load_mode: string; rows_per_minute: number; needs_password: boolean; local_user: string; local_server: string; filters: boolean };
export type Preflight = {
  source_ok: boolean;
  source_message: string;
  missing_targets: string[];
  ready: boolean;
  total_rows: number;
  minutes: number;
  tables: { source: string; target: string; target_exists: boolean; filter: string; rows: number | null; size_mb: number | null; minutes: number | null }[];
};
export type CopyResult = { source: string; target: string; status: string; rows: number | null; error: string };

export type DbTypeInfo = { label: string; port: number; catalog_label: string; catalog_option: boolean; extra: { key: string; label: string }[] };
export type Profile = { name: string; host: string; valid: boolean | null };
export type Workspace = { profile: string; host: string; user: string; warehouses: { id: string; name: string; state: string }[]; catalogs: { name: string; type: string }[] };
export type FullSettings = {
  phase: string;
  phases: Record<string, string>;
  in_app: boolean;
  laptop_only: string;
  app_profile: string;
  source: string;
  source_label: string;
  target: string;
  targets: { key: string; label: string; status: string; note: string }[];
  connection: Record<string, string>;
  source_connection: Record<string, string>;
  live_sources: string[];
  connection_fields: Record<string, { key: string; label: string; required: boolean; hint?: string; choices?: string[][] }[]>;
  connection_secret: Record<string, string>;
  sources: { key: string; label: string; dialect: string }[];
  converters: Record<string, string[]>;
  converter_summary: string;
  transpiler: string;
  scope: string;
  schema_map: { source_schema: string; target: string }[];
  databricks: { profile: string; host: string; warehouse_id: string; catalog: string; schema: string };
  profiles: Profile[];
  data: { method: string; source_catalog: string; files_root: string; file_format: string; mode: string; local: Record<string, any> };
  source_db: Record<string, any>;
  db_types: Record<string, DbTypeInfo>;
  default_db_type: string;
  not_supported_hint: string;
  autofix: { ai: boolean; assist: boolean; model: string };
  hours_per_issue: number;
};

export type DbInfo = {
  title: string;
  intro: string;
  from_db: boolean;
  has_code_files: boolean;
  open: boolean;
  read_code_default: boolean;
  assess_together: boolean;
  in_app: boolean;
  laptop_only: string;
  live_types: string[];
  dba_types: string[];
  default_dba_type: string;
  phase: string;
  source_label: string;
  inventory: { summary: { tables: number; columns: number; rows: number; size_mb: number }; read_from: string; imported_at: string; tables: { table: string; rows: number; size_mb: number; columns: number }[] } | null;
  dbcode: { counts: Record<string, number>; read_from: string; read_at: string; encrypted: string[]; unreadable: string[] } | null;
  compare: { same: string[]; different: string[]; only_in_database: string[]; only_in_files: string[] } | null;
  code_source: "files" | "database";
  scripts: { error?: string; tables?: number; files?: string[]; skipped?: number; unknown_types?: Record<string, string[]> } | null;
  dependencies: { name: string; kind: string; how: string; packages: string; found: boolean | null }[];
};

export type ReportData = {
  phase: string;
  has_state: boolean;
  scope: string;
  in_app: boolean;
  name: string;
  overview: { files: number; lines: number; tables: number; procedures: number; views: number; functions: number; schemas?: string[]; headline?: string } | null;
  fit: { verdict: string; headline: string; advice: string[]; counts: Record<string, number>; labels: Record<string, string>; app_evidence: string[]; warehouse_evidence: string[]; objects: { file: string; type: string; category: string; recommendation: string; why: string }[] } | null;
  analyze: { programs: number; hours: number } | null;
  convert: { summary: Record<string, number>; files: { file: string; status: string; label: string; manual: boolean; fixed: number; errors: number; warnings: number }[]; items: { file: string; line: number; severity: string; what: string }[] } | null;
  deploy: { summary: Record<string, any>; files: { file: string; ok: boolean; passed: number; statements: number; notes: string }[]; errors: { file: string; statement: number; error: string }[]; auto_fixed: { schema_map?: Record<string, string>; scripts_rebuilt?: Record<string, number>; target?: string; renamed?: Record<string, number> } | null } | null;
  load: { tables: { source: string; target: string; status: string; rows: number | null; error: string }[] } | null;
  reconcile: { summary: { matched: number; tables: number }; quick: boolean; counts: { source_tables: number; databricks_tables: number; source_rows: number; databricks_rows: number; rows: { table: string; source: number; databricks: number; difference: number; result: string }[] } | null; rows: { table: string; result: string; details: string }[] } | null;
  dummy: { rows: number; origin: string; tables: string[]; sql: boolean } | null;
  report_html: boolean;
  overview_file: boolean;
  reports: { phase: string; title: string }[];
  complete_zip: { name: string; mb: number; made: string } | null;
};
export type Compare = { file: string; status: string; findings: { line: number; severity: string; message: string }[]; original: string | null; original_note: string; original_kind: string; converted: string | null; converted_kind: string; converted_note: string };

const mig = (name: string) => `/migration/projects/${encodeURIComponent(name)}`;
const put = (body: unknown): RequestInit => ({ method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });


export type AiConn = { allowed: boolean; ready: boolean; how: string; via: string; vias: { key: string; label: string }[]; endpoint: string; speed: "fast" | "thorough"; profile: string; app: boolean; keys: Record<string, { name: string; help: string; prefix: string; env: string; set: boolean }>; laptop_only_note: string };
export type AiBatch =
  | { state: "none" }
  | { state: "running"; total: number; done: number; seconds: number }
  | { state: "done"; error: string; total: number; reviewed: number; seconds: number; changed: { file: string; status: string; seconds: number; notes: string; diff: string }[]; same: string[]; failed: { file: string; notes: string }[] };
export type AiQuestion = { running: boolean; seconds: number; items: { id: string; q: string; file: string; answer: string; status: string; seconds: number; diff: string; can_use: boolean }[] };
export type AiProblem = { state: "none" | "running" | "ok" | "failed" | "signin"; seconds?: number; notes?: string; actions?: { type: string; text: string; why?: string }[] };

export type LoadRow = {
  file: string; pattern: string; detected: string; confirmed?: boolean; evidence: string[]; key: string; window_days: number | null;
  reads: string[]; writes: string[]; sources: string[]; scheduled_in_code: boolean;
};
export type LoadBehavior = { files: LoadRow[]; counts: Record<string, number>; patterns: Record<string, string>; schedule_in_code: string[]; note: string };

export type ScheduleRun = { run_id: number; started: number | null; state: string; result: string; url: string };
export type ScheduleInfo = {
  scheduled: boolean; job_id?: number; url?: string; cron?: string; timezone?: string; paused?: boolean; tasks?: number;
  runs: ScheduleRun[]; runs_error?: string; presets: { key: string; cron: string; label: string }[]; default_cron: string; default_timezone: string;
};

export const migration = {
  loadBehavior: (name: string, refresh = false) => request<LoadBehavior>(`${mig(name)}/load-behavior${refresh ? "?refresh=true" : ""}`),
  saveLoadBehavior: (name: string, changes: Record<string, { pattern: string; key: string }>) => request<LoadBehavior>(`${mig(name)}/load-behavior`, put({ changes })),
  schedule: (name: string) => request<ScheduleInfo>(`${mig(name)}/schedule`),
  saveSchedule: (name: string, body: { cron: string; timezone: string; enabled: boolean; allow_prod?: boolean }) => request<ScheduleInfo>(`${mig(name)}/schedule`, put(body)),
  setSchedulePaused: (name: string, paused: boolean) => request<ScheduleInfo>(`${mig(name)}/schedule/paused`, put({ paused })),
  runScheduleNow: (name: string) => request<{ run_id?: number; url?: string }>(`${mig(name)}/schedule/run-now`, json({})),
  openZip: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<Overview>("/migration/open-zip", { method: "POST", body: form });
  },
  overview: (name: string) => request<Overview>(mig(name)),
  setPhase: (name: string, phase: string) => request<Overview>(`${mig(name)}/phase`, put({ phase })),
  settings: (name: string) => request<MigSettings>(`${mig(name)}/settings`),
  reportData: (name: string) => request<ReportData>(`${mig(name)}/report-data`),
  compare: (name: string, file: string) => request<Compare>(`${mig(name)}/report-data/compare?file=${encodeURIComponent(file)}`),
  dummyTable: (name: string, table: string) => request<{ columns: string[]; rows: string[][]; total: number }>(`${mig(name)}/report-data/dummy?table=${encodeURIComponent(table)}`),
  rep: (name: string, what: string) => `${BASE}${mig(name)}/report-data/${what}`,
  repPost: (name: string, what: string) => request<{ name: string }>(`${mig(name)}/report-data/${what}`, { method: "POST" }),
  dbInfo: (name: string) => request<DbInfo>(`${mig(name)}/database`),
  dbRead: (name: string, body: Record<string, unknown>) => request<DbInfo>(`${mig(name)}/database/read`, json(body)),
  dbQueryUrl: (name: string, db: string) => `${BASE}${mig(name)}/database/dba-query?db=${encodeURIComponent(db)}`,
  dbImport: (name: string, db: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<DbInfo>(`${mig(name)}/database/dba-import?db=${encodeURIComponent(db)}`, { method: "POST", body: form });
  },
  dbCodeSource: (name: string, source: string) => request<DbInfo>(`${mig(name)}/database/code-source`, put({ source })),
  /** The text of one of the database scripts (for the preview); the screens never call fetch themselves. */
  dbScript: async (name: string, file: string): Promise<string> => (await send(`${BASE}${mig(name)}/database/script?file=${encodeURIComponent(file)}`, { credentials: "same-origin" })).text(),
  dbScriptUrl: (name: string, file: string, download = false) => `${BASE}${mig(name)}/database/script?file=${encodeURIComponent(file)}${download ? "&download=true" : ""}`,
  dbScripts: (name: string) => request<DbInfo>(`${mig(name)}/database/scripts`, { method: "POST" }),
  dbUseTables: (name: string) => request<{ message: string }>(`${mig(name)}/database/use-tables`, { method: "POST" }),
  overviewFileUrl: (name: string) => `${BASE}${mig(name)}/code-overview-file`,
  fullSettings: (name: string) => request<FullSettings>(`${mig(name)}/settings/full`),
  testSourceConnection: (name: string, password = "") => request<{ ok: boolean; message: string }>(`${mig(name)}/test-source-connection`, json({ password })),
  testConnection: (name: string, password = "") => request<{ ok: boolean; message: string }>(`${mig(name)}/test-connection`, json({ password })),
  saveFull: (name: string, values: Record<string, unknown>, check_target = false, create_catalog = false) => request<FullSettings>(`${mig(name)}/settings/full`, put({ values, check_target, create_catalog })),
  workspace: (name: string, profile: string) => request<Workspace>(`${mig(name)}/workspace/${encodeURIComponent(profile)}`),
  signIn: (name: string, host: string, profile: string) => request<{ message: string; profiles: Profile[] }>(`${mig(name)}/sign-in`, json({ host, profile })),
  sdbCreate: (name: string, settings: Record<string, unknown>, password: string) => request<{ message: string; settings: FullSettings }>(`${mig(name)}/source-db`, json({ settings, password })),
  sdbTest: (name: string) => request<{ message: string; schemas: string[] }>(`${mig(name)}/source-db/test`, { method: "POST" }),
  sdbRemove: (name: string) => request<{ message: string; settings: FullSettings }>(`${mig(name)}/source-db`, { method: "DELETE" }),
  testLocal: (name: string, local: Record<string, unknown>, password: string) => request<{ ok: boolean; message: string }>(`${mig(name)}/test-local`, json({ local, password })),
  checkVolume: (name: string, files_root: string) => request<{ ok: boolean; message: string }>(`${mig(name)}/check-volume`, json({ files_root })),
  checkFiles: (name: string, files_root: string) => request<{ ok: boolean; message: string }>(`${mig(name)}/check-files`, json({ files_root })),
  saveSettings: (name: string, patch: Partial<Omit<MigSettings, "options" | "in_app" | "host">>) => request<MigSettings>(`${mig(name)}/settings`, put(patch)),
  run: (name: string, what: string, opts: { recreate?: boolean; ai?: boolean; only?: string[]; steps?: string[]; password?: string } = {}) => request<RunStatus>(`${mig(name)}/run`, json({ what, ...opts })),
  mapping: (name: string) => request<MapRow[]>(`${mig(name)}/mapping`),
  propose: (name: string, propose = true) => request<{ rows: MapRow[]; sources: string[]; targets: string[] }>(`${mig(name)}/mapping/propose?propose=${propose}`, { method: "POST" }),
  mapInfo: (name: string) => request<MapInfo>(`${mig(name)}/mapping/info`),
  saveColumns: (name: string, source: string, columns: Record<string, string>) => request<ColumnCheck[]>(`${mig(name)}/mapping/columns`, put({ source, columns })),
  setLoadMode: (name: string, mode: string) => request<MapInfo>(`${mig(name)}/load-mode`, put({ mode })),
  saveMapping: (name: string, rows: MapRow[]) => request<ColumnCheck[]>(`${mig(name)}/mapping`, put({ rows })),
  preflight: (name: string, password = "") => request<Preflight>(`${mig(name)}/preflight`, json({ password })),
  copyResults: (name: string) => request<{ tables: CopyResult[]; failed: string[] }>(`${mig(name)}/copy-results`),
};

export type Rec = Record<string, any>;
// ------------------------------------------------------------------ the code files, fixing the code, sharing the zip

export type CodeFile = { file: string; size_kb: number; process: boolean };
export type CodeOverview = {
  overview: { files: number; lines: number; tables: number; procedures: number; views: number; functions: number; schemas?: string[]; headline?: string; file?: string } | null;
  code: CodeFile[];
  other: { file: string; size_kb: number }[];
};
export type FixRow = { file: string; status: string; open: number; manual: boolean; reviewed?: boolean };
export type FixList = { converted: boolean; files: FixRow[]; failed: string[]; errors?: { error: string; files: number }[] };
export type Finding = { line: number; severity: string; message: string };
export type FixFile = { file: string; status: string; kind: string; original: string; original_note: string; current: string | null; manual: boolean; findings: Finding[] };
export type ReplaceResult = { applied: boolean; files: { file: string; places: number }[]; places: number };
export type AiStatus = { allowed: boolean; ready: boolean; how: string; via: string; via_label: string };
export type AiResult = { state: "none" | "running" | "ok" | "failed"; seconds?: number; notes?: string; sql?: string; diff?: string };
export type ShareInfo = {
  has_zip: boolean; to: string[]; cc: string[]; contents: { item: string; what: string }[]; max_mb: number; laptop: boolean;
  file?: string; size_mb?: number; location?: string; too_big?: boolean; subject?: string; body?: string; onedrive?: boolean;
};

const q = (path: string) => `?path=${encodeURIComponent(path)}`;


export const ai = {
  conn: (name: string) => request<AiConn>(`${mig(name)}/ai`),
  setConn: (name: string, body: { via?: string; endpoint?: string; speed?: string }) => request<AiConn>(`${mig(name)}/ai`, put(body)),
  models: (name: string) => request<{ models: string[] }>(`${mig(name)}/ai/models`),
  claudeCode: (name: string, test = false) => request<{ signed_in: boolean; message: string; tested: { ok: boolean; message: string } | null }>(`${mig(name)}/ai/claude-code${test ? "?test=true" : ""}`),
  signIn: (name: string) => request<{ message: string }>(`${mig(name)}/ai/claude-code/sign-in`, { method: "POST" }),
  key: (name: string, via: string, value: string, use: boolean) => request<{ ok: boolean; message: string }>(`${mig(name)}/ai/key`, json({ via, value, use })),
  allow: (name: string) => request<unknown>(`${mig(name)}/fix/ai/allow`, { method: "POST" }),
  scopes: (name: string) => request<Record<string, number>>(`${mig(name)}/ai/scopes`),
  batchStart: (name: string, scope: string, details: string) => request<AiBatch>(`${mig(name)}/ai/batch`, json({ scope, details })),
  batch: (name: string) => request<AiBatch>(`${mig(name)}/ai/batch`),
  batchCancel: (name: string) => request<AiBatch>(`${mig(name)}/ai/batch/cancel`, { method: "POST" }),
  batchSave: (name: string, files: string[]) => request<{ saved: string[]; message: string }>(`${mig(name)}/ai/batch/save`, json({ files })),
  batchDiscard: (name: string) => request<unknown>(`${mig(name)}/ai/batch`, { method: "DELETE" }),
  ask: (name: string, question: string, file: string) => request<AiQuestion>(`${mig(name)}/ai/question`, json({ question, file })),
  questions: (name: string) => request<AiQuestion>(`${mig(name)}/ai/question`),
  clearQuestions: (name: string) => request<unknown>(`${mig(name)}/ai/question`, { method: "DELETE" }),
  useAnswer: (name: string, id: string) => request<{ message: string }>(`${mig(name)}/ai/question/${id}/use`, { method: "POST" }),
  cancel: (name: string, key: string) => request<unknown>(`${mig(name)}/ai/cancel/${encodeURIComponent(key)}`, { method: "POST" }),
  problem: (name: string, page: string, problems: string[], targets: string[], details: string) => request<AiProblem>(`${mig(name)}/ai/problem`, json({ page, problems, targets, details })),
  problemState: (name: string, page: string) => request<AiProblem>(`${mig(name)}/ai/problem/${encodeURIComponent(page)}`),
  apply: (name: string, page: string, picked: number[]) => request<{ message: string }>(`${mig(name)}/ai/problem/apply`, json({ page, picked })),
};

export const code = {
  overview: (name: string) => request<CodeOverview>(`${mig(name)}/code`),
  select: (name: string, process: string[]) => request<CodeOverview>(`${mig(name)}/code/selection`, put({ process })),
  read: (name: string, path: string) => request<{ file: string; text: string; truncated: string; language: string }>(`${mig(name)}/code/file${q(path)}`),
  add: (name: string, files: File[]) => {
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    return request<CodeOverview>(`${mig(name)}/code/files`, { method: "POST", body: form });
  },
  fixList: (name: string) => request<FixList>(`${mig(name)}/fix`),
  fixFile: (name: string, path: string) => request<FixFile>(`${mig(name)}/fix/file${q(path)}`),
  saveFix: (name: string, path: string, text: string) => request<FixFile>(`${mig(name)}/fix/file${q(path)}`, put({ text })),
  removeFix: (name: string, path: string) => request<FixFile>(`${mig(name)}/fix/file${q(path)}`, { method: "DELETE" }),
  replace: (name: string, body: { find: string; replace: string; match_case: boolean; only_failed: boolean; apply: boolean }) =>
    request<ReplaceResult>(`${mig(name)}/fix/replace`, json(body)),
  aiStatus: (name: string) => request<AiStatus>(`${mig(name)}/fix/ai`),
  aiAllow: (name: string) => request<AiStatus>(`${mig(name)}/fix/ai/allow`, { method: "POST" }),
  aiAsk: (name: string, path: string, current: string, details: string) => request<AiResult>(`${mig(name)}/fix/ai/ask${q(path)}`, json({ current, details })),
  aiResult: (name: string, path: string) => request<AiResult>(`${mig(name)}/fix/ai/result${q(path)}`),
  aiDiscard: (name: string, path: string) => request<{ ok: boolean }>(`${mig(name)}/fix/ai/result${q(path)}`, { method: "DELETE" }),
  share: (name: string, link = "") => request<ShareInfo>(`${mig(name)}/share${link ? `?link=${encodeURIComponent(link)}` : ""}`),
  saveRecipients: (name: string, to: string[], cc: string[]) => request<ShareInfo>(`${mig(name)}/share`, put({ to, cc })),
  openMail: (name: string, to: string[], cc: string[], link: string) => request<{ message: string }>(`${mig(name)}/share/mail`, json({ to, cc, link })),
  showZip: (name: string) => request<{ message: string }>(`${mig(name)}/share/show`, { method: "POST" }),
  toOneDrive: (name: string) => request<{ message: string }>(`${mig(name)}/share/onedrive`, { method: "POST" }),
};
