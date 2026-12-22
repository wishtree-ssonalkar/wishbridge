"""Fix code (later, at Wishtree): the original next to the Databricks version; save hand fixes."""

from __future__ import annotations

import difflib
import re
import threading
import time
from pathlib import Path

import streamlit as st

from wishbridge import hosting

from wishbridge.warehouses.informatica import ai
from wishbridge.warehouses.informatica.convert import original_file
from wishbridge.warehouses.informatica.staging import read_source
from wishbridge.warehouses.informatica.state import load_state
from wishbridge.warehouses.informatica.ui import helpers as h
from wishbridge.warehouses.informatica.ui.common import STATUS_ICON

ss = st.session_state
_JOBS: dict[str, dict] = {}  # Claude requests running in the background: "<project>|<file>" -> job
_BATCHES: dict[str, dict] = {}  # "fix all files" runs: project -> batch (kept until saved or discarded)
_SCOPES = {"file": (), "fix": ("needs-fix",), "fix+review": ("needs-fix", "review"), "ask": ()}


def render(cfg, raw, packages) -> None:
    state = load_state(cfg)
    conv = state.get("convert")
    st.subheader("Fix code (later)" if cfg.phase == "assessment" else "Fix code")
    st.markdown(
        "Some files cannot be converted completely by a tool. This tab is where the team finishes them - "
        "**later, at Wishtree, not at the client**.\n\n"
        "1. Pick a file. Files that need a fix come first; the red and yellow boxes say what to change and on which line.\n"
        "2. The client's **original** code is on the left, the **Databricks version** on the right. Edit the right side.\n"
        "3. Press **Save as manual fix**. Your version is kept in the project's `overrides` folder and used on every "
        "later run, so a new conversion never overwrites it.")
    if cfg.phase == "code-migration" and conv:
        st.caption("Fix what the assessment left open, then go on: the run converts the code again and keeps every "
                   "manual fix.")
        if st.button("Next: settings →", type="primary", key="next-fix"):
            ss[f"fix_done:{ss.project}"] = True
            ss.go_step = "settings"
            st.rerun()
    if cfg.phase == "assessment" and not ss.get("fixing_now"):
        st.info("At the client you don't need this tab: *Run > Assess and save everything* puts the code and the list "
                "of open items in one zip. Open that zip at Wishtree (sidebar > *Open a package*) and fix the code there.")
        if conv and st.button("I want to fix files now"):
            ss.fixing_now = True
            st.rerun()
    elif not conv:
        st.info("Run Convert first.")
    else:
        order = {"needs-fix": 0, "review": 1, "ready": 2}
        files = sorted(conv["files"], key=lambda f: (order.get(f["status"], 3), f["file"]))
        if not files:
            st.info("Nothing to fix: the conversion produced no files.")
            return
        _replace_in_all(cfg, raw, files, state.get("deploy"))
        pick = st.selectbox("File", [f["file"] for f in files],
                            format_func=lambda n: f"{n} — {next(STATUS_ICON.get(f['status'], f['status']) for f in files if f['file'] == n)}")
        f = next(x for x in files if x["file"] == pick)
        todo = [x for x in f["findings"] if not x["fixed"] and x["severity"] != "info"]
        for x in todo:
            (st.error if x["severity"] == "error" else st.warning)(f"Line {x['line']}: {x['message']}")
        left, right = st.columns(2)
        with left:
            st.markdown("**Original**")
            orig = Path(f["input"]) if f["input"] else None
            if f.get("converter") != "database" and (orig is None or not orig.is_file()):
                orig = original_file(cfg, f["file"])  # older runs, or a project opened from a zip elsewhere
            if f.get("converter") == "database":
                st.info("Made from the table definitions read from the database: there is no original file.")
            elif orig is None or not orig.is_file():
                st.warning(f"The original of {f['file']} is not in this project's input folder.")
            else:
                st.caption(str(orig.relative_to(cfg.input_dir)) if orig.is_relative_to(cfg.input_dir) else str(orig))
                st.code(read_source(orig), language="xml" if orig.suffix.lower() in (".dtsx", ".xml", ".dtproj") else "sql",
                        height=420)  # same height as the editor on the right; both scroll
        with right:
            ovr = h.override_path(ss.project, f["file"], raw.get("overrides", "overrides"))
            final = Path(f["final"])
            if not ovr.exists() and not final.exists():
                st.info("The converted file is not on disk (a convert may be running). Run Convert again, then come back.")
            else:
                start = ovr.read_text(encoding="utf-8-sig") if ovr.exists() else final.read_text(encoding="utf-8-sig")
                st.markdown("**Databricks version** " + ("(manual fix)" if ovr.exists() else "(converted — edit to fix)"))
                edited = st.text_area("Databricks SQL", value=start, height=420, label_visibility="collapsed", key=f"edit-{pick}")
                b1, b2 = st.columns(2)
                if b1.button("💾 Save as manual fix", type="primary", disabled=edited == start):
                    ovr.parent.mkdir(parents=True, exist_ok=True)
                    ovr.write_text(edited, encoding="utf-8")
                    st.success("Saved. Run Convert again to apply it, then Deploy to check it on Databricks.")
                if ovr.exists() and b2.button("🗑 Remove manual fix"):
                    ovr.unlink()
                    st.success("Removed. The converted version will be used on the next run.")
                    st.rerun()
        current = ss.get(f"edit-{pick}")
        if current is not None:
            _claude_help(cfg, raw, f, pick, orig, current, todo, ovr)


