"""Render the ledger as one self-contained local HTML page (/show-me-what-you-learned).

The page is written for someone who has never seen this tool: plain words first, technical
details only inside a "Details" disclosure. It holds quotes from private sessions, so it is
written under the ledger home, never into a repo, and it loads nothing from the network."""
import json
import math
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

from . import config, ledger, skillstore, sources

SOURCE_NAMES = {
    "claude-code": "Claude Code",
    "codex": "Codex",
    "cowork": "Cowork",
    "cowork-cloud": "Cowork (cloud)",
}
TARGET_NAMES = {"claude-code": "Claude Code", "codex": "Codex"}
HALF_LIFE_DAYS = 14.0
WHY_HEADING = re.compile(r"^(#{1,6})\s+why this skill exists\s*$", re.I)


def _measurements():
    try:
        from . import measure
    except ImportError:
        return {"computed_at": None, "weaknesses": {}}
    try:
        m = measure.latest() or {}
    except Exception as e:  # a broken measurement file must not break the page
        print("measurement unavailable: %s" % e, file=sys.stderr)
        return {"computed_at": None, "weaknesses": {}}
    return {"computed_at": m.get("computed_at"), "weaknesses": m.get("weaknesses") or {}}


def _days_ago(iso):
    dt = sources.iso_to_dt(iso)
    if not dt:
        return None
    return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0)


def _sentence(s):
    s = (s or "").strip()
    return s[:1].upper() + s[1:] if s else s


def instruction(text):
    """{description, body} from a SKILL.md: frontmatter description, and the body without
    frontmatter or the "Why this skill exists" section (that is for the details view)."""
    if not text:
        return None
    desc = skillstore.frontmatter(text).get("description", "")
    body = re.sub(r"^---\s*\n.*?\n---\s*\n", "", text, count=1, flags=re.S)
    out, skip_level = [], None
    for line in body.splitlines():
        m = re.match(r"^(#{1,6})\s+", line)
        if skip_level is not None:
            if m and len(m.group(1)) <= skip_level:
                skip_level = None
            else:
                continue
        w = WHY_HEADING.match(line)
        if w:
            skip_level = len(w.group(1))
            continue
        out.append(line)
    return {"description": _sentence(desc), "body": "\n".join(out).strip()}


def editable(text):
    """What the editor shows: the description and the FULL body (including the why section)."""
    if not text:
        return None
    body = re.sub(r"^---\s*\n.*?\n---\s*\n", "", text, count=1, flags=re.S).strip()
    return {"description": skillstore.frontmatter(text).get("description", ""), "body": body}


def _account(meta):
    """Whether the skill is in the user's Claude account, and the file to upload if it isn't."""
    state = skillstore.account_state(meta)
    path = skillstore.export_dir() / (meta["name"] + ".md")
    if state != "added" or not path.is_file():
        path = skillstore.export(meta) or path  # keep the upload file current with the installed version
    return {"state": state, "file": str(path)}


def _versions(meta):
    by = {"agent": "the agent", "you": "you", "agent + your edits": "the agent, edited by you"}
    return [{"v": v.get("v"), "by": by.get(v.get("author"), v.get("author")), "at": v.get("at")}
            for v in meta.get("versions") or []]


def _status(w, meta, draft, m):
    if w.get("status") == "retired":
        return "retired"
    if meta and meta.get("conflict"):
        return "conflict"
    if draft:
        return "draft"
    if meta and meta.get("status") == "installed":
        verdict = (m or {}).get("verdict")
        if verdict == "improving":
            return "working"
        if verdict == "not-improving":
            return "not-working"
        return "measuring"
    return "no-skill"


def _draft(meta):
    d = skillstore.skill_dir(meta["slug"]) / "draft"
    if d.is_dir() and meta.get("draft_staged_hash"):
        text = skillstore.skill_text(d)
        return {"path": str(d / "SKILL.md"), "kind": "update" if meta.get("version") else "new",
                "instruction": instruction(text), "edit": editable(text)}
    return None


def _pick_meta(metas, w):
    if w.get("skill"):
        for m in metas:
            if m["slug"] == w["skill"]:
                return m
    best = None
    for m in metas:
        if m.get("weakness") != w["id"]:
            continue
        if best is None or (best.get("status") in ("rejected", "retired") and m.get("status") not in ("rejected", "retired")):
            best = m
    return best


