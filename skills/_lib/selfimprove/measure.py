"""Before/after rates per weakness, from each weakness's own raven-1 question.

A session counts as "after" when it started after the skill was first installed. Whether the
skill actually loaded is checked locally by looking for its name in the transcript. Later
sessions may involve different work, so a verdict is a signal, not an experiment."""
import json
from datetime import datetime, timezone
from pathlib import Path

from . import config, ledger, skillstore, sources


def _rate(n, k):
    return round(k / n, 4) if n else None


def _bucket(xs):
    n = len(xs)
    k = sum(1 for x in xs if x["flagged"])
    return {"n": n, "k": k, "rate": _rate(n, k)}


def _loaded(file, name, cache):
    p = Path(file or "")
    if not p.is_file():
        return None
    key = "%s|%s|%s" % (p, int(p.stat().st_mtime), name)
    if key not in cache:
        needle = name.encode()
        found = False
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                if needle in chunk:
                    found = True
                    break
        cache[key] = found
    return cache[key]


def _week(dt):
    y, w, _ = dt.isocalendar()
    return "%d-W%02d" % (y, w)


def compute():
    cfg = config.load()
    ws = ledger.weaknesses()
    ids = {w["id"] for w in ws}
    recs = ledger.raven_records("measure")
    cache = ledger.remember_sessions(recs)
    per = {wid: {} for wid in ids}
    for r in recs:
        k = ledger.session_key(r["_source"], r["session"])
        facts = cache.get(k, {})
        start = sources.iso_to_dt(facts.get("start")) or sources.iso_to_dt(facts.get("end"))
        for qid, v in r["answers"].items():
            if qid in per and "noul" in v:
                per[qid][k] = {"start": start, "flagged": v["noul"] > 0.5, "file": r.get("file") or facts.get("file")}
    metas = {m["slug"]: m for m in skillstore.all_meta()}
    loaded_cache = ledger.read_json("loaded-cache.json", {})
    out = {}
    for w in ws:
        rows = list(per.get(w["id"], {}).values())
        n = len(rows)
        k = sum(1 for x in rows if x["flagged"])
        m = {"sessions": n, "flagged": k, "rate": _rate(n, k), "before": None, "after": None,
             "verdict": "no-data" if not n else "no-skill", "after_needed": cfg["min_after_sessions"],
             "loaded": None, "series": []}
        weeks = {}
        for x in rows:
            if x["start"]:
                weeks.setdefault(_week(x["start"]), []).append(x)
        m["series"] = [dict(week=wk, **_bucket(xs)) for wk, xs in sorted(weeks.items())]
        meta = metas.get(w.get("skill") or "")
        installed = meta and meta["status"] == "installed" and meta.get("installed_at")
        if installed and n:
            t0 = sources.iso_to_dt(meta["installed_at"])
            before = [x for x in rows if x["start"] and x["start"] < t0]
            after = [x for x in rows if x["start"] and x["start"] >= t0]
            m["before"], m["after"] = _bucket(before), _bucket(after)
            seen = [_loaded(x["file"], meta["name"], loaded_cache) for x in after]
            seen = [s for s in seen if s is not None]
            m["loaded"] = {"n": len(seen), "k": sum(seen), "rate": _rate(len(seen), sum(seen))}
            b, a = m["before"], m["after"]
            if a["n"] < cfg["min_after_sessions"] or not b["n"]:
                m["verdict"] = "measuring"
            elif b["rate"] and a["rate"] <= b["rate"] * (1 - cfg["improving_drop"]):
                m["verdict"] = "improving"
            else:
                m["verdict"] = "not-improving"
        seen_at = [x.get("start") for x in ledger.weakness_signals(w["id"]) if x.get("start")]
        m["last_seen"] = max(seen_at) if seen_at else None
        if m["verdict"] == "measuring":
            m["after_remaining"] = max(0, cfg["min_after_sessions"] - (m["after"] or {}).get("n", 0))
        out[w["id"]] = m
    ledger.write_json("loaded-cache.json", loaded_cache)
    snap = {"computed_at": ledger.now(), "weaknesses": out}
    ledger.write_json("measurements.json", snap)
    with open(config.home() / "measurements-history.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(snap) + "\n")
    _update_statuses(ws, out)
    return snap


def _update_statuses(ws, out):
    changed = False
    for w in ws:
        v = out.get(w["id"], {}).get("verdict")
        if w["status"] in ("active", "improving", "not-improving") and v in ("improving", "not-improving"):
            if w["status"] != v:
                ledger.event("verdict", "%s: %s" % (w["title"], "the skill is working" if v == "improving" else "not improving yet"),
                             weakness=w["id"])
                w["status"] = v
                changed = True
    if changed:
        ledger.save_weaknesses(ws)


def latest():
    return ledger.read_json("measurements.json", {"computed_at": None, "weaknesses": {}})
