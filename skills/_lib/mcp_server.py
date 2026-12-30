#!/usr/bin/env python3
"""Local stdio MCP server for coding-agent-self-improvement.

Standard library only (Python 3.8+). Runs on the user's own computer when bundled with the
Claude Code / Cowork plugin via `.mcp.json`, so Cowork (including cloud Cowork sessions) can
sync local + cloud transcripts, run raven-1 via OpenRouter, open the private local setup page
for entering an OpenRouter key, and manage weaknesses and learned skills.

Protocol: newline-delimited JSON-RPC 2.0 over stdin/stdout (MCP stdio transport).
Nothing except JSON-RPC responses is ever written to stdout.
"""
import io
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path

LIB = Path(__file__).resolve().parent
SI = LIB / "si.py"
sys.path.insert(0, str(LIB))

from selfimprove import config, cowork_cloud, ledger, skillstore, sources  # noqa: E402

SERVER_INFO = {"name": "self-improvement", "version": "0.3.0"}
SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
JOB_ID_RE = re.compile(r"^scan-[0-9A-Za-z_-]{6,64}$")
DEFAULT_SCAN_WAIT_SECONDS = 45
MAX_LOG_TAIL_CHARS = 8000
_JOBS_LOCK = threading.Lock()
_SCAN_JOBS = {}  # job_id -> {"proc": Popen, "log": Path, "meta": Path, "started": float}


def _run_si(args, timeout=600):
    """Run si.py in a subprocess so child stdout never touches MCP's JSON-RPC stream."""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        [sys.executable, str(SI)] + [str(a) for a in args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
        **kw,
    )
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    text = out if not err else (out + "\n" + err if out else err)
    return proc.returncode == 0, text or ("OK" if proc.returncode == 0 else "Command failed (exit %d)." % proc.returncode)


def _strip_prefix(slug):
    if not isinstance(slug, str):
        return ""
    prefix = config.load()["skill_prefix"]
    return slug[len(prefix):] if slug.startswith(prefix) else slug


def _tool_doctor(args):
    cmd = ["doctor", "--host", str(args.get("host") or "cowork")]
    if args.get("no_network"):
        cmd.append("--no-network")
    ok, text = _run_si(cmd, timeout=30)
    key, _ = config.openrouter_key()
    if not key or config.key_problem(key):
        text += "\n\nTip: call si_open_setup to open the private local setup page where the user can paste their OpenRouter API key."
    return ok, text


def _tool_open_setup(args):
    cmd = ["setup"]
    if args.get("open_browser") is False:
        cmd.append("--no-open")
    ok, text = _run_si(cmd, timeout=20)
    return ok, text


def _tool_sync_cloud(args):
    import_path = args.get("import_path")
    if isinstance(import_path, str) and import_path.strip():
        return _run_si(["import-export", import_path.strip()], timeout=120)
    cmd = ["sync-cloud"]
    if args.get("limit"):
        cmd += ["--limit", str(int(args["limit"]))]
    return _run_si(cmd, timeout=300)


def _jobs_dir():
    d = config.home() / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except (OSError, SystemError):
        return False


def _read_log_tail(log_path, max_chars=MAX_LOG_TAIL_CHARS):
    if not log_path or not log_path.is_file():
        return ""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    if len(text) <= max_chars:
        return text
    return "... (truncated, showing last %d chars) ...\n" % max_chars + text[-max_chars:]


def _write_job_meta(meta_path, data):
    tmp = meta_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(meta_path))


def _start_scan_job(cmd):
    jobs_dir = _jobs_dir()
    job_id = "scan-%s-%s" % (time.strftime("%Y%m%d-%H%M%S", time.gmtime()), secrets.token_hex(3))
    log_path = jobs_dir / (job_id + ".log")
    meta_path = jobs_dir / (job_id + ".json")
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    log_fh = open(str(log_path), "w", encoding="utf-8", errors="replace")
    try:
        proc = subprocess.Popen(
            [sys.executable, str(SI)] + [str(a) for a in cmd],
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            env=env,
            **kw,
        )
    finally:
        log_fh.close()
    started = time.time()
    meta = {
        "job_id": job_id,
        "pid": proc.pid,
        "started_at": started,
        "status": "running",
        "returncode": None,
        "cmd": [str(a) for a in cmd],
    }
    _write_job_meta(meta_path, meta)
    with _JOBS_LOCK:
        _SCAN_JOBS[job_id] = {"proc": proc, "log": log_path, "meta": meta_path, "started": started}
    return job_id, proc, log_path, meta_path, started