def _current_text(cfg, raw, f) -> str | None:
    """The Databricks version of a file as it stands: the manual fix if there is one, else the converted file."""
    ovr = h.override_path(ss.project, f["file"], raw.get("overrides", "overrides"))
    for p in (ovr, Path(f["final"])):
        if p.is_file():
            return p.read_text(encoding="utf-8-sig")
    return None


def replace_text(text: str, find: str, new: str, match_case: bool) -> tuple[str, int]:
    """Replace every occurrence of `find` (plain text, not a pattern); returns the new text and how many."""
    return re.subn(re.escape(find), lambda _m: new, text, flags=0 if match_case else re.IGNORECASE)


def _replace_in_all(cfg, raw, files, deploy) -> None:
    """One change for many files: the same wrong schema or name is corrected everywhere, saved as manual fixes."""
    failed = {d["file"] for d in (deploy or {}).get("files", []) if not d["ok"]}
    with st.expander("🔎 Change many files at once (find and replace)", expanded=bool(failed)):
        if failed:
            errors: dict[str, set[str]] = {}
            for d in deploy["files"]:
                for r in d["results"]:
                    if not r["ok"]:
                        errors.setdefault((r.get("error") or "")[:160], set()).add(d["file"])
            st.markdown(f"**{len(failed)} file(s) failed to deploy.** The same error often repeats; fix it once here.")
            st.dataframe([{"error": e, "files": len(fs)} for e, fs in sorted(errors.items(), key=lambda x: -len(x[1]))],
                         hide_index=True, width="stretch")
        st.caption("Type the text to change (for example a schema such as `dw.` and what it should become, such as "
                   "`main.sales.`). You see where it would change before anything is saved. Saved files become "
                   "manual fixes, kept by every later run; then deploy again.")
        a, b = st.columns(2)
        find = a.text_input("Find", key="rep_find")
        new = b.text_input("Replace with", key="rep_new")
        c1, c2 = st.columns(2)
        match_case = c1.checkbox("Match upper/lower case", value=False, key="rep_case")
        scope = c2.radio("In", ["All files", "Only files that failed to deploy"] if failed else ["All files"],
                         horizontal=True, key="rep_scope")
        if not find:
            return
        hits = []
        for f in files:
            if scope != "All files" and f["file"] not in failed:
                continue
            text = _current_text(cfg, raw, f)
            if text is None:
                continue
            after, n = replace_text(text, find, new, match_case)
            if n:
                hits.append((f, after, n))
        if not hits:
            st.info("That text is not in any of these files.")
            return
        st.success(f"Found in **{len(hits)} file(s)**, {sum(n for _, _, n in hits)} place(s).")
        st.dataframe([{"file": f["file"], "places": n} for f, _, n in hits], hide_index=True, width="stretch")
        if st.button(f"💾 Change these {len(hits)} file(s) and save as manual fixes", type="primary", key="rep_save"):
            for f, after, _ in hits:
                ovr = h.override_path(ss.project, f["file"], raw.get("overrides", "overrides"))
                ovr.parent.mkdir(parents=True, exist_ok=True)
                ovr.write_text(after, encoding="utf-8")
                ss.pop(f"edit-{f['file']}", None)
            st.success(f"Saved {len(hits)} manual fixes. Open **Run** and deploy again to check them on Databricks.")


def _save_autofix(raw, **changes) -> None:
    new = dict(raw)
    new["autofix"] = {**(raw.get("autofix") or {}), **changes}
    h.save_raw(ss.project, new)


