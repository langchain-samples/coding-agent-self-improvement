#!/usr/bin/env python3
"""coding-agent-self-improvement CLI. Python 3.8+, standard library only.

    si.py doctor | status | setup [--open] | sync-cloud [--limit N] | import-export FILE
    si.py scan --host H (--dry-run | --yes) [--sources a,b] [--since 30d] [--limit N] [--detect-only | --measure-only] [--no-sync-cloud]
    si.py capture --host H (--dry-run | --yes) [--session current|ID] [--source S] [--turns 3]
    si.py pack [--session ID] [--weakness W-001] [--all] [--max 60]
    si.py weakness list | add --file F | update W-001 --file F | retire W-001
    si.py assign W-001 SIG... | dismiss SIG...
    si.py draft W-001 SLUG | stage SLUG [--note] | drafts | diff SLUG | show SLUG | skills
    si.py approve SLUG [--note] [--force] | reject SLUG [--reason] | retire SLUG [--reason]
    si.py lock SLUG | unlock SLUG | resolve SLUG --keep TARGET
    si.py add-to-claude SLUG | added SLUG | not-added SLUG   (Claude account: Cowork, claude.ai, Claude Code)
    si.py measure | ui [--open] [--static]

Every command first notices hand edits to installed skills (sync).
Data lives in ~/.coding-agent-self-improvement (override with SELF_IMPROVE_HOME).
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from selfimprove import config, cowork_cloud, ledger, measure, raven, skillstore, sources  # noqa: E402

NEEDS_CONSENT = ("A real run uploads transcripts. Run with --dry-run first, show the user what would be "
                 "uploaded, and rerun with --yes once they agree.")


UPLOAD_STEPS = ("In the Claude desktop app: Customize > Skills > Add > Upload skill, then choose that file. "
                "It's saved to your Claude account, so Cowork, claude.ai and Claude Code all get it.")


def _host(a):
    h = getattr(a, "host", None) or sources.detect_host()
    if h and h not in sources.SOURCES:
        sys.exit("--host must be one of: %s" % ", ".join(sources.SOURCES))
    return h


def _date(s):
    return (s or "")[:10] or "?"


def _open_setup_page(open_browser=True):
    """Ensure the private local /setup server is running, write setup-open.html, and optionally open browser."""
    from selfimprove import server, ui
    url = server.ensure_running(path="/setup")
    if not url:
        return None, None
    link = config.home() / "ui" / "setup-open.html"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.write_text('<!doctype html><meta http-equiv="refresh" content="0;url=%s">' % url, encoding="utf-8")
    try:
        os.chmod(link, 0o600)
    except OSError:
        pass
    if open_browser and not os.environ.get("SELF_IMPROVE_NO_OPEN"):
        ui.open_url(url)
    return url, link


def _should_enforce_key():
    """Skip key enforcement only when a custom test fake analyzer is active (unless explicitly requested)."""
    if os.environ.get("SELF_IMPROVE_REQUIRE_KEY") == "1":
        return True
    return not bool(os.environ.get("SELF_IMPROVE_ANALYZER"))


def _require_valid_key_or_open_setup(dry_run=False):
    """Verify a valid OpenRouter or LangSmith key exists; otherwise pop open /setup and stop."""
    if dry_run or not _should_enforce_key():
        return
    creds = config.raven_credentials()
    if creds["key"] and not creds["problem"]:
        return
    url, link = _open_setup_page(open_browser=True)
    if creds["key"] and creds["problem"]:
        label = "LangSmith" if creds["provider"] == "langsmith" else "OpenRouter"
        why = "Your %s API key from %s looks invalid: %s." % (label, creds["where"], creds["problem"])
    else:
        why = "No OpenRouter (sk-or-...) or LangSmith (lsv2_...) API key is configured yet."
    lines = [
        why,
        "A valid OpenRouter or LangSmith API key is required before analyzing sessions.",
    ]
    if url:
        lines.append("Opened the private setup page in your browser (127.0.0.1 only) — paste your key there, then continue.")
        if link:
            lines.append("If the browser didn't open, open this private local file: %s" % link)
    else:
        lines.append("Run `si.py setup --open` (or call si_open_setup) to paste your key privately.")
    sys.exit("\n".join(lines))


# --------------------------------------------------------------------------
def cmd_doctor(a):
    ok = True
    print("Python %s" % sys.version.split()[0])
    creds = config.raven_credentials()
    key = creds["key"]
    provider = creds["provider"]
    where = creds["where"]
    problem = creds["problem"]
    key_hint = (
        "NOT FOUND. Run `si.py setup --open` (or call si_open_setup in Cowork) to paste an OpenRouter "
        "(sk-or-...) or LangSmith (lsv2_...) key into the private local page, or set OPENROUTER_API_KEY "
        "or LANGSMITH_API_KEY in your environment."
    )
    if key and not problem:
        label = "LangSmith" if provider == "langsmith" else "OpenRouter"
        extra = ""
        if provider == "langsmith" and creds.get("workspace_id"):
            extra = ", workspace %s" % creds["workspace_id"]
        print("API key: found (%s, %s%s)" % (label, where, extra))
    elif key and problem:
        label = "LangSmith" if provider == "langsmith" else "OpenRouter"
        print("API key: INVALID (%s from %s: %s). Re-enter it via `si.py setup --open` (or si_open_setup)." % (
            label, where, problem
        ))
        ok = False
    else:
        print("API key: %s" % key_hint)
        ok = False
    if not ok and _should_enforce_key():
        url, link = _open_setup_page(open_browser=True)
        if url:
            print("  Opened the private setup page in your browser so you can paste an OpenRouter or LangSmith API key.")
            if link:
                print("  Fallback local link: %s" % link)
    host = _host(a)
    print("Running in: %s" % (host or "unknown (pass --host)"))
    print("Ledger: %s" % config.home())
    print("\nTranscripts:")
    found = 0
    for s in sources.SOURCES:
        files = sources.list_files(s)
        found += len(files)
        if files:
            old = min(f.stat().st_mtime for f in files)
            import time
            print("  %-13s %4d sessions, oldest %d days ago  (%s)" % (
                s, len(files), (time.time() - old) // 86400, sources.root(s)))
        else:
            print("  %-13s none found" % s)
    cloud = cowork_cloud.status()
    if cloud["auto_sync_supported"]:
        print("  (Cloud Cowork: signed-in Claude Desktop detected; `sync-cloud` or `scan` will pull cloud sessions.)")
    elif not cloud["cached_sessions"]:
        print("  (Cloud Cowork: no cached cloud sessions yet. On macOS or Windows, sign in to Claude Desktop; "
              "on any OS, import a Claude Export data ZIP via `si.py setup --open` or `si.py import-export <file>`.)")
    if not found and not cloud["auto_sync_supported"]:
        print("  No transcripts visible here. In Cowork, use the bundled self-improvement MCP tools so scans run on your computer.")
    settings = config.claude_home() / "settings.json"
    days = 30
    try:
        days = json.loads(settings.read_text()).get("cleanupPeriodDays", 30)
    except (OSError, ValueError):
        pass
    if sources.list_files("claude-code"):
        print("\nClaude Code deletes transcripts after %s days (cleanupPeriodDays)." % days
              + (" Raise it in %s to keep more history to learn from." % settings if days <= 30 else ""))
    print("\nInstall targets for approved skills:")
    targets = config.targets()
    for t, p in targets.items():
        print("  %-13s %s%s" % (t, p, "" if os.access(p if p.exists() else p.parent, os.W_OK) else "  (NOT WRITABLE)"))
    cw = skillstore.cowork_folder()
    if cw:
        print("  %-13s %s (Claude account sync folder)" % ("cowork-folder", cw))
    if not getattr(a, "no_network", False):
        if provider == "langsmith" and not problem:
            host_label, probe_url = "gateway.smith.langchain.com", "https://gateway.smith.langchain.com/v1/systemone"
        else:
            host_label, probe_url = "openrouter.ai", "https://openrouter.ai/api/v1/models"
        try:
            urllib.request.urlopen(probe_url, timeout=8)
            print("\n%s: reachable" % host_label)
        except urllib.error.HTTPError:
            # An HTTP response (e.g. 401/403/405 on GET) proves TLS/network reachability.
            print("\n%s: reachable" % host_label)
        except Exception as e:  # noqa: BLE001
            ok = False
            print("\n%s: NOT reachable (%s). Inside a sandbox, allow the domain or run from your own terminal."
                  % (host_label, type(e).__name__))
    print("\n" + ("Ready." if ok else "Fix the items above before a real run."))


def cmd_setup(a):
    url, link = _open_setup_page(open_browser=getattr(a, "open", True))
    if not url:
        sys.exit("Could not start the local setup server. See %s" % (config.home() / "ui" / "server.log"))
    print("Opened the private setup page in your browser (127.0.0.1 only).")
    print("Paste an OpenRouter (sk-or-...) or LangSmith (lsv2_...) API key there (saved with 0600 permissions, never enters chat).")
    print("If the browser didn't open, open this private local file: %s" % link)


def cmd_sync_cloud(a):
    try:
        res = cowork_cloud.sync(limit=getattr(a, "limit", None))
    except cowork_cloud.CloudCoworkError as e:
        sys.exit("Cloud Cowork sync failed: %s" % e)
    print("Cloud Cowork synced: %d new, %d updated, %d unchanged (%d total cached in %s)." % (
        res["synced"], res["updated"], res["unchanged"], res["total"], cowork_cloud.cache_dir()
    ))


def cmd_import_export(a):
    try:
        res = cowork_cloud.import_export_path(a.file)
    except cowork_cloud.CloudCoworkError as e:
        sys.exit("Import failed: %s" % e)
    print("Imported %d conversation(s) (%d skipped, %d total cached in %s)." % (
        res["imported"], res["skipped"], res["total"], cowork_cloud.cache_dir()
    ))


def cmd_status(a):
    sig = ledger.signals()
    asg = ledger.assignments()
    ws = ledger.weaknesses()
    metas = skillstore.all_meta()
    sess = ledger.sessions()
    by_src = {}
    for v in sess.values():
        by_src[v.get("source")] = by_src.get(v.get("source"), 0) + 1
    print("Sessions analyzed: %d (%s)" % (len(sess), ", ".join("%s %d" % kv for kv in sorted(by_src.items())) or "none"))
    un = sum(1 for s in sig if s not in asg)
    dis = sum(1 for s in sig if asg.get(s) == "dismissed")
    print("Signals: %d (%d unassigned, %d dismissed)" % (len(sig), un, dis))
    st = {}
    for w in ws:
        st[w["status"]] = st.get(w["status"], 0) + 1
    print("Weaknesses: %d (%s)" % (len(ws), ", ".join("%s %d" % kv for kv in sorted(st.items())) or "none"))
    print("Drafts waiting for review: %d" % len(skillstore.pending_drafts()))
    print("Installed skills: %d" % sum(1 for m in metas if m["status"] == "installed"))
    conf = [m["name"] for m in metas if m.get("conflict")]
    if conf:
        print("Edit conflicts: %s" % ", ".join(conf))


# --------------------------------------------------------------------------
def _maybe_sync_cloud(requested_sources, no_sync_cloud=False):
    if no_sync_cloud or not config.load().get("cowork_cloud", True):
        return
    if requested_sources is not None and "cowork-cloud" not in requested_sources:
        return
    st = cowork_cloud.status()
    if not st["auto_sync_supported"]:
        return
    try:
        res = cowork_cloud.sync()
        print("Synced cloud Cowork sessions: %d new, %d updated, %d unchanged (%d cached)." % (
            res["synced"], res["updated"], res["unchanged"], res["total"]
        ))
    except cowork_cloud.CloudCoworkError as e:
        print("Note: skipped automatic cloud Cowork sync (%s)" % e)


def cmd_scan(a):
    import concurrent.futures

    if not a.dry_run and not a.yes:
        sys.exit(NEEDS_CONSENT)
    _require_valid_key_or_open_setup(dry_run=a.dry_run)
    host = _host(a)
    req_srcs = [s.strip() for s in a.sources.split(",") if s.strip()] if a.sources else None
    if req_srcs:
        bad = [s for s in req_srcs if s not in sources.SOURCES]
        if bad:
            sys.exit("Unknown source: %s" % ", ".join(bad))
    _maybe_sync_cloud(req_srcs, no_sync_cloud=getattr(a, "no_sync_cloud", False))
    srcs = req_srcs if req_srcs is not None else [s for s in sources.SOURCES if sources.list_files(s)]
    if not srcs:
        sys.exit("No transcripts found. Run `si.py doctor`.")
    before = len(ledger.signals())
    batches = {} if a.detect_only else ledger.measurement_batches()

    jobs = []
    for src in srcs:
        exclude = []
        if host == src:
            cur = sources.current_session(host)
            if cur:
                exclude.append(cur.stem)
                print("\n(excluding the running session %s; use /capture for it)" % cur.stem[:8])
        files = raven.select_files(src, exclude=exclude, since=a.since, limit=a.limit)
        if not files:
            print("\n== %s: no transcripts, skipped" % src)
            continue
        jobs.extend(raven.plan_source_jobs(
            src, files, batches, detect_only=a.detect_only, measure_only=a.measure_only
        ))

    failures = 0
    run_kw = dict(
        dry_run=a.dry_run,
        yes=a.yes,
        concurrency=getattr(a, "concurrency", None),
        no_thinking=getattr(a, "no_thinking", False),
        large_mb=getattr(a, "large_mb", None),
        large_turns=getattr(a, "large_turns", None),
    )
    if not jobs:
        print("\nAll selected sessions are already analyzed (0 requests to upload).")
    elif len(jobs) == 1:
        failures += raven.run_job(jobs[0], capture_output=False, **run_kw)
    else:
        workers = min(len(jobs), 4)
        print("\nRunning %d scan job(s) across %s (up to %d in parallel)..." % (
            len(jobs), ", ".join(srcs), workers
        ))
        sys.stdout.flush()
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(raven.run_job, job, capture_output=True, **run_kw) for job in jobs]
            for fut in concurrent.futures.as_completed(futs):
                fail_n, out_text = fut.result()
                failures += fail_n
                if out_text:
                    sys.stdout.write(out_text)
                    if not out_text.endswith("\n"):
                        sys.stdout.write("\n")
                    sys.stdout.flush()

    if a.dry_run:
        print("\nDry run: nothing was uploaded.")
        return
    sig = ledger.rebuild_signals()
    snap = measure.compute()
    asg = ledger.assignments()
    un = sum(1 for s in sig if s not in asg)
    ledger.event("scan", "Studied sessions from %s: %d new signals" % (", ".join(srcs), max(0, len(sig) - before)))
    print("\nSignals: %d total, %d new, %d unassigned." % (len(sig), max(0, len(sig) - before), un))
    verdicts = {}
    for m in snap["weaknesses"].values():
        verdicts[m["verdict"]] = verdicts.get(m["verdict"], 0) + 1
    if verdicts:
        print("Weakness verdicts: %s" % ", ".join("%s %d" % kv for kv in sorted(verdicts.items())))
    if failures:
        print("%d analyzer run(s) failed; rerunning the same command retries only what is missing." % failures)
    print("Next: `si.py pack` to read the evidence.")


def _find_session(src, prefix):
    for f in sources.list_files(src):
        if f.stem.startswith(prefix) or prefix in f.stem:
            return f
    return None


def cmd_capture(a):
    if not a.dry_run and not a.yes:
        sys.exit(NEEDS_CONSENT)
    _require_valid_key_or_open_setup(dry_run=a.dry_run)
    host = _host(a)
    src = a.source or host
    if not src:
        sys.exit("Pass --host (or --source) so I know which agent's transcript to read.")
    f = sources.current_session(src) if a.session == "current" else _find_session(src, a.session)
    if not f:
        sys.exit("No %s transcript found for session %r." % (src, a.session))
    print("Session: %s (%s)" % (f.stem, f))
    rc = raven.run(src, raven.steering_arg(), raven.capture_out(src), files=[f], turns=a.turns,
                   dry_run=a.dry_run, yes=a.yes)
    if a.dry_run:
        print("\nDry run: nothing was uploaded.")
        return
    if rc != 0:
        sys.exit("The analyzer failed (exit %d)." % rc)
    ledger.rebuild_signals()
    ledger.event("capture", "Captured lessons from session %s" % f.stem[:8])
    print()
    _pack(file=str(f), include_all=True, max_n=80)


# --------------------------------------------------------------------------
def _weakness_lines():
    metas = {m["slug"]: m for m in skillstore.all_meta()}
    out = []
    for w in ledger.weaknesses():
        sigs = ledger.weakness_signals(w["id"])
        sk = metas.get(w.get("skill") or "")
        out.append("- **%s** · %s — %s  \n  status %s · %d signals in %d sessions%s" % (
            w["id"], w["title"], w["summary"], w["status"], len(sigs), len({(s["source"], s["session"]) for s in sigs}),
            " · skill %s v%d%s" % (sk["name"], sk["version"], " (locked)" if sk.get("locked") else "") if sk else ""))
    return out


def _pack(session=None, weakness=None, include_all=False, max_n=60, file=None):
    sig = ledger.ensure_signals_fresh()
    asg = ledger.assignments()
    rows = list(sig.values())
    if file:
        rows = [s for s in rows if s.get("file") == file]
    if session:
        rows = [s for s in rows if s["session"].startswith(session) or Path(s.get("file") or "").stem.startswith(session)]
    if weakness:
        rows = [s for s in rows if asg.get(s["id"]) == weakness]
    elif not include_all:
        rows = [s for s in rows if s["id"] not in asg]
    hidden_unverified = 0
    if not include_all and not weakness:
        verified = [s for s in rows if s.get("quotes")]
        hidden_unverified = len(rows) - len(verified)
        rows = verified
    rows.sort(key=lambda s: (bool(s.get("quotes")), s.get("start") or ""), reverse=True)
    total = len(rows)
    rows = rows[:max_n]
    print("## Existing weaknesses\n")
    print("\n".join(_weakness_lines()) or "(none yet)")
    what = "Signals for %s" % weakness if weakness else ("Signals" if include_all else "Unassigned signals")
    print("\n## %s (%d shown of %d)\n" % (what, len(rows), total))
    if hidden_unverified:
        print("(Hiding %d unverified signal(s) with no evidence quote; pass --all to inspect.)\n" % hidden_unverified)
    by_q = {}
    for s in rows:
        by_q.setdefault(s["question"], []).append(s)
    for q, ss in sorted(by_q.items(), key=lambda kv: -len(kv[1])):
        print("### %s (%d)\n" % (q, len(ss)))
        for s in ss:
            seg = " · part %s/%s" % (s["segment"], s["segments"]) if s.get("segments", 1) and (s.get("segments") or 1) > 1 else ""
            val = s["value"] if isinstance(s["value"], str) else "P=%.2f" % s["value"]
            tag = "" if s["id"] not in asg else " · [%s]" % asg[s["id"]]
            print("- `%s` · %s · %s · %s%s · %s%s" % (
                s["id"], s["source"], s.get("title") or s.get("project") or "?", _date(s.get("start")), seg, val, tag))
            if not s["quotes"]:
                print("  (no quote returned: unverified)")
            for qt in s["quotes"]:
                print("  > %s%s" % (qt["quote"][:300], "  (line %s)" % qt["line"] if qt.get("line") else ""))
        print()


def cmd_pack(a):
    _pack(a.session, a.weakness, a.all, a.max)


def _spec(path):
    try:
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        sys.exit("Could not read %s: %s" % (path, e))


def cmd_weakness(a):
    if a.action == "list":
        print("\n".join(_weakness_lines()) or "No weaknesses yet.")
    elif a.action == "add":
        w = ledger.add_weakness(_spec(a.file))
        print("Added %s: %s" % (w["id"], w["title"]))
    elif a.action == "update":
        w = ledger.update_weakness(a.id, _spec(a.file))
        print("Updated %s" % w["id"])
    elif a.action == "retire":
        w = ledger.update_weakness(a.id, {"status": "retired"})
        ledger.event("weakness", "Retired weakness %s" % w["title"], weakness=w["id"])
        print("Retired %s. Its skill (if any) stays installed until you run `si.py retire <slug>`." % w["id"])


def cmd_assign(a):
    ledger.get_weakness(a.weakness)
    ledger.assign(a.signals, a.weakness)
    print("Assigned %d signal(s) to %s." % (len(a.signals), a.weakness))


def cmd_dismiss(a):
    ledger.assign(a.signals, "dismissed")
    print("Dismissed %d signal(s)." % len(a.signals))


# --------------------------------------------------------------------------
def cmd_draft(a):
    d = skillstore.new_draft(a.slug, a.weakness)
    meta = skillstore.read_meta(a.slug)
    print("Draft folder: %s" % d)
    print("Write the skill to: %s" % (d / "SKILL.md"))
    print("Frontmatter name must be: %s" % meta["name"])
    if meta["version"]:
        print("This updates v%d; the draft starts from the installed text, which may include the user's own edits." % meta["version"])
    print("When done: si.py stage %s --note \"why\"" % a.slug)


def cmd_stage(a):
    meta = skillstore.stage(a.slug, a.note or "")
    print("Staged %s for review. Nothing is installed until the user approves." % meta["name"])
    print(skillstore.diff(a.slug) or "(no changes from the installed version)")


def cmd_drafts(a):
    ds = skillstore.pending_drafts()
    if not ds:
        print("No drafts waiting for review.")
    for m in ds:
        d = skillstore.skill_dir(m["slug"]) / "draft" / "SKILL.md"
        print("- %s (%s, weakness %s)%s\n  edit: %s" % (m["name"], "update to v%d" % m["version"] if m["version"] else "new",
                                                         m["weakness"], " · " + m["draft_note"] if m.get("draft_note") else "", d))


def cmd_diff(a):
    print(skillstore.diff(a.slug) or "(no differences)")


def cmd_show(a):
    m = skillstore.read_meta(a.slug)
    print("%s · %s · v%d%s" % (m["name"], m["status"], m["version"], " · locked" if m.get("locked") else ""))
    for v in m["versions"]:
        print("  v%d by %s at %s%s" % (v["v"], v["author"], v["at"], " · " + v["note"] if v.get("note") else ""))
    for t, p in (m.get("targets") or {}).items():
        print("  %s: %s%s" % (t, p, "  (edited differently: conflict)" if t in (m.get("conflict") or {}) else ""))
    if m.get("conflict"):
        print("  Resolve with: si.py resolve %s --keep <%s>" % (a.slug, "|".join(sorted(m["conflict"]))))
    d = skillstore.skill_dir(a.slug) / "draft"
    src = d if d.is_dir() else skillstore.version_dir(a.slug, m["version"]) if m["version"] else None
    if src:
        print("\n--- %s ---\n" % ("draft" if src == d else "installed v%d" % m["version"]))
        print(skillstore.skill_text(src))


def cmd_skills(a):
    ms = skillstore.all_meta()
    if not ms:
        print("No learned skills yet.")
    for m in ms:
        last = m["versions"][-1]["author"] if m["versions"] else "-"
        pend = " · draft waiting" if (skillstore.skill_dir(m["slug"]) / "draft").is_dir() else ""
        acct = {"added": " · in your Claude account", "changed": " · Claude account has an older version",
                "not-added": " · not in your Claude account"}[skillstore.account_state(m)] if m["status"] == "installed" else ""
        print("- %s · %s · v%d (last by %s)%s%s%s%s" % (m["name"], m["status"], m["version"], last,
                                                      " · locked" if m.get("locked") else "",
                                                      " · CONFLICT" if m.get("conflict") else "", pend, acct))


def cmd_approve(a):
    m = skillstore.approve(a.slug, a.note or "", a.force)
    print("Installed %s v%d:" % (m["name"], m["version"]))
    for t, p in m["targets"].items():
        print("  %s: %s" % (t, p))
    if not m["targets"] and skillstore.cowork_folder():
        print("  cowork-folder: %s" % (skillstore.cowork_folder() / m["name"]))
    print("It loads in new sessions. Edit those files by hand anytime; your edits are kept.")
    state = skillstore.account_state(m)
    if state == "changed":
        print("Your Claude account has an older version. To update Cowork: say \"sync my learned skills\" or run si add-to-claude %s" % m["slug"])
    elif state == "not-added":
        print("Cowork can't use it until it's in your Claude account: say \"sync my learned skills\" or run si add-to-claude %s" % m["slug"])


def cmd_add_to_claude(a):
    from selfimprove import server
    m = skillstore.read_meta(a.slug)
    if m["status"] != "installed":
        sys.exit("%s isn't approved yet." % m["name"])
    md = skillstore.export(m)
    print("Upload this file: %s" % md)
    print(UPLOAD_STEPS)
    print("Afterwards the plugin notices it on its own; if it doesn't, run: si added %s" % m["slug"])
    if not a.no_reveal:
        server.reveal_in_finder(md)


def cmd_added(a):
    m = skillstore.mark_added(a.slug)
    print("Marked %s as in your Claude account (v%d). Claude Code now gets it from the account, so the "
          "local Claude Code copy was removed." % (m["name"], m["version"]))


def cmd_not_added(a):
    m = skillstore.mark_not_added(a.slug)
    print("%s is no longer marked as in your Claude account; reinstalled the local Claude Code copy." % m["name"])


def cmd_reject(a):
    m = skillstore.reject(a.slug, a.reason or "")
    print("Rejected the draft of %s." % m["name"])


def cmd_retire(a):
    m = skillstore.retire(a.slug, a.reason or "")
    print("Removed %s from your agents. Its versions stay in the ledger." % m["name"])
    if skillstore.in_account(m):
        print("It's still in your Claude account: remove it in the Claude app under Customize > Skills.")


def cmd_lock(a):
    m = skillstore.set_lock(a.slug, a.cmd == "lock")
    print("%s %s." % (m["name"], "locked: no more drafted changes" if m["locked"] else "unlocked"))


def cmd_resolve(a):
    m = skillstore.resolve(a.slug, a.keep)
    print("Kept the %s copy of %s (now v%d) and copied it to the others." % (a.keep, m["name"], m["version"]))


def cmd_measure(a):
    snap = measure.compute()
    names = {w["id"]: w["title"] for w in ledger.weaknesses()}
    if not snap["weaknesses"]:
        print("No weaknesses to measure yet.")
    for wid, m in snap["weaknesses"].items():
        line = "%s %s: %s" % (wid, names.get(wid, ""), m["verdict"])
        if m["before"] and m["after"]:
            line += " · before %s of %d sessions, after %s of %d" % (
                "%.0f%%" % (100 * m["before"]["rate"]) if m["before"]["rate"] is not None else "-", m["before"]["n"],
                "%.0f%%" % (100 * m["after"]["rate"]) if m["after"]["rate"] is not None else "-", m["after"]["n"])
            if m["loaded"] and m["loaded"]["n"]:
                line += " · skill loaded in %d of %d" % (m["loaded"]["k"], m["loaded"]["n"])
        elif m["sessions"]:
            line += " · in %d of %d sessions" % (m["flagged"], m["sessions"])
        if m.get("after_remaining"):
            line += " · needs %d more session%s after install" % (m["after_remaining"], "s" if m["after_remaining"] > 1 else "")
        if m.get("last_seen"):
            line += " · last seen %s" % m["last_seen"][:10]
        print(line)


def cmd_ui(a):
    from selfimprove import ui
    measure.compute()
    if a.static or not a.open:
        p = ui.render(open_browser=a.open)  # read-only file; the server is only started by --open
        print("UI: %s" % p)
        if not a.static:
            print("(Read-only file. `ui --open` starts the private page server so skills can be edited on the page.)")
        return
    from selfimprove import server
    url = server.ensure_running()
    if url:
        # The URL carries the page's private token. Don't print it: this output lands in the chat
        # transcript, which later runs upload. Leave a private file that opens the page instead.
        link = config.home() / "ui" / "open.html"
        link.write_text('<!doctype html><meta http-equiv="refresh" content="0;url=%s">' % url, encoding="utf-8")
        os.chmod(link, 0o600)
        print("Opened the page in your browser. If it didn't open, open this file: %s" % link)
        print("A private page server is running on this computer (127.0.0.1 only). It stops itself after "
              "30 idle minutes. Skills can be edited on the page.")
        ui.open_url(url)
        return
    p = ui.render(open_browser=True)
    print("UI: %s" % p)
    print("Editing isn't available: the local page server could not start here, so this is a read-only file. "
          "See %s" % (config.home() / "ui" / "server.log"))


def cmd_ui_serve(a):
    from selfimprove import server
    server.serve()


# --------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("doctor"); p.add_argument("--host"); p.add_argument("--no-network", action="store_true")
    p.set_defaults(fn=cmd_doctor)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    p = sub.add_parser("setup"); p.add_argument("--no-open", dest="open", action="store_false", default=True)
    p.set_defaults(fn=cmd_setup)
    p = sub.add_parser("sync-cloud"); p.add_argument("--limit", type=int)
    p.set_defaults(fn=cmd_sync_cloud)
    p = sub.add_parser("import-export"); p.add_argument("file")
    p.set_defaults(fn=cmd_import_export)

    p = sub.add_parser("scan")
    p.add_argument("--host"); p.add_argument("--sources"); p.add_argument("--since"); p.add_argument("--limit", type=int)
    p.add_argument("--concurrency", type=int); p.add_argument("--no-thinking", action="store_true")
    p.add_argument("--large-mb", type=float); p.add_argument("--large-turns", type=int)
    p.add_argument("--no-sync-cloud", action="store_true")
    g = p.add_mutually_exclusive_group(); g.add_argument("--dry-run", action="store_true"); g.add_argument("--yes", action="store_true")
    g = p.add_mutually_exclusive_group(); g.add_argument("--detect-only", action="store_true"); g.add_argument("--measure-only", action="store_true")
    p.set_defaults(fn=cmd_scan)

    p = sub.add_parser("capture")
    p.add_argument("--host"); p.add_argument("--source", choices=sources.SOURCES); p.add_argument("--session", default="current")
    p.add_argument("--turns", type=int, default=3)
    g = p.add_mutually_exclusive_group(); g.add_argument("--dry-run", action="store_true"); g.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_capture)

    p = sub.add_parser("pack")
    p.add_argument("--session"); p.add_argument("--weakness"); p.add_argument("--all", action="store_true")
    p.add_argument("--max", type=int, default=60)
    p.set_defaults(fn=cmd_pack)

    p = sub.add_parser("weakness")
    wsub = p.add_subparsers(dest="action", required=True)
    wsub.add_parser("list")
    x = wsub.add_parser("add"); x.add_argument("--file", required=True)
    x = wsub.add_parser("update"); x.add_argument("id"); x.add_argument("--file", required=True)
    x = wsub.add_parser("retire"); x.add_argument("id")
    p.set_defaults(fn=cmd_weakness)

    p = sub.add_parser("assign"); p.add_argument("weakness"); p.add_argument("signals", nargs="+"); p.set_defaults(fn=cmd_assign)
    p = sub.add_parser("dismiss"); p.add_argument("signals", nargs="+"); p.set_defaults(fn=cmd_dismiss)

    p = sub.add_parser("draft"); p.add_argument("weakness"); p.add_argument("slug"); p.set_defaults(fn=cmd_draft)
    p = sub.add_parser("stage"); p.add_argument("slug"); p.add_argument("--note"); p.set_defaults(fn=cmd_stage)
    sub.add_parser("drafts").set_defaults(fn=cmd_drafts)
    p = sub.add_parser("diff"); p.add_argument("slug"); p.set_defaults(fn=cmd_diff)
    p = sub.add_parser("show"); p.add_argument("slug"); p.set_defaults(fn=cmd_show)
    sub.add_parser("skills").set_defaults(fn=cmd_skills)
    p = sub.add_parser("approve"); p.add_argument("slug"); p.add_argument("--note"); p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_approve)
    p = sub.add_parser("reject"); p.add_argument("slug"); p.add_argument("--reason"); p.set_defaults(fn=cmd_reject)
    p = sub.add_parser("retire"); p.add_argument("slug"); p.add_argument("--reason"); p.set_defaults(fn=cmd_retire)
    for c in ("lock", "unlock"):
        p = sub.add_parser(c); p.add_argument("slug"); p.set_defaults(fn=cmd_lock)
    p = sub.add_parser("resolve"); p.add_argument("slug"); p.add_argument("--keep", required=True); p.set_defaults(fn=cmd_resolve)
    p = sub.add_parser("add-to-claude"); p.add_argument("slug"); p.add_argument("--no-reveal", action="store_true")
    p.set_defaults(fn=cmd_add_to_claude)
    p = sub.add_parser("added"); p.add_argument("slug"); p.set_defaults(fn=cmd_added)
    p = sub.add_parser("not-added"); p.add_argument("slug"); p.set_defaults(fn=cmd_not_added)
    sub.add_parser("measure").set_defaults(fn=cmd_measure)
    p = sub.add_parser("ui"); p.add_argument("--open", action="store_true"); p.add_argument("--static", action="store_true")
    p.set_defaults(fn=cmd_ui)
    sub.add_parser("ui-serve").set_defaults(fn=cmd_ui_serve)  # internal: started by `ui --open`

    a = ap.parse_args(argv)
    a.slug = getattr(a, "slug", None)
    if getattr(a, "slug", None) and a.slug.startswith(config.load()["skill_prefix"]):
        a.slug = a.slug[len(config.load()["skill_prefix"]):]  # accept "learned-x" as well as "x"
    for msg in skillstore.sync():
        print("Noticed: " + msg)
    a.fn(a)


if __name__ == "__main__":
    main()
