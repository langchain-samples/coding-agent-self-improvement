"""Learned skills: staged drafts, approved installs, and hand edits.

Layout under the ledger home:
    skills/<slug>/meta.json        status, versions, install record
    skills/<slug>/draft/           a staged draft (SKILL.md and any files); edit it freely
    skills/<slug>/versions/vN/     every version that was ever installed

Rules:
- Nothing is installed until `approve`. Drafts can be edited by hand before that.
- Installed copies can be edited by hand at any time. `sync` (run at the start of every
  command) notices, records the edit as a new version by "you", and copies it to the other
  agents. An edit is never overwritten.
- If two installed copies were edited differently, that is a conflict: nothing is copied
  until `resolve` picks one.
- A draft made before a hand edit cannot be approved: re-draft from the current version.
- `lock` stops the agent from drafting changes to a skill.
"""
import difflib
import hashlib
import json
import re
import shutil
from pathlib import Path

from . import config, ledger

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,50}$")
IGNORED = {config.MARKER, ".DS_Store"}


def _base():
    d = config.home() / "skills"
    d.mkdir(parents=True, exist_ok=True)
    return d


def skill_dir(slug):
    return _base() / slug


def name_of(slug, cfg=None):
    return (cfg or config.load())["skill_prefix"] + slug


def dir_hash(d):
    d = Path(d)
    if not d.is_dir():
        return None
    h = hashlib.sha256()
    for f in sorted(p for p in d.rglob("*") if p.is_file() and p.name not in IGNORED):
        h.update(str(f.relative_to(d)).encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()[:16]


def read_meta(slug):
    p = skill_dir(slug) / "meta.json"
    if not p.is_file():
        raise SystemExit("No learned skill '%s'. Run `si.py skills` to list them." % slug)
    return json.loads(p.read_text(encoding="utf-8"))


def write_meta(meta):
    p = skill_dir(meta["slug"]) / "meta.json"
    p.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")


def all_meta():
    out = []
    for p in sorted(_base().glob("*/meta.json")):
        out.append(json.loads(p.read_text(encoding="utf-8")))
    return out


def version_dir(slug, v):
    return skill_dir(slug) / "versions" / ("v%d" % v)


def skill_text(d):
    f = Path(d) / "SKILL.md"
    return f.read_text(encoding="utf-8") if f.is_file() else ""


def frontmatter(text):
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.S)
    if not m:
        return {}
    out = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip().strip("'\"")
    return out


# --------------------------------------------------------------------------
# Drafts
# --------------------------------------------------------------------------
TEMPLATE = """---
name: {name}
description: TODO one sentence: what situation this skill is for, in words that will match the task when it comes up.
---

# {title}

TODO: the instructions, written as what to do, not what went wrong.

## Why this skill exists

Written by coding-agent-self-improvement from weakness {wid}: {summary}
"""


def new_draft(slug, weakness_id, from_installed=True):
    """Create (or return) the staging folder for a draft. Returns its path."""
    if not SLUG.match(slug):
        raise SystemExit("Slug must be lowercase letters, digits and hyphens, e.g. 'run-tests-before-claiming-done'.")
    w = ledger.get_weakness(weakness_id)
    cfg = config.load()
    d = skill_dir(slug)
    meta_p = d / "meta.json"
    if meta_p.is_file():
        meta = read_meta(slug)
        if meta.get("locked"):
            raise SystemExit("%s is locked by you. Unlock it first (`si.py unlock %s`) if you want changes drafted." % (meta["name"], slug))
        if meta.get("conflict"):
            raise SystemExit("%s has an unresolved edit conflict. Resolve it first (`si.py resolve`)." % meta["name"])
    else:
        meta = {"slug": slug, "name": name_of(slug, cfg), "weakness": weakness_id, "status": "draft",
                "version": 0, "versions": [], "created_at": ledger.now(), "locked": False, "conflict": None}
    draft = d / "draft"
    if draft.is_dir() and meta.get("draft_base", 0) != meta["version"]:
        # the installed skill changed (a hand edit) after this draft was made: set it aside, start over
        stale = d / ("draft-stale-v%d" % meta.get("draft_base", 0))
        if stale.exists():
            shutil.rmtree(stale)
        draft.rename(stale)
        print("The installed skill changed since the last draft (now v%d). Started a fresh draft from it; "
              "the old draft is at %s" % (meta["version"], stale))
    if not draft.is_dir():
        if from_installed and meta["version"]:
            shutil.copytree(version_dir(slug, meta["version"]), draft)
        else:
            draft.mkdir(parents=True)
            (draft / "SKILL.md").write_text(TEMPLATE.format(
                name=meta["name"], title=w["title"], wid=w["id"], summary=w["summary"]), encoding="utf-8")
        meta["draft_base"] = meta["version"]
        meta["draft_staged_hash"] = None
        meta["draft_created_at"] = ledger.now()
    if meta["status"] in ("rejected", "retired") or not meta["version"]:
        meta["status"] = "draft"
    write_meta(meta)
    return draft