def _claude_help(cfg, raw, f, pick, orig, current, todo, ovr) -> None:
    """Ask Claude for a corrected version of this file; the person checks it and decides whether to use it."""
    st.divider()
    st.markdown("#### ✨ Ask AI to fix this file")
    flash = ss.pop("claude_flash", None)
    if flash:
        st.success(flash)
    if not cfg.assist_enabled:
        st.caption("Off for this project: Claude only sees a client's code once the client has agreed.")
        agreed = st.checkbox("The client agreed that their code may be sent to Claude (code only, never data)",
                             key="claude-agreed")
        if st.button("Allow Claude for this project", disabled=not agreed, key="claude-allow"):
            _save_autofix(raw, assist=True, via=cfg.assist_via if cfg.assist_via != "auto" else "databricks")
            st.rerun()
        return

    from wishbridge import hosting

    vias = list(ai.VIA)  # the same choices everywhere; Claude Code says when it is not available here
    via = _first_via(cfg.assist_via if cfg.assist_via in vias else "databricks", cfg.assist_endpoint,
                     "claude-via" in st.session_state)
    c1, c2 = st.columns([3, 2])
    chosen = c1.radio("Connect with", vias, index=vias.index(via), format_func=ai.VIA.get, horizontal=True,
                      key="claude-via")
    if chosen != cfg.assist_via:
        _save_autofix(raw, via=chosen)
        st.rerun()
    endpoint = cfg.assist_endpoint
    if chosen == "databricks":
        with c2:
            st.caption("The app's own Databricks identity." if hosting.is_app()
                       else f"Login **{cfg.profile}** - the one this project deploys with.")
            if st.button("🔎 Find AI models", key="claude-find"):
                with st.spinner("Asking the workspace..."):
                    try:
                        ss.claude_endpoints = ai.databricks_claude_endpoints(cfg.profile)
                    except ai.AssistError as e:
                        ss.claude_endpoints = None
                        st.error(str(e))
        found = ss.get("claude_endpoints")
        if found == []:
            st.warning("This workspace serves no chat model. In Databricks open **Serving** and check the foundation "
                       "models (e.g. databricks-claude-sonnet-4, databricks-gpt-oss-120b), or choose another "
                       "connection.")
        options = list(dict.fromkeys((found or []) + ([endpoint] if endpoint else [])))
        if options:
            pick_ep = st.selectbox("Model in the workspace (Claude models first)", options,
                                   index=options.index(endpoint) if endpoint in options else 0, key="claude-endpoint")
            if pick_ep != endpoint:
                _save_autofix(raw, endpoint=pick_ep)
                st.rerun()
    speeds = {"fast": "Fast - Claude Sonnet (usually under a minute)", "thorough": "Most thorough - Claude Opus (slower)"}
    speed = cfg.assist_speed if cfg.assist_speed in speeds else "fast"
    if chosen != "databricks":  # in Databricks the chosen served model decides
        picked = st.radio("Speed", list(speeds), index=list(speeds).index(speed), format_func=speeds.get,
                          horizontal=True, key="claude-speed")
        if picked != speed:
            _save_autofix(raw, speed=picked)
            st.rerun()
    model = "claude-sonnet-5-5" if speed == "fast" else cfg.ai_model
    signed_in = True
    if chosen == "claude-code" and hosting.is_app():
        st.info(f"**{hosting.LAPTOP_ONLY}:** Claude Code is signed in on a person's computer. In the Databricks app "
                "use the **Databricks workspace**'s Claude model (or an API key).")
        signed_in = False
    elif chosen == "claude-code":
        if "claude_code_status" not in ss:
            with st.spinner("Checking Claude Code..."):
                ss.claude_code_status = ai.claude_code_status()
        signed_in, msg = ss.claude_code_status
        if signed_in:
            t1, t2 = st.columns([4, 1])
            tested = ss.get("claude_code_test")
            if tested is None:
                t1.caption(f"✅ {msg} Not tested yet: **Test connection** checks that Claude really answers.")
            elif tested[0]:
                t1.caption(f"✅ {msg} {tested[1]}")
            else:
                t1.error(tested[1])
            if t2.button("🔌 Test connection", key="claude-test", type="primary" if tested is None else "secondary"):
                with st.spinner("Sending a tiny request to Claude (up to 60 s)..."):
                    ss.claude_code_test = ai.test_claude_code(model)
                st.rerun()
            if tested is not None and not tested[0]:
                signed_in = False
                _setup_steps("claude-code", "Claude Code did not answer the test.")
        else:
            _setup_steps("claude-code", msg)
    elif chosen in hosting.AI_KEYS:
        _api_key_box(chosen)
    backend, how = ai.assist_backend(chosen, cfg.profile, endpoint)
    found_none = ss.get("claude_endpoints") == []  # Find Claude models found nothing in this workspace
    if backend is None and chosen in ("databricks", "api") and (
            hosting.is_app() or not (chosen == "databricks" and cfg.profile and not endpoint) or found_none):
        _setup_steps(chosen, f"The AI connection is {how}.")
    elif backend is None and chosen in ("codex", "gemini-cli"):
        _setup_steps(chosen, f"The connection is {how}.")
    if not signed_in:
        backend = None
    st.caption(f"Sends this file's original, the Databricks version above (with your unsaved edits) and the open "
               f"issues - never data. " + (f"Uses {how}." if backend else "The AI is not connected yet - see above."))
    key = f"claude:{pick}"
    scope = st.radio("What do you want the AI to do?", list(_SCOPES), format_func=lambda s: _scope_label(cfg, s, pick),
                     horizontal=True, key="claude-scope")
    if scope == "ask":
        _ask_anything(cfg, raw, f, pick, orig, current, todo, backend, chosen, model, speed, endpoint)
        return
    details = st.text_area("Extra details for the AI (optional)", key=f"claude-notes:{pick}", height=90,
                           placeholder="e.g. a catalog or schema name to use, a call to remove, or how a step "
                                       "should behave.")
    if scope != "file":
        _fix_all(cfg, raw, scope, details, backend, chosen, model, speed, endpoint)
        return
    asked = ss.get(key)
    job_key = f"{ss.project}|{pick}"
    if st.button("✨ Ask again" if asked else "✨ Ask AI", disabled=backend is None or job_key in _JOBS,
                 key=f"claude-ask:{pick}"):
        original = (read_source(orig) if orig is not None and orig.is_file()
                    else "(no original file: made from the table definitions read from the database)")
        issues = [f"line {x['line']} [{x['severity']}]: {x['message']}" for x in todo]
        req = {"source": cfg.source.label, "kind": f["kind"], "original": original, "current": current,
               "issues": issues, "details": details, "model": model, "via": chosen, "profile": cfg.profile,
               "endpoint": endpoint, "fast": speed == "fast", "context": ai.project_context(cfg, original, current)}
        ss[f"claude-req:{pick}"] = req  # kept so WishBridge can ask again by itself after repairing the sign-in
        ss.pop("claude_signin_opened", None)
        _start_job(job_key, req)
        ss.pop(key, None)
        asked = None
    if job_key in _JOBS:
        _wait_for_claude(job_key, key)
        return
    if not asked:
        return
    if asked.status == "signin":
        _repair_sign_in(job_key, key, pick, model)
        return
    took = f" ({asked.seconds:.0f} s)" if asked.seconds else ""
    if asked.status != "ok":
        st.error(asked.notes + took)
        return
    st.success(f"The AI's suggestion{took} is below. Check it before using it: nothing is saved until you choose.")
    if asked.notes:
        st.markdown(asked.notes)
    diff = "".join(difflib.unified_diff(current.splitlines(keepends=True), asked.sql.splitlines(keepends=True),
                                        "current", "AI suggestion"))
    st.code(diff or "(Claude suggests no changes)", language="diff")
    c1, c2 = st.columns(2)
    if c1.button("✅ Use this fix", type="primary", key=f"claude-use:{pick}", disabled=not diff):
        ovr.parent.mkdir(parents=True, exist_ok=True)
        ovr.write_text(asked.sql, encoding="utf-8")
        ss.pop(key, None)
        ss.pop(f"edit-{pick}", None)  # the editor shows the saved fix
        ss.claude_flash = "Saved as a manual fix. Run Convert (or Deploy) again to apply it."
        st.rerun()
    if c2.button("🗑 Discard", key=f"claude-discard:{pick}"):
        ss.pop(key, None)
        st.rerun()


