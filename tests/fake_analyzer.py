#!/usr/bin/env python3
"""Stand-in for the vendored analyze_traces.py, used by the tests (env SELF_IMPROVE_ANALYZER).

Same flags as the real script. Never touches the network. Answers are controlled with the env
var FAKE_ANSWERS, a JSON object {session-id-prefix: {question_id: value}}. A number is a yes/no
probability, a string is a choice. Unlisted yes/no questions get 0.1; unlisted choice questions
get their first option. FAKE_QUOTE overrides the evidence quote text.
"""
import argparse
import collections
import json
import os
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parent.parent / "skills" / "_lib" / "vendor" / "agent-trace-analyzer" / "questions" / "examples.json"


def load_questions(arg):
    examples = json.loads(EXAMPLES.read_text())
    out = {}
    for part in (x.strip() for x in arg.split(",") if x.strip()):
        if part in examples:
            out[part] = examples[part]
        else:
            out.update(json.loads(Path(part).read_text()))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--source", default="claude-code")
    ap.add_argument("--questions", default="perceived_error")
    ap.add_argument("--out", default="raven_results.jsonl")
    ap.add_argument("--show", type=int, default=2)
    ap.add_argument("--since")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--turns", type=int)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--no-thinking", action="store_true")
    ap.add_argument("--exclude", action="append", default=[])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()

    sleep_ms = int(os.environ.get("FAKE_SLEEP_MS") or "0")
    if sleep_ms > 0 and not a.dry_run:
        import time
        time.sleep(sleep_ms / 1000.0)
    log_path = os.environ.get("FAKE_INVOCATIONS_LOG")
    if log_path:
        with open(log_path, "a", encoding="utf-8") as lf:
            lf.write(json.dumps({
                "source": a.source,
                "questions": sorted(load_questions(a.questions).keys()),
                "out": a.out,
                "turns": a.turns,
                "concurrency": a.concurrency,
                "no_thinking": a.no_thinking,
                "paths": a.paths,
                "dry_run": a.dry_run,
            }) + "\n")

    questions = load_questions(a.questions)
    pat = "rollout-*.jsonl" if a.source == "codex" else "*.jsonl"
    files = []
    for p in a.paths:
        p = Path(p)
        files += [p] if p.is_file() else sorted(p.rglob(pat))
    files = [f for f in files if "subagents" not in f.parts and not any(e in f.stem for e in a.exclude)]
    files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    if a.limit:
        files = files[:a.limit]
    print("[fake %s] %d sessions · questions: %s" % (a.source, len(files), ", ".join(questions)))
    if a.dry_run:
        print("dry run")
        return

    control = json.loads(os.environ.get("FAKE_ANSWERS") or "{}")
    quote = os.environ.get("FAKE_QUOTE")
    new = []
    for f in files:
        sid = f.stem
        chosen = {}
        for prefix, ans in control.items():
            if sid.startswith(prefix):
                chosen.update(ans)
        answers = {}
        for qid, q in questions.items():
            v = chosen.get(qid)
            ev = [{"text": quote or "fake evidence for %s in %s" % (qid, sid), "score": 0.9,
                   "where": [{"message": 1, "role": "user", "block": "text", "line": 2,
                              "timestamp": "2026-12-01T10:00:00Z",
                              "quote": quote or "fake quote for %s in %s" % (qid, sid)}]}]
            if q["type"] == "choice":
                answers[qid] = {"choice": v if isinstance(v, str) else next(iter(q["criteria"])), "evidence": ev}
            else:
                answers[qid] = {"noul": float(v) if v is not None else 0.1, "confidence": 0.8, "evidence": ev}
        r = {"source": a.source, "session": sid, "project": f.parent.name, "file": str(f),
             "fingerprint": "fp-" + sid, "n_messages": 4, "answers": answers}
        if a.turns:
            r.update(segment=1, segments=1)
        new.append(r)

    old = []
    if os.path.isfile(a.out):
        old = [json.loads(l) for l in open(a.out) if l.strip()]
    merged = collections.OrderedDict()
    for r in old + new:
        merged[(r.get("source"), r.get("session"), r.get("segment"))] = r
    with open(a.out, "w") as fh:
        for r in merged.values():
            fh.write(json.dumps(r) + "\n")
    print("wrote %d records" % len(new))


if __name__ == "__main__":
    main()