RESERVED_NAME_WORDS = ("claude", "anthropic")
UNQUOTED_YAML_SPECIAL = re.compile(r"(^[-?:,\[\]{}#&*!|>'\"%@`])|(: )|( #)")


def _raw_frontmatter(text):
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.S)
    if not m:
        return {}
    out = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def validate_draft(meta, draft):
    text = skill_text(draft)
    if not text:
        return "the draft has no SKILL.md"
    fm = frontmatter(text)
    raw_fm = _raw_frontmatter(text)
    if fm.get("name") != meta["name"]:
        return "frontmatter name must be '%s' (found %r)" % (meta["name"], fm.get("name"))
    for word in RESERVED_NAME_WORDS:
        if word in meta["name"]:
            return "skill name cannot contain reserved word %r (rejected by claude.ai/Cowork)" % word
    desc = fm.get("description", "")
    if not desc or desc.startswith("TODO"):
        return "frontmatter needs a real description"
    if len(desc) > 1024:
        return "frontmatter description exceeds 1024 characters"
    if "<" in desc or ">" in desc:
        return "frontmatter description cannot contain '<' or '>' (rejected by claude.ai/Cowork)"
    raw_desc = raw_fm.get("description", "")
    if raw_desc and not ((raw_desc.startswith('"') and raw_desc.endswith('"'))
                         or (raw_desc.startswith("'") and raw_desc.endswith("'"))):
        if UNQUOTED_YAML_SPECIAL.search(raw_desc):
            return "frontmatter description contains YAML characters (such as ': ') and must be quoted"
    if "TODO" in text:
        return "the draft still contains TODO placeholders"
    return None


def stage(slug, note=""):
    """The agent calls this when it has finished writing a draft. Marks it ready for review."""
    meta = read_meta(slug)
    draft = skill_dir(slug) / "draft"
    if not draft.is_dir():
        raise SystemExit("No draft for %s." % slug)
    err = validate_draft(meta, draft)
    if err:
        raise SystemExit("Draft not staged: %s. File: %s" % (err, draft / "SKILL.md"))
    meta["draft_staged_hash"] = dir_hash(draft)
    meta["draft_note"] = note
    meta["draft_staged_at"] = ledger.now()
    write_meta(meta)
    w = ledger.get_weakness(meta["weakness"])
    if w["status"] == "observed":
        ledger.update_weakness(w["id"], {"status": "drafted"})
    ledger.event("draft", "Drafted %s %s" % (meta["name"], "(update)" if meta["version"] else "(new)"),
                 skill=slug, weakness=meta["weakness"])
    return meta


def pending_drafts():
    return [m for m in all_meta() if (skill_dir(m["slug"]) / "draft").is_dir() and m.get("draft_staged_hash")]


def diff(slug):
    meta = read_meta(slug)
    draft = skill_dir(slug) / "draft"
    old = skill_text(version_dir(slug, meta["version"])) if meta["version"] else ""
    new = skill_text(draft)
    return "".join(difflib.unified_diff(
        old.splitlines(True), new.splitlines(True),
        "%s v%d (installed)" % (meta["name"], meta["version"]) if meta["version"] else "(new skill)",
        "%s draft" % meta["name"]))


# --------------------------------------------------------------------------
# Install, edit tracking
# --------------------------------------------------------------------------
def _install_copy(src, dest, meta):
    dest = Path(dest)
    if dest.exists():
        if not (dest / config.MARKER).is_file():
            raise SystemExit("%s already exists and was not installed by this plugin. Pick another slug." % dest)
        shutil.rmtree(dest)
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns(".DS_Store"))
    (dest / config.MARKER).write_text(json.dumps({"slug": meta["slug"], "version": meta["version"],
                                                  "note": "Installed by coding-agent-self-improvement. Edit SKILL.md freely; your edits are kept."}),
                                      encoding="utf-8")