def _first_via(via: str, endpoint: str, picked: bool) -> str:
    """In the app, the project's choice may not work there: Claude Code is laptop-only, and the Databricks workspace
    needs a chosen Claude model. Use the API key from the app's secret instead - until the person picks one."""
    import os

    if not hosting.is_app() or picked:
        return via
    keyed = next((v for v, k in hosting.AI_KEYS.items() if os.environ.get(k.env)), None)  # Claude, Gemini, OpenAI
    if via in ("claude-code", "auto", "codex", "gemini-cli"):  # laptop programs
        return keyed or "databricks"
    if via == "databricks" and not endpoint and keyed:
        return keyed
    return via


def _api_key_box(via: str = "api") -> None:
    """Paste an API key (Claude, Gemini or OpenAI) here. It never goes into the project (see hosting.save_key)."""
    import os

    k = hosting.AI_KEYS[via]
    have = bool(os.environ.get(k.env))
    tested = ss.get(f"ai_key_test:{via}")  # (works, message) of the last test
    with st.expander(f"🔑 {k.name} API key" + (" - set (test or replace it here)" if have else " - paste it here"),
                     expanded=not have or (tested is not None and not tested[0])):
        st.markdown(k.help)
        st.caption("Never saved in the project. " + ("Kept in the workspace's Databricks secret." if hosting.is_app()
                   else f"Used until WishBridge closes (set {k.env} to keep it)."))
        with st.form(f"ai-key-form-{via}", clear_on_submit=True, border=False):
            value = st.text_input("API key", type="password", placeholder=(k.prefix + "...") if k.prefix else "")
            b1, b2 = st.columns(2)
            test = b1.form_submit_button("🔌 Test the key" if not have else "🔌 Test (the pasted key, or the one in use)")
            use = b2.form_submit_button("Use this key", type="primary")
        if test or (use and value.strip()):
            with st.spinner("Sending a one-word request..."):
                ok, msg = hosting.test_key(via, value)
            ss[f"ai_key_test:{via}"] = (ok, msg)
            # a valid key is kept even without credits (they can be added later); a wrong one never replaces the key
            if use and value.strip() and (ok or "credits" in msg or "billing" in msg):
                problem = hosting.save_key(via, value.strip())
                ss.claude_key_problem = ""
                ss[f"ai_key_test:{via}"] = (ok, f"Key in use. {msg}" + (f" ({problem})" if problem else ""))
            st.rerun()
        if tested is not None:
            (st.success if tested[0] else st.error)(tested[1])


