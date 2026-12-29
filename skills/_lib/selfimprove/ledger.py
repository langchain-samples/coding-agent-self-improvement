"""The ledger: signals (raven-1 answers that flag a problem), weaknesses (groups of signals the
agent named), and an activity log. Signals are rebuilt from raven-1 output files on every
ingest; the agent's decisions about them (assignments, dismissals) are stored separately so
a rebuild never loses them."""
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from . import config, sources

# choice answers that count as a problem
FLAG_CHOICES = {"skill_correction": {"agent_deviated", "skill_wrong_or_incomplete"}}
WEAKNESS_QID = re.compile(r"^W-\d{3,}$")
BATCH_SIZE = 10  # raven-1 takes at most 10 questions per request


def now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _path(name):
    return config.home() / name


def read_json(name, default):
    p = _path(name)
    if not p.is_file():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


def write_json(name, data):
    p = _path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def read_jsonl(path):
    path = Path(path)
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def event(kind, text, **extra):
    p = _path("events.jsonl")
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(dict(at=now(), kind=kind, text=text, **extra), ensure_ascii=False) + "\n")


def events():
    return read_jsonl(_path("events.jsonl"))


# --------------------------------------------------------------------------
# raven-1 output files
# --------------------------------------------------------------------------
def raven_dir(source):
    d = config.home() / "raven" / source
    d.mkdir(parents=True, exist_ok=True)
    return d


def raven_records(kind_prefix):
    """All records from raven output files whose name starts with kind_prefix, every source."""
    out = []
    base = config.home() / "raven"
    if not base.is_dir():
        return out
    for f in sorted(base.glob("*/%s*.jsonl" % kind_prefix)):
        for r in read_jsonl(f):
            if "answers" in r:
                r["_origin"] = f.stem.split("-")[0]  # detect | capture | measure
                r["_source"] = sources.source_of(r.get("file", "")) if r.get("file") else f.parent.name
                out.append(r)
    return out


# --------------------------------------------------------------------------
# Sessions: start time, project, title (cached; transcripts can be deleted later)
# --------------------------------------------------------------------------
def sessions():
    return read_json("sessions.json", {})


def session_key(source, session_id):
    return "%s:%s" % (source, session_id)


def remember_sessions(records):
    cache = sessions()
    changed = False
    for r in records:
        k = session_key(r["_source"], r["session"])
        f = r.get("file")
        if k in cache and cache[k].get("end") and f and Path(f).is_file():
            mt = datetime.fromtimestamp(Path(f).stat().st_mtime, timezone.utc).isoformat()
            if mt == cache[k]["end"]:
                continue
        if f and Path(f).is_file():
            facts = sources.session_facts(f)
            facts["project"] = facts.get("project") or r.get("project")
            cache[k] = facts
            changed = True
        elif k not in cache:
            cache[k] = {"source": r["_source"], "file": f, "project": r.get("project")}
            changed = True
    if changed:
        write_json("sessions.json", cache)
    return cache


# --------------------------------------------------------------------------
# Signals
# --------------------------------------------------------------------------
def is_flagged(qid, v):
    if "noul" in v:
        return v["noul"] > 0.5
    if "choice" in v:
        return v["choice"] in FLAG_CHOICES.get(qid, set())
    return False


_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]{16,}|"
    r"AIza[0-9A-Za-z_-]{30,}|xox[baprs]-[0-9A-Za-z-]{10,})"
)


def _extract_jsonl_line_text(file_path, lineno):
    if not file_path or not lineno or lineno < 1:
        return ""
    p = Path(file_path)
    if not p.is_file():
        return ""
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            raw = None
            for idx, line in enumerate(f, 1):
                if idx == lineno:
                    raw = line
                    break
        if not raw:
            return ""
        d = json.loads(raw)
    except (OSError, ValueError):
        return ""
    if not isinstance(d, dict):
        return ""

    texts = []

    def _collect(obj):
        if isinstance(obj, str) and obj.strip():
            texts.append(obj)
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, dict) and item.get("type") in ("text", "input_text", "output_text"):
                    t = item.get("text")
                    if isinstance(t, str) and t.strip():
                        texts.append(t)
                elif isinstance(item, str) and item.strip():
                    texts.append(item)

    msg = d.get("message")
    if isinstance(msg, dict):
        _collect(msg.get("content"))
    payload = d.get("payload")
    if isinstance(payload, dict):
        _collect(payload.get("content"))
        if isinstance(payload.get("text"), str):
            texts.append(payload["text"])
        if isinstance(payload.get("message"), str):
            texts.append(payload["message"])
    if isinstance(d.get("text"), str):
        texts.append(d["text"])
    return re.sub(r"\s+", " ", " ".join(texts)).strip()