def _inspect_scan_job(job_id=None):
    jobs_dir = _jobs_dir()
    if job_id is not None:
        if not isinstance(job_id, str) or not JOB_ID_RE.match(job_id):
            return None, "Invalid job_id."
    else:
        with _JOBS_LOCK:
            mem_ids = list(_SCAN_JOBS.keys())
        metas = sorted(jobs_dir.glob("scan-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        if mem_ids:
            job_id = mem_ids[-1]
        elif metas:
            job_id = metas[0].stem
        else:
            return None, "No scan jobs found."

    with _JOBS_LOCK:
        entry = _SCAN_JOBS.get(job_id)

    meta_path = jobs_dir / (job_id + ".json")
    log_path = jobs_dir / (job_id + ".log")
    if entry is None and not meta_path.is_file():
        return None, "Scan job %r not found." % job_id

    meta = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}

    started = entry["started"] if entry else float(meta.get("started_at") or time.time())
    status = meta.get("status") or "running"
    rc = meta.get("returncode")

    if entry is not None:
        polled = entry["proc"].poll()
        if polled is None:
            status = "running"
            rc = None
        else:
            rc = polled
            status = "completed" if rc == 0 else "failed"
            if meta.get("status") != status or meta.get("returncode") != rc:
                meta.update(status=status, returncode=rc, finished_at=time.time())
                _write_job_meta(meta_path, meta)
    elif status == "running":
        if not _pid_alive(meta.get("pid")):
            status = "completed"
            meta.update(status=status, finished_at=time.time())
            _write_job_meta(meta_path, meta)

    return {
        "job_id": job_id,
        "status": status,
        "returncode": rc,
        "elapsed_seconds": round(max(0.0, time.time() - started), 1),
        "log": _read_log_tail(log_path),
    }, None


def _format_job_status(info):
    sig = ledger.signals()
    asg = ledger.assignments()
    un = sum(1 for s in sig if s not in asg)
    header = "Scan job %s: %s (%.1fs elapsed · ledger: %d signals, %d unassigned)" % (
        info["job_id"], info["status"], info["elapsed_seconds"], len(sig), un
    )
    parts = [header]
    if info["log"]:
        parts.append("\n" + info["log"])
    if info["status"] == "running":
        parts.append(
            "\nScan is still running in the background (no timeout kill). "
            "Call si_scan_status(job_id=%r) to check progress or get the final summary." % info["job_id"]
        )
    return "\n".join(parts)


def _tool_scan(args):
    dry_run = bool(args.get("dry_run"))
    yes = bool(args.get("yes"))
    if dry_run and yes:
        return False, "Pass either dry_run=true or yes=true, not both."
    cmd = ["scan", "--host", str(args.get("host") or "cowork")]
    if dry_run:
        cmd.append("--dry-run")
    elif yes:
        cmd.append("--yes")
    if args.get("sources"):
        cmd += ["--sources", str(args["sources"])]
    if args.get("since"):
        cmd += ["--since", str(args["since"])]
    if args.get("limit"):
        cmd += ["--limit", str(int(args["limit"]))]
    if args.get("concurrency"):
        cmd += ["--concurrency", str(int(args["concurrency"]))]
    if args.get("no_thinking"):
        cmd.append("--no-thinking")
    if args.get("large_mb") is not None:
        cmd += ["--large-mb", str(float(args["large_mb"]))]
    if args.get("large_turns"):
        cmd += ["--large-turns", str(int(args["large_turns"]))]
    if args.get("detect_only"):
        cmd.append("--detect-only")
    elif args.get("measure_only"):
        cmd.append("--measure-only")
    if args.get("sync_cloud") is False:
        cmd.append("--no-sync-cloud")

    if not yes:
        return _run_si(cmd, timeout=180)

    background = bool(args.get("background"))
    raw_wait = 0 if background else args.get("wait_seconds", DEFAULT_SCAN_WAIT_SECONDS)
    wait_seconds = max(0.0, min(float(raw_wait), 120.0))

    job_id, proc, log_path, meta_path, _ = _start_scan_job(cmd)
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.15)

    info, _ = _inspect_scan_job(job_id)
    if info["status"] == "running":
        return True, _format_job_status(info)
    out = info["log"] or ("OK" if info["returncode"] == 0 else "Scan failed (exit %s)." % info["returncode"])
    return info["returncode"] == 0, out