def _setup_steps(via: str, why: str) -> None:
    """One-time setup on this computer, step by step, for the chosen connection."""
    with st.container(border=True):
        st.markdown(f"**⚙️ One-time setup on this computer** - {why}")
        if via == "claude-code":
            st.markdown(
                "Claude Code has its own sign-in, separate from the Claude desktop app. Do this once per computer:\n"
                "1. Click **Sign in again** below (or run the commands in a terminal). A window opens, signs out, "
                "updates Claude Code, then opens your browser.\n"
                "2. Sign in with your Claude account (Wishtree's Claude plan) and allow access.\n"
                "3. When the window says you are signed in, close it and click **↻ Check again**.")
            st.code("claude auth login", language="bash")
            st.markdown("If it says **401 Invalid access token**, sign out first, update Claude Code, then sign in:")
            st.code("claude auth logout\nclaude update\nclaude auth login", language="bash")
            version = ai.claude_code_version()
            if version:
                st.caption(f"Claude Code on this computer: version {version}.")
            c1, c2 = st.columns(2)
            if c1.button("🔑 Sign in again (sign out, update, sign in)", key="claude-sign-in"):
                problem = ai.open_claude_sign_in()
                (st.warning if problem else st.info)(problem or "A sign-in window has opened. Finish the sign-in in "
                                                                "the browser, then click Check again.")
            if c2.button("↻ Check again", key="claude-recheck"):
                ss.pop("claude_code_status", None)
                ss.pop("claude_code_test", None)
                st.rerun()
            st.caption("Not installed? Install Claude Code from claude.com/claude-code, then restart WishBridge.")
        elif via in ("codex", "gemini-cli"):
            from wishbridge import ai_providers

            program, install, sign_in = ai_providers.CLI[via]
            st.markdown(f"Install it once on this computer (needs Node.js), sign in, then restart WishBridge. It runs "
                        f"read-only in an empty folder: it only sees what Fix code sends.")
            st.code(f"{install}\n{sign_in}", language="bash")
        elif hosting.is_app():
            st.markdown(
                "In the Databricks app Claude works in one of two ways - the workspace admin sets it up once:\n"
                "1. **A Claude model in this workspace**: Databricks > **Serving** - enable a Claude foundation model "
                "(e.g. databricks-claude-sonnet-4) and give the app's identity CAN QUERY; then choose *Databricks "
                "workspace* here and **🔎 Find Claude models**.\n"
                "2. **An Anthropic API key** (console.anthropic.com): store it as a Databricks secret and redeploy the "
                "app with it - the key never goes into the code or the project:")
            st.code("databricks secrets create-scope wishbridge\n"
                    "databricks secrets put-secret wishbridge anthropic-api-key\n"
                    ".\\deploy-databricks-app.ps1 ... -ClaudeKeySecret wishbridge/anthropic-api-key", language="bash")
        elif via == "databricks":
            st.markdown(
                "Uses the Databricks login this project deploys with. Do this once per computer:\n"
                "1. Sign in to the workspace: **Settings > Databricks workspace > Sign in**, or run the command below.\n"
                "2. Click **🔎 Find Claude models** and pick one (e.g. databricks-claude-sonnet-4).\n"
                "3. None found? The workspace serves no Claude model: ask its admin to enable the Claude foundation "
                "models (Databricks > Serving), or choose another connection.")
            st.code("databricks auth login --profile DEFAULT", language="bash")
        else:
            st.markdown(
                "Uses a Claude API key from the Claude Console. Do this once per computer:\n"
                "1. Get a key at console.anthropic.com > API keys (or from your Wishtree admin).\n"
                "2. Save it for your Windows user with the command below (put your key in place of the dots).\n"
                "3. Close and restart WishBridge so it sees the key.")
            st.code("setx ANTHROPIC_API_KEY \"sk-ant-...\"", language="bash")


@st.fragment(run_every=2)
def _wait_for_claude(job_key: str, key: str) -> None:
    """While Claude works: a live timer and Cancel; the page stays usable, and only one request runs per file."""
    job = _JOBS.get(job_key)
    if job is None:
        return
    if job["done"]:
        ss[key] = job["result"]
        _JOBS.pop(job_key, None)
        st.rerun()
    c1, c2 = st.columns([5, 1])
    c1.info(f"⏳ Claude is working on the file... {time.time() - job['started']:.0f} s (usually 10-60 s).")
    if c2.button("✖ Cancel", key=f"claude-cancel:{job_key}"):
        proc = job.get("proc")
        if proc is not None and proc.poll() is None:
            proc.kill()
        _JOBS.pop(job_key, None)
        st.rerun()


