"""Where each agent keeps its transcripts, and small facts about each session.

claude-code   ~/.claude/projects/<project>/<session>.jsonl
codex         ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl
cowork        <Claude app data>/local-agent-mode-sessions/**/.claude/projects/**/<session>.jsonl
              (same format as Claude Code; titles come from the sibling local_<id>.json files)
cowork-cloud  <ledger>/cache/cowork-cloud/**/*.jsonl
              (cloud Cowork sessions synced from signed-in Claude Desktop or imported from a Claude export)

The vendored analyzer reads claude-code and codex natively. Cowork and cowork-cloud transcripts are
passed to it as explicit files with --source claude-code, so Cowork's audit.jsonl logs are never read.
"""
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import config, cowork_cloud

SOURCES = ("claude-code", "codex", "cowork", "cowork-cloud")


def cowork_roots():
    cands = [
        Path("~/Library/Application Support/Claude/local-agent-mode-sessions").expanduser(),  # macOS
        Path(os.environ.get("APPDATA", "~/AppData/Roaming")).expanduser() / "Claude" / "local-agent-mode-sessions",  # Windows
        Path("~/.config/Claude/local-agent-mode-sessions").expanduser(),  # Linux
    ]
    # Windows MSIX-packaged Claude Desktop redirects %APPDATA%\Claude into Packages\Claude_*\LocalCache\Roaming\Claude.
    local_appdata = os.environ.get("LOCALAPPDATA")
    pkgs = (Path(local_appdata) if local_appdata else Path("~/AppData/Local").expanduser()) / "Packages"
    if pkgs.is_dir():
        try:
            for entry in sorted(pkgs.iterdir()):
                if entry.name.startswith("Claude_") and entry.is_dir():
                    cands.append(entry / "LocalCache" / "Roaming" / "Claude" / "local-agent-mode-sessions")
        except OSError:
            pass
    seen = set()
    out = []
    for p in cands:
        if p.is_dir():
            key = str(p.resolve())
            if key not in seen:
                seen.add(key)
                out.append(p)
    return out


def root(source):
    if source == "claude-code":
        return config.claude_home() / "projects"
    if source == "codex":
        return config.codex_home() / "sessions"
    if source == "cowork-cloud":
        return cowork_cloud.cache_dir()
    roots = cowork_roots()
    return roots[0] if roots else None


def list_files(source):
    """Transcript files for a source, newest first. Subagent transcripts are skipped."""
    if source == "cowork":
        files = []
        for r in cowork_roots():
            files += [f for f in r.rglob("*.jsonl")
                      if ".claude" in f.parts and "projects" in f.parts and "subagents" not in f.parts]
    elif source == "cowork-cloud":
        return cowork_cloud.cached_files()
    else:
        r = root(source)
        if not r or not r.is_dir():
            return []
        pat = "rollout-*.jsonl" if source == "codex" else "*.jsonl"
        files = [f for f in r.rglob(pat) if "subagents" not in f.parts]
    return sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)


def source_of(path):
    """Which source a transcript path belongs to (the analyzer labels Cowork as claude-code)."""
    p = str(Path(path).expanduser())
    cloud_root = str(cowork_cloud.cache_dir())
    if p.startswith(cloud_root + os.sep) or p == cloud_root:
        return "cowork-cloud"
    for r in cowork_roots():
        if p.startswith(str(r)):
            return "cowork"
    if "rollout-" in Path(p).name:
        return "codex"
    return "claude-code"


def _cowork_titles():
    out = {}
    for r in cowork_roots():
        for f in r.rglob("local_*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                continue
            if isinstance(d, dict) and d.get("cliSessionId"):
                out[d["cliSessionId"]] = d.get("title") or ""
    return out


_TITLES = None


def session_facts(path):
    """{start, end, project, title} read from the first lines of a transcript."""
    global _TITLES
    path = Path(path)
    src = source_of(path)
    facts = {"source": src, "file": str(path), "start": None, "end": None, "project": None, "title": None}
    try:
        facts["end"] = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    except OSError:
        return facts
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i > 400:
                    break
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
                ts = d.get("timestamp") or p.get("timestamp")
                if ts and not facts["start"]:
                    facts["start"] = ts
                cwd = d.get("cwd") or p.get("cwd")
                if cwd and not facts["project"]:
                    facts["project"] = os.path.basename(cwd.rstrip("/\\"))
                if facts["start"] and facts["project"]:
                    break
    except OSError:
        pass
    if src == "cowork":
        if _TITLES is None:
            _TITLES = _cowork_titles()
        facts["title"] = _TITLES.get(path.stem) or None
        facts["project"] = "Cowork"
    elif src == "cowork-cloud":
        facts["title"] = cowork_cloud.title_for(path.stem)
        facts["project"] = "Cowork (cloud)"
    return facts


def project_slug(cwd):
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def current_session(host, cwd=None):
    """Best guess at the running session's transcript: the newest one for this host,
    preferring the project folder of the working directory for Claude Code."""
    if host == "claude-code":
        d = root("claude-code") / project_slug(cwd or os.getcwd())
        files = sorted(d.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True) if d.is_dir() else []
        if files:
            return files[0]
    files = list_files(host) if host in SOURCES else []
    return files[0] if files else None


def detect_host():
    if os.environ.get("CLAUDECODE"):
        return "claude-code"
    if any(k.startswith("CODEX_") for k in os.environ):
        return "codex"
    return None


def iso_to_dt(s):
    if not s:
        return None
    try:
        s = s.replace("Z", "+00:00")
        s = re.sub(r"(\.\d{6})\d+", r"\1", s)  # older Pythons accept at most microseconds
        s = re.sub(r"\.(\d{1,2})(?=\D|$)", lambda m: "." + m.group(1).ljust(3, "0"), s)
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def warn(msg):
    print(msg, file=sys.stderr)