def _expand_short_quote(quote, file_path, lineno, max_len=260):
    if not quote or len(quote) >= 40 or not file_path or not lineno:
        return quote
    full = _extract_jsonl_line_text(file_path, lineno)
    if not full or len(full) <= len(quote):
        return quote
    pos = full.find(quote)
    if pos < 0:
        pos = full.lower().find(quote.lower())
    if pos < 0:
        return quote
    # Expand to surrounding sentence / clause boundaries, capped to max_len
    start = max(0, pos - 110)
    end = min(len(full), pos + len(quote) + 150)
    if start > 0:
        sent_l = max(full.rfind(". ", start, pos), full.rfind("? ", start, pos), full.rfind("! ", start, pos))
        if sent_l >= 0:
            start = sent_l + 2
        else:
            sp = full.find(" ", start, pos)
            if sp > start:
                start = sp + 1
    if end < len(full):
        candidates = [c for c in (full.find(". ", pos + len(quote), end),
                                  full.find("? ", pos + len(quote), end),
                                  full.find("! ", pos + len(quote), end)) if c >= 0]
        if candidates:
            end = min(candidates) + 1
        else:
            sp = full.rfind(" ", pos + len(quote), end)
            if sp > pos + len(quote):
                end = sp
    expanded = full[start:end].strip()
    if len(expanded) > max_len:
        expanded = expanded[:max_len].rstrip()
    expanded = _SECRET_RE.sub("[REDACTED]", expanded)
    return expanded if len(expanded) > len(quote) else quote


def _quotes(v, n=3, file_path=None):
    out = []
    for e in sorted(v.get("evidence") or [], key=lambda e: -e.get("score", 0)):
        where_list = [w for w in (e.get("where") or []) if isinstance(w, dict)]
        best_w = {}
        best_q = ""
        for w in where_list:
            cand = re.sub(r"\s+", " ", (w.get("quote") or "")).strip()
            if len(cand) > len(best_q):
                best_q = cand
                best_w = w
        if not best_q:
            best_w = where_list[0] if where_list else {}
            best_q = re.sub(r"\s+", " ", (e.get("text") or "")).strip()
        if not best_q:
            continue
        best_q = _expand_short_quote(best_q, file_path, best_w.get("line"))
        out.append({"quote": best_q[:400], "line": best_w.get("line"), "timestamp": best_w.get("timestamp"),
                    "role": best_w.get("role"), "message": best_w.get("message")})
        if len(out) >= n:
            break
    return out


def signal_id(source, session, segment, qid):
    raw = "%s|%s|%s|%s" % (source, session, segment or 0, qid)
    return "s" + hashlib.sha1(raw.encode()).hexdigest()[:10]


def rebuild_signals():
    """Signals from every detect/capture/combined answer that flags a problem."""
    recs = raven_records("detect") + raven_records("capture") + raven_records("combined")
    cache = remember_sessions(recs)
    out = {}
    for r in recs:
        for qid, v in r["answers"].items():
            if WEAKNESS_QID.match(qid) or not is_flagged(qid, v):
                continue
            sid = signal_id(r["_source"], r["session"], r.get("segment"), qid)
            facts = cache.get(session_key(r["_source"], r["session"]), {})
            fpath = r.get("file") or facts.get("file")
            out[sid] = {
                "id": sid, "question": qid, "source": r["_source"], "origin": r["_origin"],
                "session": r["session"], "segment": r.get("segment"), "segments": r.get("segments"),
                "project": facts.get("project") or r.get("project"), "title": facts.get("title"),
                "file": fpath, "start": facts.get("start"),
                "value": v.get("noul", v.get("choice")), "confidence": v.get("confidence"),
                "quotes": _quotes(v, file_path=fpath),
            }
    write_json("signals.json", out)
    return out