def _new_version(meta, src, author, note):
    v = meta["version"] + 1
    dest = version_dir(meta["slug"], v)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns(*IGNORED))
    meta["version"] = v
    meta["versions"].append({"v": v, "author": author, "at": ledger.now(), "note": note, "hash": dir_hash(dest)})
    return dest


def in_account(meta):
    """True once the skill is in the user's Claude account (uploaded in the Claude app)."""
    return bool((meta.get("account") or {}).get("added_at"))


def installed_paths(meta, cfg=None):
    out = {t: str(p / meta["name"]) for t, p in config.targets(cfg).items()}
    if in_account(meta):
        # The account syncs it into Claude Code already; a local copy would load it twice.
        out.pop("claude-code", None)
    return out


# --------------------------------------------------------------------------
# Claude account (claude.ai, the desktop app, Cowork, and Claude Code through account sync)
# There is no supported upload API, so the user uploads the exported file in the Claude app.
# --------------------------------------------------------------------------
def _text_hash(text):
    norm = "\n".join(line.rstrip() for line in (text or "").strip().splitlines())
    return hashlib.sha256(norm.encode()).hexdigest()[:16]


def current_text(meta):
    return skill_text(version_dir(meta["slug"], meta["version"])) if meta["version"] else ""


def export_dir():
    d = config.home() / "exports" / "claude"
    d.mkdir(parents=True, exist_ok=True)
    return d


def export(meta):
    """Write upload-ready files for the current version: <name>.md (a single-file skill) and
    <name>.zip (the folder at the top level). Returns the .md path."""
    if not meta["version"]:
        return None
    import zipfile
    src = version_dir(meta["slug"], meta["version"])
    md = export_dir() / (meta["name"] + ".md")
    md.write_text(skill_text(src), encoding="utf-8")
    z = export_dir() / (meta["name"] + ".zip")
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(p for p in src.rglob("*") if p.is_file() and p.name not in IGNORED):
            zf.write(f, str(Path(meta["name"]) / f.relative_to(src)))
    write_cowork_folder()
    return md


def cowork_folder(cfg=None):
    raw = (cfg or config.load()).get("cowork_folder")
    return config.expand(raw) if raw else None


SYNC_README = """# Claude learned skills

Written by coding-agent-self-improvement. Each folder is an approved learned skill.
To get them into your Claude account (so Cowork, claude.ai and Claude Code use them), open Cowork
and say "sync my learned skills". It reads SYNC.json and saves every skill marked as needing a sync.

Edit skills on the page (/show-me-what-you-learned) or in ~/.claude/skills or ~/.codex/skills,
not here: this folder is rewritten from the plugin's own records.
"""


def write_cowork_folder():
    """Mirror every installed skill into the visible folder, plus SYNC.json saying which ones the
    Claude account is missing or has an older version of."""
    d = cowork_folder()
    metas = [m for m in all_meta() if m["status"] == "installed" and m["version"]]
    if not d or (not metas and not d.exists()):
        return None
    d.mkdir(parents=True, exist_ok=True)
    entries = []
    names = set()
    for m in metas:
        dest = d / m["name"]
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(version_dir(m["slug"], m["version"]), dest, ignore=shutil.ignore_patterns(*IGNORED))
        names.add(m["name"])
        state = account_state(m)
        entries.append({"name": m["name"], "file": "%s/SKILL.md" % m["name"], "version": m["version"],
                        "needs_sync": state != "added", "state": state})
    for m in all_meta():  # removed locally but still in the account: only the user can delete it there
        if m["status"] == "retired" and in_account(m):
            entries.append({"name": m["name"], "needs_sync": False, "remove_from_account": True})
    for old in d.iterdir():  # skills that were removed
        if old.is_dir() and old.name.startswith(config.load()["skill_prefix"]) and old.name not in names:
            shutil.rmtree(old)
    (d / "SYNC.json").write_text(json.dumps({"updated_at": ledger.now(), "skills": entries}, indent=2), encoding="utf-8")
    (d / "README.md").write_text(SYNC_README, encoding="utf-8")
    return d