def _tool_scan_status(args):
    wait_seconds = max(0.0, min(float(args.get("wait_seconds") or 0), 60.0))
    job_id = args.get("job_id")
    info, err = _inspect_scan_job(job_id)
    if err:
        return False, err
    if wait_seconds > 0 and info["status"] == "running":
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            time.sleep(0.2)
            info, err = _inspect_scan_job(info["job_id"])
            if err or info["status"] != "running":
                break
    return info["status"] != "failed", _format_job_status(info)


def _tool_capture(args):
    dry_run = bool(args.get("dry_run"))
    yes = bool(args.get("yes"))
    if dry_run and yes:
        return False, "Pass either dry_run=true or yes=true, not both."
    source = str(args.get("source") or "cowork")
    if source == "cowork-cloud" and args.get("sync_cloud", True) and cowork_cloud.status()["auto_sync_supported"]:
        _run_si(["sync-cloud", "--limit", "20"], timeout=120)
    cmd = ["capture", "--host", str(args.get("host") or "cowork"), "--source", source,
           "--session", str(args.get("session") or "current")]
    if args.get("turns"):
        cmd += ["--turns", str(int(args["turns"]))]
    if dry_run:
        cmd.append("--dry-run")
    elif yes:
        cmd.append("--yes")
    return _run_si(cmd, timeout=600)


def _tool_pack(args):
    cmd = ["pack"]
    if args.get("session"):
        cmd += ["--session", str(args["session"])]
    if args.get("weakness"):
        cmd += ["--weakness", str(args["weakness"])]
    if args.get("include_all"):
        cmd.append("--all")
    if args.get("max_items"):
        cmd += ["--max", str(int(args["max_items"]))]
    return _run_si(cmd, timeout=60)


def _tool_status(args):
    view = str(args.get("view") or "status")
    if view not in ("status", "skills", "drafts", "measure"):
        return False, "view must be one of: status, skills, drafts, measure"
    return _run_si([view], timeout=60)