def ensure_signals_fresh():
    """Rebuild signals.json if raven output is newer or short quotes can be expanded from disk."""
    sig_path = _path("signals.json")
    base = config.home() / "raven"
    if not base.is_dir():
        return signals()
    raven_files = [f for prefix in ("detect", "capture", "combined") for f in base.glob("*/%s*.jsonl" % prefix)]
    if not raven_files:
        return signals()
    if not sig_path.is_file():
        return rebuild_signals()
    sig_mtime = sig_path.stat().st_mtime
    if any(f.stat().st_mtime > sig_mtime for f in raven_files):
        return rebuild_signals()
    cur = signals()
    if any(
        s.get("file") and any(q.get("line") and len(q.get("quote") or "") < 40 for q in (s.get("quotes") or []))
        for s in cur.values()
    ):
        return rebuild_signals()
    return cur


def signals():
    return read_json("signals.json", {})


def assignments():
    """{signal_id: weakness_id | "dismissed"}"""
    return read_json("assignments.json", {})


def assign(signal_ids, target):
    a = assignments()
    known = signals()
    missing = [s for s in signal_ids if s not in known]
    if missing:
        raise SystemExit("Unknown signal ids: %s" % ", ".join(missing))
    for s in signal_ids:
        a[s] = target
    write_json("assignments.json", a)


# --------------------------------------------------------------------------
# Weaknesses
# --------------------------------------------------------------------------
def weaknesses():
    return read_json("weaknesses.json", [])


def get_weakness(wid):
    for w in weaknesses():
        if w["id"] == wid:
            return w
    raise SystemExit("No weakness %s. Run `si.py weakness list`." % wid)


def validate_question(q):
    if not isinstance(q, dict) or q.get("type") != "noul" or not q.get("instructions"):
        raise SystemExit("A weakness question must be {type: 'noul', instructions, criteria: {true, false}}, "
                         "where true means the weakness happened in the session.")
    c = q.get("criteria")
    if c is not None and not (isinstance(c, dict) and set(c) <= {"true", "false"}):
        raise SystemExit("criteria must be {\"true\": ..., \"false\": ...}")
    if len(json.dumps(q)) > 3000:
        raise SystemExit("Keep a question under about 500 tokens.")


def save_weaknesses(ws):
    write_json("weaknesses.json", ws)


def add_weakness(spec):
    for k in ("title", "summary", "question"):
        if not spec.get(k):
            raise SystemExit("A weakness needs %s." % k)
    validate_question(spec["question"])
    ws = weaknesses()
    n = max([int(w["id"][2:]) for w in ws] or [0]) + 1
    w = {
        "id": "W-%03d" % n,
        "title": spec["title"].strip(),
        "summary": spec["summary"].strip(),
        "question": spec["question"],
        "batch": (n - 1) // BATCH_SIZE,  # fixed forever, so cached answers for other batches stay valid
        "status": "observed",
        "skill": None,
        "created_at": now(),
    }
    ws.append(w)
    save_weaknesses(ws)
    if spec.get("signals"):
        assign(spec["signals"], w["id"])
    event("weakness", "Found a weakness: %s" % w["title"], weakness=w["id"])
    return w


def update_weakness(wid, spec):
    ws = weaknesses()
    for w in ws:
        if w["id"] == wid:
            for k in ("title", "summary"):
                if spec.get(k):
                    w[k] = spec[k].strip()
            if spec.get("question"):
                validate_question(spec["question"])
                w["question"] = spec["question"]
                w["question_changed_at"] = now()
            if spec.get("status"):
                w["status"] = spec["status"]
            save_weaknesses(ws)
            if spec.get("signals"):
                assign(spec["signals"], wid)
            return w
    raise SystemExit("No weakness %s" % wid)


def weakness_signals(wid):
    a = assignments()
    sig = signals()
    return [sig[s] for s, t in a.items() if t == wid and s in sig]


def measurement_batches():
    """{batch: {weakness_id: question}} for weaknesses still being measured."""
    out = {}
    for w in weaknesses():
        if w["status"] == "retired":
            continue
        out.setdefault(w["batch"], {})[w["id"]] = w["question"]
    return out