def _start_job(job_key: str, req: dict) -> None:
    """Ask Claude in a background thread; _wait_for_claude shows the timer and picks up the answer."""
    job = {"started": time.time(), "proc": None, "result": None, "done": False}

    def work():
        try:
            if req.get("problems"):
                job["result"] = ai.ask_problem(req["page"], req["problems"], req["settings"], req["tables"],
                                               req["details"], req["context"], req["model"], req["via"],
                                               req["profile"], req["endpoint"], fast=req["fast"],
                                               on_start=lambda p: job.__setitem__("proc", p))
                job["done"] = True
                return
            if req.get("question"):
                job["result"] = ai.ask_question(req["question"], req["source"], req["kind"], req["original"],
                                                req["current"], req["issues"], req["overview"], req["context"],
                                                req["model"], req["via"], req["profile"], req["endpoint"],
                                                fast=req["fast"], history=req["history"], file=req["file"],
                                                on_start=lambda p: job.__setitem__("proc", p))
                job["done"] = True
                return
            job["result"] = ai.ask_claude(req["source"], req["kind"], req["original"], req["current"], req["issues"],
                                          req["details"], req["model"], req["via"], req["profile"], req["endpoint"],
                                          fast=req["fast"], context=req["context"],
                                          on_start=lambda p: job.__setitem__("proc", p))
        except Exception as e:  # noqa: BLE001 - keep the page alive, show what happened
            job["result"] = ai.Suggestion(None, f"Asking Claude failed: {e}", "failed")
        job["done"] = True

    _JOBS[job_key] = job
    threading.Thread(target=work, daemon=True).start()


@st.fragment(run_every=10)
def _repair_sign_in(job_key: str, key: str, pick: str, model: str) -> None:
    """Claude Code's sign-in stopped working: open the sign-in window once, wait for the person to finish it in the
    browser, test every 10 s, and ask Claude again by itself when it works."""
    if "claude_signin_opened" not in ss:
        problem = ai.open_claude_sign_in()
        ss.claude_signin_opened = time.time()
        if problem:
            st.warning(problem)
    waited = time.time() - ss.claude_signin_opened
    if waited > 600:
        st.error("Claude Code is still not signed in after 10 minutes. Click **Open the sign-in window again**, or "
                 "choose another connection above (Databricks workspace or a Claude API key).")
    else:
        st.warning(f"🔑 Claude Code's sign-in on this computer had stopped working, so WishBridge opened a sign-in "
                   f"window (it signs out, updates Claude Code and opens your browser). **Finish the sign-in in the "
                   f"browser** - WishBridge checks every 10 s and asks Claude again by itself. ({waited:.0f} s)")
        if waited > 20:  # give the window time to sign out and update first
            ok, _ = ai.test_claude_code(model, seconds=30)
            if ok:
                req = ss.get(f"claude-req:{pick}")
                for k in (key, "claude_signin_opened", "claude_code_test", "claude_code_status"):
                    ss.pop(k, None)
                if req:
                    _start_job(job_key, req)
                st.rerun()
    c1, c2 = st.columns(2)
    if c1.button("Open the sign-in window again", key=f"claude-reopen:{pick}"):
        ss.pop("claude_signin_opened", None)
        st.rerun()
    if c2.button("Stop", key=f"claude-stop:{pick}"):
        for k in (key, "claude_signin_opened"):
            ss.pop(k, None)
        st.rerun()


# ---------------------------------------------------------------- fix all files at once

def _batch_files(cfg, scope: str) -> list[dict]:
    conv = load_state(cfg).get("convert") or {}
    return [f for f in conv.get("files", []) if f.get("status") in _SCOPES[scope]]


def _scope_label(cfg, scope: str, pick: str) -> str:
    if scope == "file":
        return f"Fix this file ({Path(pick).name})"
    if scope == "ask":
        return "💬 Ask a question"
    n = len(_batch_files(cfg, scope))
    return {"fix": f"Fix all files that need a fix ({n})",
            "fix+review": f"Fix all files that need a fix or a review ({n})"}[scope]


def _file_request(cfg, raw, f: dict, details: str, chosen: str, model: str, speed: str, endpoint: str) -> dict | None:
    """Everything Claude needs for one file: its original, the current Databricks version (a saved manual fix if
    there is one), its open issues and the project background."""
    ovr = h.override_path(ss.project, f["file"], raw.get("overrides", "overrides"))
    cur = ovr if ovr.exists() else Path(f["final"])
    if not cur.is_file():
        return None
    current = cur.read_text(encoding="utf-8-sig")
    orig = None
    if f.get("converter") != "database":
        orig = Path(f["input"]) if f.get("input") else None
        if orig is None or not orig.is_file():
            orig = original_file(cfg, f["file"])
    original = (read_source(orig) if orig is not None and orig.is_file()
                else "(no original file: made from the table definitions read from the database)")
    issues = [f"line {x['line']} [{x['severity']}]: {x['message']}" for x in f.get("findings", [])
              if not x.get("fixed") and x.get("severity") != "info"]
    return {"file": f["file"], "status": f.get("status", ""), "source": cfg.source.label, "kind": f.get("kind", "sql"),
            "original": original, "current": current, "issues": issues, "details": details, "model": model,
            "via": chosen, "profile": cfg.profile, "endpoint": endpoint, "fast": speed == "fast",
            "context": ai.project_context(cfg, original, current)}


