"""Paths and settings. Everything the plugin learns lives in one folder outside any repo,
because it holds quotes from private sessions."""
import json
import os
from pathlib import Path

LIB = Path(__file__).resolve().parent.parent
VENDOR_SCRIPT = LIB / "vendor" / "agent-trace-analyzer" / "scripts" / "analyze_traces.py"
STEERING_QUESTIONS = LIB / "questions" / "steering.json"
UI_TEMPLATE = LIB / "ui" / "template.html"
UI_SETUP_TEMPLATE = LIB / "ui" / "setup.html"

MARKER = ".self-improvement.json"  # written into every skill folder this plugin installs

DEFAULTS = {
    # Where approved skills are installed. A target is used only if its agent's home exists.
    "targets": {
        "claude-code": "${CLAUDE_CONFIG_DIR}/skills",
        "codex": "${CODEX_HOME}/skills",
    },
    # A visible copy of approved skills that Cowork can be given access to (Cowork can't see hidden folders
    # reliably). The sync-learned-skills skill reads it there and saves each skill to the Claude account.
    "cowork_folder": "~/Documents/Claude learned skills",
    # Automatically sync cloud Cowork sessions from signed-in Claude Desktop (macOS & Windows) before scans.
    "cowork_cloud": True,
    "skill_prefix": "learned-",
    "min_sessions_for_skill": 2,   # a weakness seen in fewer sessions stays "observed"
    "min_after_sessions": 10,      # sessions needed after install before a verdict
    "improving_drop": 0.3,         # relative drop in rate that counts as "working"
    "scan_concurrency": 8,         # concurrent raven-1 requests per analyzer run
    "large_session_mb": 5.0,       # sessions larger than this run second, chunked by --turns
    "large_session_turns": 10,     # turns per segment for oversized sessions
    "no_thinking": False,          # pass --no-thinking to shrink reasoning-heavy transcripts
}


def home():
    p = Path(os.environ.get("SELF_IMPROVE_HOME") or "~/.coding-agent-self-improvement").expanduser()
    p.mkdir(parents=True, exist_ok=True)
    return p


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser()


def claude_home():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()


def load():
    cfg = json.loads(json.dumps(DEFAULTS))
    f = home() / "config.json"
    if f.is_file():
        user = json.loads(f.read_text())
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return cfg


def expand(path):
    path = path.replace("${CODEX_HOME}", str(codex_home())).replace("${CLAUDE_CONFIG_DIR}", str(claude_home()))
    return Path(os.path.expandvars(path)).expanduser()


def targets(cfg=None):
    """{name: Path} for every install target whose agent is present on this machine."""
    cfg = cfg or load()
    present = {"claude-code": claude_home().is_dir(), "codex": codex_home().is_dir()}
    out = {}
    for name, raw in cfg["targets"].items():
        if raw and present.get(name, True):
            out[name] = expand(raw)
    return out