def _tool_weakness(args):
    action = str(args.get("action") or "list")
    if action == "list":
        return _run_si(["weakness", "list"], timeout=30)
    if action in ("add", "update"):
        spec = args.get("spec")
        if not isinstance(spec, dict):
            return False, "spec must be a JSON object."
        if action == "update" and not args.get("id"):
            return False, "id is required for action='update'."
        fd, tmp_path = tempfile.mkstemp(prefix="si-weakness-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(spec, f, indent=2, ensure_ascii=False)
            cmd = ["weakness", action]
            if action == "update":
                cmd.append(str(args["id"]))
            cmd += ["--file", tmp_path]
            return _run_si(cmd, timeout=30)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    if action == "retire":
        if not args.get("id"):
            return False, "id is required for action='retire'."
        return _run_si(["weakness", "retire", str(args["id"])], timeout=30)
    if action == "assign":
        wid = args.get("id")
        sigs = args.get("signals")
        if not wid or not isinstance(sigs, list) or not sigs:
            return False, "id and non-empty signals list are required for action='assign'."
        return _run_si(["assign", str(wid)] + [str(s) for s in sigs], timeout=30)
    if action == "dismiss":
        sigs = args.get("signals")
        if not isinstance(sigs, list) or not sigs:
            return False, "non-empty signals list is required for action='dismiss'."
        return _run_si(["dismiss"] + [str(s) for s in sigs], timeout=30)
    return False, "Unknown weakness action: %s" % action


def _tool_draft_skill(args):
    action = str(args.get("action") or "draft")
    slug = _strip_prefix(str(args.get("slug") or ""))
    if not slug:
        return False, "slug is required."
    if action == "draft":
        wid = args.get("weakness")
        if not wid:
            return False, "weakness is required for action='draft'."
        return _run_si(["draft", str(wid), slug], timeout=30)
    if action == "write_and_stage":
        wid = args.get("weakness")
        content = args.get("content")
        if not isinstance(content, str) or not content.strip():
            return False, "content (full SKILL.md markdown) is required for action='write_and_stage'."
        if wid:
            ok, msg = _run_si(["draft", str(wid), slug], timeout=30)
            if not ok:
                return False, msg
        draft_dir = skillstore.skill_dir(slug) / "draft"
        if not draft_dir.is_dir():
            return False, "No draft folder for '%s'. Pass weakness='W-XXX' to create one first." % slug
        (draft_dir / "SKILL.md").write_text(content, encoding="utf-8")
        cmd = ["stage", slug]
        if args.get("note"):
            cmd += ["--note", str(args["note"])]
        return _run_si(cmd, timeout=30)
    if action == "diff":
        return _run_si(["diff", slug], timeout=30)
    if action == "show":
        return _run_si(["show", slug], timeout=30)
    return False, "Unknown draft action: %s" % action


def _sync_bundle():
    buf = io.StringIO()
    with redirect_stdout(buf):
        msgs = skillstore.sync()
        metas = skillstore.all_meta()
    skills = []
    for m in metas:
        if m["status"] == "installed" and m.get("version"):
            state = skillstore.account_state(m)
            skills.append({
                "slug": m["slug"],
                "name": m["name"],
                "version": m["version"],
                "state": state,
                "needs_sync": state != "added",
                "skill_md": skillstore.current_text(m),
                "export_zip": str(skillstore.export_dir() / (m["name"] + ".zip")),
            })
        elif m["status"] == "retired" and skillstore.in_account(m):
            skills.append({
                "slug": m["slug"],
                "name": m["name"],
                "needs_sync": False,
                "remove_from_account": True,
            })
    return json.dumps({
        "updated_at": ledger.now(),
        "notices": msgs,
        "cowork_folder": str(skillstore.cowork_folder() or ""),
        "skills": skills,
    }, indent=2, ensure_ascii=False)


def _tool_manage_skill(args):
    action = str(args.get("action") or "")
    if action == "get_sync_bundle":
        return True, _sync_bundle()
    slug = _strip_prefix(str(args.get("slug") or ""))
    if not slug:
        return False, "slug is required for action=%r." % action
    if action == "approve":
        cmd = ["approve", slug]
        if args.get("note"):
            cmd += ["--note", str(args["note"])]
        if args.get("force"):
            cmd.append("--force")
        ok, text = _run_si(cmd, timeout=30)
        if ok:
            m = skillstore.read_meta(slug)
            skill_md = skillstore.current_text(m)
            text += ("\n\n--- Approved SKILL.md (save in Cowork with propose_skills / save_skill / SendUserFile, "
                     "then call si_manage_skill action='added' slug=%r) ---\n%s" % (slug, skill_md))
        return ok, text
    if action == "reject":
        cmd = ["reject", slug]
        if args.get("reason"):
            cmd += ["--reason", str(args["reason"])]
        return _run_si(cmd, timeout=30)
    if action == "retire":
        cmd = ["retire", slug]
        if args.get("reason"):
            cmd += ["--reason", str(args["reason"])]
        return _run_si(cmd, timeout=30)
    if action in ("lock", "unlock"):
        return _run_si([action, slug], timeout=30)
    if action == "resolve":
        keep = args.get("keep")
        if not keep:
            return False, "keep is required for action='resolve'."
        return _run_si(["resolve", slug, "--keep", str(keep)], timeout=30)
    if action == "added":
        return _run_si(["added", slug], timeout=30)
    if action == "not_added":
        return _run_si(["not-added", slug], timeout=30)
    if action == "add_to_claude":
        cmd = ["add-to-claude", slug]
        if args.get("no_reveal"):
            cmd.append("--no-reveal")
        return _run_si(cmd, timeout=30)
    return False, "Unknown manage_skill action: %s" % action


def _tool_open_ui(args):
    cmd = ["ui"]
    if args.get("static"):
        cmd.append("--static")
    else:
        cmd.append("--open")
    return _run_si(cmd, timeout=30)


TOOLS = [
    {
        "name": "si_doctor",
        "description": "Check self-improvement setup on the user's computer: OpenRouter API key, local Claude Code/Codex/Cowork transcripts, cloud Cowork availability, and openrouter.ai reachability.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "Current agent host (default: cowork)."},
                "no_network": {"type": "boolean", "description": "Skip checking OpenRouter / LangSmith gateway reachability."},
            },
        },
        "handler": _tool_doctor,
    },
    {
        "name": "si_open_setup",
        "description": "Start the private local setup page (127.0.0.1) and open it in the user's browser so they can paste an OpenRouter (sk-or-...) or LangSmith (lsv2_...) API key (saved 0600, never in chat), sync cloud Cowork sessions, or import a Claude data export ZIP.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "open_browser": {"type": "boolean", "description": "Open the setup page in the default browser (default: true)."},
            },
        },
        "handler": _tool_open_setup,
    },
    {
        "name": "si_sync_cloud_cowork",
        "description": "Pull cloud Cowork conversations from the signed-in Claude Desktop app (macOS & Windows) into the local cache for raven-1 analysis, or import a Claude Export data ZIP / conversations.json.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Optional max number of cloud sessions to sync."},
                "import_path": {"type": "string", "description": "Optional path to a Claude export .zip or conversations.json file."},
            },
        },
        "handler": _tool_sync_cloud,
    },
    {
        "name": "si_scan",
        "description": (
            "Scan local and cloud transcripts with raven-1. Runs sources in parallel, combines detect+measure "
            "into 1 pass for new sessions when <=10 total questions, runs regular sessions before auto-chunking "
            "oversized ones (>5 MB), and continues in the background if still running after wait_seconds (no 10m kill). "
            "Always run with dry_run=true first, report session counts/sizes to the user, and rerun with yes=true only after consent."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "dry_run": {"type": "boolean", "description": "Preview what would be uploaded without sending anything."},
                "yes": {"type": "boolean", "description": "Run the real raven-1 analysis (requires user consent)."},
                "sources": {"type": "string", "description": "Comma-separated sources: claude-code,codex,cowork,cowork-cloud. Omit for all available."},
                "since": {"type": "string", "description": "Time filter such as '30d' or '7d'."},
                "limit": {"type": "integer", "description": "Max sessions per source to upload."},
                "concurrency": {"type": "integer", "description": "Concurrent raven-1 requests per job (default: 8)."},
                "no_thinking": {"type": "boolean", "description": "Omit assistant thinking blocks to shrink large transcripts."},
                "large_mb": {"type": "number", "description": "Auto-chunk sessions larger than this MB threshold (default: 5.0; 0 disables)."},
                "large_turns": {"type": "integer", "description": "Turns per segment for auto-chunked oversized sessions (default: 10)."},
                "detect_only": {"type": "boolean", "description": "Only run steering detection questions."},
                "measure_only": {"type": "boolean", "description": "Only run weakness measurement questions."},
                "sync_cloud": {"type": "boolean", "description": "Auto-sync cloud Cowork sessions before scanning (default: true)."},
                "background": {"type": "boolean", "description": "Return immediately with a job_id while the scan runs in the background."},
                "wait_seconds": {"type": "integer", "description": "Seconds to wait before returning a running job_id (default: 45, max: 120)."},
                "host": {"type": "string", "description": "Current host agent (default: cowork)."},
            },
        },
        "handler": _tool_scan,
    },
    {
        "name": "si_scan_status",
        "description": "Check progress and output of a running or recently finished background si_scan job (optional wait_seconds up to 60).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "Job ID returned by si_scan (omit for the latest scan job)."},
                "wait_seconds": {"type": "integer", "description": "Optional seconds (0-60) to wait for completion before returning."},
            },
        },
        "handler": _tool_scan_status,
    },
    {
        "name": "si_capture",
        "description": "Analyze a single session turn by turn with raven-1 to capture a specific correction. Run with dry_run=true first, then yes=true after consent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dry_run": {"type": "boolean"},
                "yes": {"type": "boolean"},
                "source": {"type": "string", "enum": list(sources.SOURCES)},
                "session": {"type": "string", "description": "'current' or a session ID prefix."},
                "turns": {"type": "integer", "description": "Turns per segment (default: 3)."},
                "sync_cloud": {"type": "boolean", "description": "Refresh recent cloud Cowork sessions first when source='cowork-cloud'."},
            },
        },
        "handler": _tool_capture,
    },
    {
        "name": "si_pack",
        "description": "Return existing weaknesses plus unassigned (or filtered) raven-1 signals and quotes for grouping.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string"},
                "weakness": {"type": "string"},
                "include_all": {"type": "boolean"},
                "max_items": {"type": "integer"},
            },
        },
        "handler": _tool_pack,
    },
    {
        "name": "si_status",
        "description": "Inspect ledger status, installed skills, pending drafts, or weakness measurement verdicts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "view": {"type": "string", "enum": ["status", "skills", "drafts", "measure"]},
            },
        },
        "handler": _tool_status,
    },
    {
        "name": "si_weakness",
        "description": "List, add, update, or retire weaknesses, or assign/dismiss raven-1 signals.",
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": ["list", "add", "update", "retire", "assign", "dismiss"]},
                "id": {"type": "string", "description": "Weakness ID such as W-001 (for update, retire, assign)."},
                "spec": {"type": "object", "description": "Weakness JSON object (title, summary, question, signals) for add/update."},
                "signals": {"type": "array", "items": {"type": "string"}, "description": "Signal IDs for assign/dismiss."},
            },
        },
        "handler": _tool_weakness,
    },
    {
        "name": "si_draft_skill",
        "description": "Create a skill draft folder, write & stage a complete SKILL.md draft (validated for claude.ai/Cowork rules), or view diff/show.",
        "inputSchema": {
            "type": "object",
            "required": ["action", "slug"],
            "properties": {
                "action": {"type": "string", "enum": ["draft", "write_and_stage", "diff", "show"]},
                "slug": {"type": "string", "description": "Short lowercase hyphen slug (with or without 'learned-' prefix)."},
                "weakness": {"type": "string", "description": "Weakness ID (e.g. W-001) when creating a draft."},
                "content": {"type": "string", "description": "Complete SKILL.md text for action='write_and_stage'."},
                "note": {"type": "string", "description": "Short reason note when staging."},
            },
        },
        "handler": _tool_draft_skill,
    },
    {
        "name": "si_manage_skill",
        "description": "Approve, reject, retire, lock/unlock, resolve conflicts, update Claude account sync status, or fetch get_sync_bundle (all approved skills + SKILL.md text for saving into Cowork).",
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["approve", "reject", "retire", "lock", "unlock", "resolve",
                             "added", "not_added", "add_to_claude", "get_sync_bundle"],
                },
                "slug": {"type": "string"},
                "note": {"type": "string"},
                "reason": {"type": "string"},
                "keep": {"type": "string", "description": "Target to keep for action='resolve' (e.g. claude-code or codex)."},
                "force": {"type": "boolean"},
                "no_reveal": {"type": "boolean"},
            },
        },
        "handler": _tool_manage_skill,
    },
    {
        "name": "si_open_ui",
        "description": "Recompute measurements and open the local /show-me-what-you-learned web page in the user's browser.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "static": {"type": "boolean", "description": "Write read-only HTML file instead of starting the editing server."},
            },
        },
        "handler": _tool_open_ui,
    },
]