def account_state(meta):
    """not-added | added | changed (edited or updated since it was added to the account)."""
    a = meta.get("account") or {}
    if not a.get("added_at"):
        return "not-added"
    return "added" if a.get("hash") == _text_hash(current_text(meta)) else "changed"


def mark_added(slug, how="you"):
    meta = read_meta(slug)
    if meta["status"] == "installed":
        meta = _settle(slug)  # a hand edit in the Claude Code copy must be kept before that copy goes
    if meta["status"] != "installed":
        raise SystemExit("%s isn't approved yet. Approve it before adding it to your Claude account." % meta["name"])
    first = not in_account(meta)
    meta["account"] = {"added_at": ledger.now(), "hash": _text_hash(current_text(meta)), "version": meta["version"], "how": how}
    cc = (meta.get("targets") or {}).pop("claude-code", None)
    if cc and Path(cc).is_dir() and (Path(cc) / config.MARKER).is_file():
        shutil.rmtree(cc)  # Claude Code now gets it from the account
    write_meta(meta)
    ledger.event("account", "%s %s to your Claude account" % ("Added" if first else "Updated", meta["name"]),
                 skill=slug, how=how)
    write_cowork_folder()
    return meta


def mark_not_added(slug):
    meta = read_meta(slug)
    if meta["status"] != "installed":
        raise SystemExit("%s isn't installed." % meta["name"])
    meta = _settle(slug)
    meta.pop("account", None)
    paths = installed_paths(meta)
    if meta["status"] == "installed" and "claude-code" in paths:
        p = Path(paths["claude-code"])
        p.parent.mkdir(parents=True, exist_ok=True)
        _install_copy(version_dir(slug, meta["version"]), p, meta)
        meta.setdefault("targets", {})["claude-code"] = str(p)
    write_meta(meta)
    ledger.event("account", "%s is no longer marked as in your Claude account" % meta["name"], skill=slug)
    write_cowork_folder()
    return meta


def _account_manifests():
    try:
        from . import sources
        roots = sources.cowork_roots()
    except Exception:  # noqa: BLE001
        roots = []
    return [m for r in roots for m in r.glob("skills-plugin/*/*/manifest.json")]