def _start_batch(bkey: str, reqs: list[dict], workers: int = 3) -> None:
    """Ask Claude about every file in the background, a few at a time; the first one also checks the connection."""
    from concurrent.futures import ThreadPoolExecutor

    batch = {"started": time.time(), "finished": None, "total": len(reqs), "results": [], "done": False,
             "cancel": False, "procs": [], "error": ""}

    def one(req):
        if batch["cancel"]:
            return None
        try:
            s = ai.ask_claude(req["source"], req["kind"], req["original"], req["current"], req["issues"],
                              req["details"], req["model"], req["via"], req["profile"], req["endpoint"],
                              fast=req["fast"], context=req["context"], on_start=batch["procs"].append)
        except Exception as e:  # noqa: BLE001 - one file failing must not stop the others
            s = ai.Suggestion(None, f"Asking Claude failed: {e}", "failed")
        batch["results"].append((req, s))
        return s

    def run():
        try:
            first = one(reqs[0]) if reqs else None
            if first is not None and first.status == "signin":
                batch["error"] = first.notes
            elif len(reqs) > 1:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    list(pool.map(one, reqs[1:]))
        finally:
            batch["finished"] = time.time()
            batch["done"] = True

    _BATCHES[bkey] = batch
    threading.Thread(target=run, daemon=True).start()


def _fix_all(cfg, raw, scope, details, backend, chosen, model, speed, endpoint) -> None:
    bkey = ss.project
    batch = _BATCHES.get(bkey)
    if batch is None:
        files = _batch_files(cfg, scope)
        st.caption("The AI reviews and fixes every file in the list, 3 at a time. You then see one list with each "
                   "file's changes, tick the ones to keep and save them in one go - nothing is saved before that.")
        if st.button(f"✨ Review and fix {len(files)} file{'' if len(files) == 1 else 's'}", type="primary", disabled=backend is None or not files,
                     key="claude-fix-all"):
            reqs = [r for r in (_file_request(cfg, raw, f, details, chosen, model, speed, endpoint) for f in files) if r]
            _start_batch(bkey, reqs)
            st.rerun()
        return
    if not batch["done"]:
        _batch_progress(bkey)
        return
    _batch_results(raw, bkey)


@st.fragment(run_every=2)
def _batch_progress(bkey: str) -> None:
    b = _BATCHES.get(bkey)
    if b is None:
        return
    if b["done"]:
        st.rerun()
    n = len(b["results"])
    st.progress(n / max(b["total"], 1), text=f"⏳ Claude is reviewing and fixing {b['total']} files, 3 at a time... "
                                             f"{n} done ({time.time() - b['started']:.0f} s)")
    if st.button("✖ Cancel", key="claude-batch-cancel"):
        b["cancel"] = True
        for proc in list(b["procs"]):
            if proc.poll() is None:
                proc.kill()
        b["finished"], b["done"] = time.time(), True  # keep the files already done
        st.rerun()


def _batch_results(raw, bkey: str) -> None:
    """One list: each file's changes and notes, a Save tick box each, and one Save button for all."""
    b = _BATCHES[bkey]
    if b["error"]:
        st.error(b["error"])
        st.info("Choose **This file** above and ask Claude about one file - it repairs the connection - then come "
                "back and fix all files.")
        if st.button("Close", key="claude-batch-close"):
            _BATCHES.pop(bkey, None)
            st.rerun()
        return
    order = {"needs-fix": 0, "review": 1}
    rows = sorted(b["results"], key=lambda rs: (order.get(rs[0]["status"], 2), rs[0]["file"]))
    changed = [(r, s) for r, s in rows if s.status == "ok" and s.sql and s.sql != r["current"]]
    same = [r for r, s in rows if s.status == "ok" and (not s.sql or s.sql == r["current"])]
    failed = [(r, s) for r, s in rows if s.status != "ok"]
    secs = (b["finished"] or time.time()) - b["started"]
    st.success(f"The AI reviewed {len(rows)} of {b['total']} files in {secs:.0f} s: **{len(changed)} with fixes**, "
               f"{len(same)} need no change, {len(failed)} could not be done. Untick any fix you don't want, then "
               "save them all at once.")
    for r, s in changed:
        with st.container(border=True):
            c1, c2 = st.columns([1, 20])
            c1.checkbox("Save", value=True, key=f"bsave:{r['file']}", label_visibility="collapsed")
            c2.markdown(f"**{r['file']}** · {STATUS_ICON.get(r['status'], r['status'])} · {s.seconds:.0f} s")
            if s.notes:
                c2.markdown(s.notes)
            with c2.expander("Show the changes"):
                diff = "".join(difflib.unified_diff(r["current"].splitlines(keepends=True),
                                                    s.sql.splitlines(keepends=True), "current", "Claude's fix"))
                st.code(diff, language="diff")
    if same:
        st.caption("No change needed: " + ", ".join(r["file"] for r in same))
    for r, s in failed:
        st.warning(f"**{r['file']}**: {s.notes}")
    picked = [(r, s) for r, s in changed if ss.get(f"bsave:{r['file']}", True)]
    b1, b2 = st.columns(2)
    if b1.button(f"💾 Save selected ({len(picked)})", type="primary", disabled=not picked, key="claude-batch-save"):
        for r, s in picked:
            ovr = h.override_path(ss.project, r["file"], raw.get("overrides", "overrides"))
            ovr.parent.mkdir(parents=True, exist_ok=True)
            ovr.write_text(s.sql, encoding="utf-8")
            ss.pop(f"edit-{r['file']}", None)  # the editor shows the saved fix
        for r, _ in changed:
            ss.pop(f"bsave:{r['file']}", None)
        _BATCHES.pop(bkey, None)
        ss.claude_flash = (f"Saved {len(picked)} fixes as manual fixes ({', '.join(r['file'] for r, _ in picked)}). "
                           "Run Convert (or Deploy) again to apply them.")
        st.rerun()
    if b2.button("🗑 Discard all", key="claude-batch-discard"):
        for r, _ in changed:
            ss.pop(f"bsave:{r['file']}", None)
        _BATCHES.pop(bkey, None)
        st.rerun()