TOOL_MAP = {t["name"]: t for t in TOOLS}


def _public_tool_defs():
    return [{"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]} for t in TOOLS]


def handle_message(msg):
    """Process one JSON-RPC request dict; returns a response dict or None for notifications."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    req_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if not isinstance(method, str):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Missing method"}}

    # Notifications have no id and expect no reply.
    if req_id is None and method.startswith("notifications/"):
        return None

    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[1]
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _public_tool_defs()}}
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        tool = TOOL_MAP.get(name)
        if not tool:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Unknown tool: %r" % name}}
        try:
            ok, text = tool["handler"](arguments)
        except Exception as e:  # noqa: BLE001
            ok, text = False, "Tool %s error: %s" % (name, e)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"content": [{"type": "text", "text": str(text)}], "isError": not ok},
        }
    if req_id is None:
        return None
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "Method not found: %s" % method}}


def serve_stdio(stdin=None, stdout=None):
    inp = stdin or sys.stdin
    out = stdout or sys.stdout
    if stdin is None and hasattr(inp, "reconfigure"):
        try:
            inp.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass
    if stdout is None and hasattr(out, "reconfigure"):
        try:
            out.reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            pass
    for raw in inp:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError as e:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error: %s" % e}}
        else:
            resp = handle_message(msg)
        if resp is not None:
            out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out.flush()


if __name__ == "__main__":
    serve_stdio()