def _history(evs, metas, titles):
    """Activity log in plain sentences."""
    lesson_of = {m["slug"]: titles.get(m.get("weakness")) for m in metas}

    def lesson(e):
        t = lesson_of.get(e.get("skill")) or titles.get(e.get("weakness"))
        return "“%s”" % t if t else "a lesson"

    out = []
    for e in evs:
        k, txt = e.get("kind"), e.get("text") or ""
        if k == "scan":
            m = re.search(r"from (.*?):", txt)
            names = [SOURCE_NAMES.get(x.strip(), x.strip()) for x in m.group(1).split(",")] if m else []
            s = "Studied your sessions" + (" in " + _join(names) if names else "")
        elif k == "capture":
            s = "Looked back at a conversation you flagged"
        elif k == "weakness":
            s = ("Stopped tracking " if txt.startswith("Retired") else "Noticed a new lesson: ") + lesson(e)
        elif k == "verdict":
            s = "%s is fixed" % lesson(e) if "working" in txt and "not" not in txt else "%s is not fixed yet" % lesson(e)
        elif k == "draft":
            s = ("Suggested a change to the instruction for %s" if "(update)" in txt else "Wrote a new instruction for %s") % lesson(e)
        elif k == "install":
            s = ("You approved the new instruction for %s" if txt.startswith("Installed") else "You approved a change for %s") % lesson(e)
        elif k == "reject":
            s = "You turned down an instruction for %s" % lesson(e)
        elif k == "retire":
            s = ("You deleted the instruction for %s" if e.get("author") == "you" else "Removed the instruction for %s") % lesson(e)
        elif k == "draft-edit":
            s = "You edited the suggested instruction for %s" % lesson(e)
        elif k == "edit":
            s = "You edited the instruction for %s" % lesson(e)
        elif k == "conflict":
            s = "The instruction for %s was edited in two different ways" % lesson(e)
        elif k == "account":
            if "no longer" in txt:
                s = "Marked the instruction for %s as not in your Claude account" % lesson(e)
            elif txt.startswith("Updated"):
                s = "Your Claude account has the new version of the instruction for %s" % lesson(e)
            elif e.get("how") == "detected":
                s = "Noticed the instruction for %s in your Claude account" % lesson(e)
            else:
                s = "Added the instruction for %s to your Claude account" % lesson(e)
        elif k == "lock":
            s = ("You locked the instruction for %s" if txt.startswith("Locked") else "You unlocked the instruction for %s") % lesson(e)
        else:
            s = re.sub(r"\blearned-[a-z0-9-]+", "an instruction", txt)
        out.append({"at": e.get("at"), "text": s})
    return out