# ---------------------------------------------------------------- ask a question

def _files_overview(cfg) -> str:
    """Every converted file with its status and open issues - names only, for questions about the whole project."""
    conv = load_state(cfg).get("convert") or {}
    lines = []
    for f in conv.get("files", [])[:300]:
        todo = [x for x in f.get("findings", []) if not x.get("fixed") and x.get("severity") != "info"]
        first = f"; e.g. line {todo[0]['line']}: {todo[0]['message'][:160]}" if todo else ""
        lines.append(f"- {f['file']} [{f.get('status', '')}]: {len(todo)} open issues{first}")
    return "\n".join(lines)


def _ask_anything(cfg, raw, f, pick, orig, current, todo, backend, chosen, model, speed, endpoint) -> None:
    """A small chat: any question about the project or the open file; follow-ups remember the last answers."""
    hist_key = f"claude-qa:{ss.project}"
    history = ss.setdefault(hist_key, [])
    job_key, key = f"{ss.project}|question", "claude-question-result"
    question = st.text_area("Your question", key="claude-question", height=90,
                            placeholder="Ask anything about this project or the open file, e.g. Which files use the "
                                        "Orders table? / Explain what this package does / Why does this file need a "
                                        "fix? / Change the target schema in this file to sales")
    st.caption(f"The AI sees the project background, the list of files with their status and open issues, the open "
               f"file ({pick}) and your last questions - code only, never data. Changes are shown first and saved only "
               "when you choose.")
    if st.button("💬 Ask", type="primary", disabled=backend is None or not question.strip() or job_key in _JOBS,
                 key="claude-ask-question"):
        original = (read_source(orig) if orig is not None and orig.is_file()
                    else "(no original file: made from the table definitions read from the database)")
        req = {"question": question.strip(), "source": cfg.source.label, "kind": f["kind"], "original": original,
               "current": current, "file": pick, "model": model, "via": chosen, "profile": cfg.profile,
               "endpoint": endpoint, "fast": speed == "fast",
               "issues": [f"line {x['line']} [{x['severity']}]: {x['message']}" for x in todo],
               "overview": _files_overview(cfg), "context": ai.project_context(cfg, original, current),
               "history": [(h_["q"], h_["answer"]) for h_ in reversed(history[:3]) if h_["status"] == "ok"]}
        ss["claude-question-req"] = req
        _start_job(job_key, req)
        ss.pop(key, None)
    if job_key in _JOBS:
        _wait_for_claude(job_key, key)
    result = ss.pop(key, None)
    req = ss.pop("claude-question-req", None) if result is not None else None
    if result is not None and req is not None:
        history.insert(0, {"q": req["question"], "file": req["file"], "current": req["current"],
                           "answer": result.notes, "sql": result.sql, "status": result.status,
                           "seconds": result.seconds, "id": time.time()})
    for item in history[:10]:
        with st.container(border=True):
            st.markdown(f"**You:** {item['q']}")
            st.caption(f"About {item['file']} · {item['seconds']:.0f} s")
            if item["status"] != "ok":
                st.error(item["answer"] + (" Choose **Fix this file** above and ask once - it repairs the "
                                           "connection." if item["status"] == "signin" else ""))
                continue
            st.markdown(item["answer"])
            if item.get("sql"):
                diff = "".join(difflib.unified_diff(item["current"].splitlines(keepends=True),
                                                    item["sql"].splitlines(keepends=True), "current", "Claude's change"))
                with st.expander(f"Changes Claude suggests for {item['file']}", expanded=True):
                    st.code(diff, language="diff")
                if st.button(f"✅ Use these changes in {item['file']}", key=f"qa-use:{item['id']}"):
                    ovr = h.override_path(ss.project, item["file"], raw.get("overrides", "overrides"))
                    ovr.parent.mkdir(parents=True, exist_ok=True)
                    ovr.write_text(item["sql"], encoding="utf-8")
                    ss.pop(f"edit-{item['file']}", None)
                    item["sql"] = None
                    ss.claude_flash = f"Saved as a manual fix for {item['file']}. Run Convert (or Deploy) again to apply it."
                    st.rerun()
    if history and st.button("🗑 Clear the conversation", key="claude-qa-clear"):
        ss.pop(hist_key, None)
        st.rerun()