def save_user_config(updates):
    """Merge `updates` into `<home>/config.json` atomically."""
    f = home() / "config.json"
    cur = {}
    if f.is_file():
        try:
            loaded = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cur = loaded
        except (OSError, ValueError):
            cur = {}
    for k, v in (updates or {}).items():
        if v is None:
            cur.pop(k, None)
        else:
            cur[k] = v
    tmp = home() / "config.json.tmp"
    tmp.write_text(json.dumps(cur, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(f))
    return cur


def _read_key_file(filename):
    f = home() / filename
    if f.is_file():
        try:
            if f.stat().st_mode & 0o077:
                os.chmod(f, 0o600)  # keep it private to the user
        except OSError:
            pass
        k = f.read_text(encoding="utf-8").strip()
        if k:
            return k, str(f)
    return None, None


def _write_key_file(filename, key):
    target = home() / filename
    tmp = home() / (filename + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(key + "\n")
    os.chmod(str(tmp), 0o600)
    os.replace(str(tmp), str(target))
    return target


def openrouter_key():
    """(key, where) from the environment, else from <home>/openrouter.key (never printed)."""
    k = os.environ.get("OPENROUTER_API_KEY")
    if k and k.strip():
        return k.strip(), "environment"
    return _read_key_file("openrouter.key")


def langsmith_key():
    """(key, where) from LANGSMITH_API_KEY / LANGSMITH_GATEWAY_API_KEY, else <home>/langsmith.key."""
    for env_name in ("LANGSMITH_GATEWAY_API_KEY", "LANGSMITH_API_KEY"):
        k = os.environ.get(env_name)
        if k and k.strip():
            return k.strip(), "environment"
    return _read_key_file("langsmith.key")


def langsmith_workspace_id():
    """Optional LangSmith workspace ID for multi-workspace service keys (X-Tenant-Id)."""
    for env_name in ("LANGSMITH_WORKSPACE_ID", "LANGSMITH_TENANT_ID"):
        v = os.environ.get(env_name)
        if v and v.strip():
            return v.strip()
    v = load().get("langsmith_workspace_id")
    return v.strip() if isinstance(v, str) and v.strip() else None


def key_problem(key):
    """Why a value cannot be an OpenRouter API key, or None. Checked before anything is sent."""
    if not key:
        return "it is empty"
    if any(c.isspace() for c in key) or any(c in key for c in "\"'="):
        return "it contains spaces, quotes or '=' (the clipboard probably held something else)"
    if not key.startswith("sk-or-"):
        return "it does not start with sk-or- like OpenRouter keys do"
    return None


def langsmith_key_problem(key):
    """Why a value cannot be a LangSmith API key, or None."""
    if not key:
        return "it is empty"
    if any(c.isspace() for c in key) or any(c in key for c in "\"'="):
        return "it contains spaces, quotes or '=' (the clipboard probably held something else)"
    if not key.startswith("lsv2_"):
        return "it does not start with lsv2_ like LangSmith API keys do"
    return None


def detect_key_provider(key):
    """Return 'langsmith', 'openrouter', or None based on key prefix."""
    k = (key or "").strip()
    if k.startswith("lsv2_"):
        return "langsmith"
    if k.startswith("sk-or-"):
        return "openrouter"
    return None


def raven_credentials():
    """Resolve the active raven-1 provider & key.

    Returns dict(provider, key, where, workspace_id, problem).
    Supports both OpenRouter (`sk-or-...`) and LangSmith LLM Gateway (`lsv2_...`).
    """
    cfg = load()
    pref = cfg.get("raven_provider")
    or_key, or_where = openrouter_key()
    ls_key, ls_where = langsmith_key()
    or_prob = key_problem(or_key) if or_key else None
    ls_prob = langsmith_key_problem(ls_key) if ls_key else None

    candidates = []
    if or_key:
        candidates.append(("openrouter", or_key, or_where, or_prob, None))
    if ls_key:
        candidates.append(("langsmith", ls_key, ls_where, ls_prob, langsmith_workspace_id()))

    if not candidates:
        return {"provider": None, "key": None, "where": None, "workspace_id": None, "problem": None}

    valid = [c for c in candidates if c[3] is None]
    if valid:
        # Prefer explicit saved provider preference when valid; otherwise prefer environment over file.
        if pref in ("openrouter", "langsmith"):
            for c in valid:
                if c[0] == pref:
                    return {"provider": c[0], "key": c[1], "where": c[2], "workspace_id": c[4], "problem": None}
        for c in valid:
            if c[2] == "environment":
                return {"provider": c[0], "key": c[1], "where": c[2], "workspace_id": c[4], "problem": None}
        c = valid[0]
        return {"provider": c[0], "key": c[1], "where": c[2], "workspace_id": c[4], "problem": None}

    # Only invalid key(s) present: report the first problem.
    c = candidates[0]
    return {"provider": c[0], "key": c[1], "where": c[2], "workspace_id": c[4], "problem": c[3]}


def save_openrouter_key(key):
    """Validate and atomically write `<home>/openrouter.key` with 0600 permissions. Returns Path."""
    key = (key or "").strip()
    bad = key_problem(key)
    if bad:
        raise ValueError(bad)
    target = _write_key_file("openrouter.key", key)
    save_user_config({"raven_provider": "openrouter"})
    return target


def save_langsmith_key(key, workspace_id=None):
    """Validate and atomically write `<home>/langsmith.key` with 0600 permissions. Returns Path."""
    key = (key or "").strip()
    bad = langsmith_key_problem(key)
    if bad:
        raise ValueError(bad)
    target = _write_key_file("langsmith.key", key)
    updates = {"raven_provider": "langsmith"}
    if workspace_id is not None:
        ws = workspace_id.strip() if isinstance(workspace_id, str) else ""
        updates["langsmith_workspace_id"] = ws or None
    save_user_config(updates)
    return target


def save_api_key(key, provider=None, workspace_id=None):
    """Save either an OpenRouter (`sk-or-...`) or LangSmith (`lsv2_...`) key. Returns (provider, Path)."""
    raw = (key or "").strip()
    prov = (provider or "").strip().lower()
    if prov in ("", "auto"):
        prov = detect_key_provider(raw)
        if not prov:
            raise ValueError(
                "it does not start with sk-or- (OpenRouter) or lsv2_ (LangSmith)"
            )
    if prov == "langsmith":
        return "langsmith", save_langsmith_key(raw, workspace_id=workspace_id)
    if prov == "openrouter":
        return "openrouter", save_openrouter_key(raw)
    raise ValueError("unknown provider %r (expected 'openrouter' or 'langsmith')" % prov)