def _account_cache():
    """{name: text hash or None} for skills the Claude desktop app has synced from the account."""
    out = {}
    for m in _account_manifests():
        try:
            d = json.loads(m.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for sk in d.get("skills") or []:
            name = sk.get("name")
            if not name or sk.get("enabled") is False:
                continue
            f = m.parent / "skills" / name / "SKILL.md"
            out[name] = _text_hash(f.read_text(encoding="utf-8", errors="replace")) if f.is_file() else None
    return out


def detect_account():
    """Notice skills the user uploaded, using the desktop app's local copy of account skills."""
    cache = _account_cache()
    msgs = []
    can_see_account = bool(_account_manifests())
    for meta in all_meta():
        if meta["status"] == "retired" and in_account(meta) and can_see_account and meta["name"] not in cache:
            meta.pop("account", None)  # the user deleted it from the account, as SYNC.json asked
            write_meta(meta)
            ledger.event("account", "%s is gone from your Claude account" % meta["name"], skill=meta["slug"])
            msgs.append("%s is gone from your Claude account." % meta["name"])
            continue
        if meta["status"] != "installed" or meta["name"] not in cache:
            continue
        h, cur = cache[meta["name"]], _text_hash(current_text(meta))
        if not in_account(meta):
            mark_added(meta["slug"], how="detected")
            msgs.append("%s is in your Claude account; Claude Code now gets it from there." % meta["name"])
        elif h and h == cur and meta["account"].get("hash") != cur:
            mark_added(meta["slug"], how="detected")
            msgs.append("Your Claude account has the latest %s." % meta["name"])
    return msgs


def approve(slug, note="", force=False):
    sync()
    meta = read_meta(slug)
    draft = skill_dir(slug) / "draft"
    if not draft.is_dir():
        raise SystemExit("No draft for %s." % slug)
    if meta.get("conflict"):
        raise SystemExit("Resolve the edit conflict on %s first." % meta["name"])
    if meta.get("draft_base", 0) != meta["version"] and not force:
        raise SystemExit(
            "%s changed since this draft was made (now v%d, draft based on v%d), probably your own edit. "
            "Re-draft from the current version so your edit is kept, or pass --force to replace it."
            % (meta["name"], meta["version"], meta.get("draft_base", 0)))
    err = validate_draft(meta, draft)
    if err:
        raise SystemExit("Cannot approve: %s" % err)
    cfg = config.load()
    paths = installed_paths(meta, cfg)
    if not paths and not in_account(meta) and not cowork_folder(cfg):
        raise SystemExit("No install target found (no ~/.claude, Codex home, or cowork_folder). Check config.json.")
    taken = [p for p in paths.values() if Path(p).exists() and not (Path(p) / config.MARKER).is_file()]
    if taken:  # check every target before copying anything, so a failure never leaves a half install
        raise SystemExit("%s already exists and was not installed by this plugin. Pick another slug." % taken[0])
    edited = meta.get("draft_staged_hash") and dir_hash(draft) != meta["draft_staged_hash"]
    author = "agent + your edits" if edited else "agent"
    first = not meta["version"]
    vdir = _new_version(meta, draft, author, note or meta.get("draft_note", ""))
    for t, p in paths.items():
        Path(p).parent.mkdir(parents=True, exist_ok=True)
        _install_copy(vdir, p, meta)
    meta.update(status="installed", installed_hash=dir_hash(vdir), targets=paths, conflict=None,
                last_installed_at=ledger.now())
    meta.setdefault("installed_at", ledger.now())
    for k in ("draft_base", "draft_staged_hash", "draft_note", "draft_staged_at", "draft_created_at"):
        meta.pop(k, None)
    shutil.rmtree(draft)
    write_meta(meta)
    export(meta)
    ws = ledger.weaknesses()
    for w in ws:
        if w["id"] == meta["weakness"]:
            w["skill"] = slug
            w["status"] = "active"
    ledger.save_weaknesses(ws)
    ledger.event("install", "%s %s (v%d)" % ("Installed" if first else "Updated", meta["name"], meta["version"]),
                 skill=slug, weakness=meta["weakness"], author=author)
    return meta


def reject(slug, reason=""):
    meta = read_meta(slug)
    draft = skill_dir(slug) / "draft"
    if draft.is_dir():
        shutil.rmtree(draft)
    for k in ("draft_base", "draft_staged_hash", "draft_note", "draft_staged_at", "draft_created_at"):
        meta.pop(k, None)
    if not meta["version"]:
        meta["status"] = "rejected"
    meta.setdefault("rejections", []).append({"at": ledger.now(), "reason": reason})
    write_meta(meta)
    ledger.event("reject", "Rejected a draft of %s%s" % (meta["name"], ": " + reason if reason else ""), skill=slug)
    return meta


def retire(slug, reason=""):
    meta = read_meta(slug)
    for p in (meta.get("targets") or {}).values():
        p = Path(p)
        if p.is_dir() and (p / config.MARKER).is_file():
            shutil.rmtree(p)
    meta["status"] = "retired"
    meta["retired_at"] = ledger.now()
    write_meta(meta)
    ws = ledger.weaknesses()
    for w in ws:
        if w.get("skill") == slug:
            w["status"] = "observed"
    ledger.save_weaknesses(ws)
    ledger.event("retire", "Removed %s%s" % (meta["name"], ": " + reason if reason else ""), skill=slug)
    write_cowork_folder()
    return meta


def set_lock(slug, locked):
    meta = read_meta(slug)
    meta["locked"] = locked
    write_meta(meta)
    ledger.event("lock", "%s %s" % ("Locked" if locked else "Unlocked", meta["name"]), skill=slug)
    return meta


def sync():
    """Notice hand edits and deletions of installed skills, then uploads to the Claude account.
    Hand edits are recorded first, so nothing that removes a local copy can lose one."""
    msgs = []
    for meta in all_meta():
        m = _sync_one(meta)
        if m:
            msgs.append(m)
    msgs += detect_account()
    write_cowork_folder()
    return msgs


def _sync_one(meta):
    """Record a pending hand edit (or deletion, or conflict) of one installed skill. Returns a message or None."""
    if meta["status"] != "installed":
        return None
    paths = {t: Path(p) for t, p in (meta.get("targets") or {}).items()}
    hashes = {t: dir_hash(p) for t, p in paths.items()}
    present = {t: h for t, h in hashes.items() if h}
    if not present and (in_account(meta) or not paths):
        return None  # lives in the Claude account or Cowork folder only: nothing local to compare
    if not present:
        meta["status"] = "retired"
        meta["retired_at"] = ledger.now()
        write_meta(meta)
        ws = ledger.weaknesses()
        for w in ws:
            if w.get("skill") == meta["slug"]:
                w["status"] = "observed"
        ledger.save_weaknesses(ws)
        ledger.event("retire", "You deleted %s; marked it removed" % meta["name"], skill=meta["slug"], author="you")
        return "%s: you deleted it everywhere, so it is marked removed." % meta["name"]
    changed = {t: h for t, h in present.items() if h != meta["installed_hash"]}
    if not changed:
        return None
    if len(set(changed.values())) > 1:
        if meta.get("conflict") != changed:
            meta["conflict"] = changed
            write_meta(meta)
            ledger.event("conflict", "%s was edited differently in %s" % (meta["name"], " and ".join(sorted(changed))),
                         skill=meta["slug"])
        return ("%s: edited differently in %s. Run `si.py resolve %s --keep <%s>`."
                % (meta["name"], ", ".join(sorted(changed)), meta["slug"], "|".join(sorted(changed))))
    src_target = sorted(changed)[0]
    _record_edit(meta, paths, src_target)
    return ("%s: kept your edit (now v%d) and copied it to %s."
            % (meta["name"], meta["version"], ", ".join(t for t in paths if t != src_target) or "no other agents"))


def _settle(slug):
    """Record any pending hand edit of this skill before touching its copies; refuse on a conflict."""
    _sync_one(read_meta(slug))
    meta = read_meta(slug)
    if meta.get("conflict"):
        raise SystemExit("%s has copies edited differently; resolve that first (`si resolve %s --keep ...`)."
                         % (meta["name"], slug))
    return meta


def _record_edit(meta, paths, src_target):
    vdir = _new_version(meta, paths[src_target], "you", "edited by hand in %s" % src_target)
    for t, p in paths.items():
        if t != src_target and p.is_dir():
            _install_copy(vdir, p, meta)
    (paths[src_target] / config.MARKER).write_text(json.dumps({"slug": meta["slug"], "version": meta["version"]}), encoding="utf-8")
    meta["installed_hash"] = dir_hash(vdir)
    meta["conflict"] = None
    write_meta(meta)
    export(meta)
    ledger.event("edit", "You edited %s (v%d)" % (meta["name"], meta["version"]), skill=meta["slug"], author="you")


def resolve(slug, keep):
    meta = read_meta(slug)
    paths = {t: Path(p) for t, p in (meta.get("targets") or {}).items()}
    if keep not in paths or not paths[keep].is_dir():
        raise SystemExit("--keep must be one of: %s" % ", ".join(t for t, p in paths.items() if p.is_dir()))
    _record_edit(meta, paths, keep)
    return meta


def save_user_edit(slug, text, note="edited on the page"):
    """Record the user's own edit of an installed skill as a new version by "you" and copy it to
    every local install. Works even when the only copy is in the Claude account."""
    meta = read_meta(slug)
    if meta["status"] != "installed":
        raise SystemExit("%s isn't installed." % meta["name"])
    meta = _settle(slug)  # keep any hand edit made in a local copy before this edit replaces it
    if _text_hash(text) == _text_hash(current_text(meta)):
        return meta  # nothing changed: no new version
    tmp = skill_dir(slug) / "edit-tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(version_dir(slug, meta["version"]), tmp)
    (tmp / "SKILL.md").write_text(text, encoding="utf-8")
    vdir = _new_version(meta, tmp, "you", note)
    shutil.rmtree(tmp)
    paths = installed_paths(meta)
    for t, p in paths.items():
        Path(p).parent.mkdir(parents=True, exist_ok=True)
        _install_copy(vdir, p, meta)
    meta.update(targets=paths, installed_hash=dir_hash(vdir))
    write_meta(meta)
    export(meta)
    ledger.event("edit", "You edited %s (v%d)" % (meta["name"], meta["version"]), skill=slug, author="you")
    return meta