def _join(names):
    names = [n for n in names if n]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def build_data():
    cfg = config.load()
    need = cfg.get("min_after_sessions", 10)
    meas = _measurements()
    metas = skillstore.all_meta()
    sess = ledger.sessions()
    per_source = {}
    for v in sess.values():
        s = v.get("source") or "claude-code"
        per_source[s] = per_source.get(s, 0) + 1
    order = [s for s in ("claude-code", "codex", "cowork", "cowork-cloud") if per_source.get(s)] + \
            [s for s in per_source if s not in SOURCE_NAMES]

    all_w = ledger.weaknesses()
    titles = {w["id"]: _sentence(w.get("title")) for w in all_w}
    lessons, retired, review = [], [], []
    for w in all_w:
        title = titles[w["id"]]
        if w.get("status") == "retired":
            retired.append({"title": title})
            continue
        sigs = sorted(ledger.weakness_signals(w["id"]), key=lambda s: s.get("start") or "", reverse=True)
        quotes = []
        for s in sigs:
            q = next(iter(s.get("quotes") or []), None)
            if q and q.get("quote"):
                quotes.append({"text": q["quote"], "from_user": q.get("role") == "user",
                               "source": SOURCE_NAMES.get(s.get("source"), s.get("source")),
                               "date": q.get("timestamp") or s.get("start")})
            if len(quotes) >= 2:
                break
        meta = _pick_meta(metas, w)
        draft = _draft(meta) if meta else None
        m = meas["weaknesses"].get(w["id"])
        status = _status(w, meta, draft, m)
        installed = installed_edit = account = None
        if meta and meta.get("status") == "installed" and meta.get("version"):
            text = skillstore.skill_text(skillstore.version_dir(meta["slug"], meta["version"]))
            installed, installed_edit = instruction(text), editable(text)
            account = _account(meta)
        after_n = ((m or {}).get("after") or {}).get("n") or 0
        hit = {(s.get("source"), s.get("session")) for s in sigs}
        last_seen = max((s.get("start") for s in sigs if s.get("start")), default=None)
        days = _days_ago(last_seen)
        recency = math.pow(0.5, days / HALF_LIFE_DAYS) if days is not None else 0.25
        details = {
            "question": (w.get("question") or {}).get("instructions"),
            "name": meta.get("name") if meta else None,
            "paths": [{"agent": TARGET_NAMES.get(t, t), "path": p} for t, p in ((meta or {}).get("targets") or {}).items()]
            if meta and meta.get("status") == "installed" else [],
            "versions": _versions(meta) if meta else [],
            "locked": bool(meta and meta.get("locked")),
        }
        lesson = {
            "id": w["id"], "slug": meta["slug"] if meta else None, "title": title, "summary": _sentence(w.get("summary")),
            "status": status, "attention": status in ("draft", "conflict"),
            "checks_left": max(0, need - after_n) if status == "measuring" else 0,
            "score": round(max(len(hit), 1) * recency, 4),
            "seen_in": len(hit), "quotes": quotes,
            "instruction": installed, "draft": draft["instruction"] if draft else None,
            "edit": installed_edit if not (meta and meta.get("conflict")) else None,
            "account": account,
            "measure": m, "details": details,
        }
        lessons.append(lesson)
        if draft or (meta and meta.get("conflict")):
            item = {"lesson": title, "slug": meta["slug"], "kind": "conflict" if meta.get("conflict") else draft["kind"]}
            if item["kind"] == "conflict":
                item["keep"] = [{"agent": TARGET_NAMES.get(t, t),
                                 "phrase": "resolve %s keeping the %s copy" % (meta["name"], t)} for t in sorted(meta["conflict"])]
            else:
                item.update(description=(draft["instruction"] or {}).get("description"),
                            approve="approve %s" % meta["name"], reject="reject %s" % meta["name"], path=draft["path"],
                            edit=draft["edit"])
            review.append(item)
    lessons.sort(key=lambda x: (not x["attention"], -x["score"]))

    history = _history(ledger.events()[-20:][::-1], metas, titles)
    return {
        "generated_at": ledger.now(),
        "sessions": sum(per_source.values()),
        "sources": [SOURCE_NAMES.get(s, s) for s in order],
        "counts": {
            "lessons": len(lessons),
            "working": sum(1 for x in lessons if x["status"] == "working"),
            "checking": sum(1 for x in lessons if x["status"] == "measuring"),
            "waiting": len(review),
            "not_in_account": sum(1 for x in lessons if x["account"] and x["account"]["state"] != "added"),
        },
        "cowork_folder": str(skillstore.cowork_folder() or ""),
        "review": review,
        "lessons": lessons,
        "retired": retired,
        "history": history,
    }


def _embed(data):
    s = json.dumps(data, ensure_ascii=False)
    return s.replace("</", "<\\/").replace("<!--", "\\u003c!--")


def page_html(server=None):
    """The page as HTML. `server` ({"token": ...}) turns on editing; None is the read-only file."""
    data = build_data()
    data["server"] = server
    return config.UI_TEMPLATE.read_text(encoding="utf-8").replace("__DATA_JSON__", _embed(data), 1)


def render(open_browser=False):
    html = page_html(None)
    out = config.home() / "ui" / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    if open_browser:
        _open(out)
    print(out)
    return out


def open_url(target):
    """Open a file path or URL in the default browser; never raises."""
    _open(target)


def _open(path):
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif os.name == "nt":
            os.startfile(str(path))  # noqa: windows only (URLs work too)
        else:
            subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        print("Could not open a browser (%s). Open this file yourself:" % e, file=sys.stderr)
