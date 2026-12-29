# Writing a learned skill

A learned skill fixes one weakness the user had to steer the agent on. It is loaded by Claude Code and
Codex from its name and description alone, so those decide whether it ever fires.

## Frontmatter

```yaml
---
name: learned-<slug>          # must match exactly; `si stage` checks it
description: <when to use it>
---
```

- **The description is the trigger.** Describe the situation in the words that will be present when it
  arises: the task, the files, the commands. "Use when changing code that has tests in this repo,
  before saying a change works" fires. "Improves reliability" never does.
- If the weakness is tied to one project (all the evidence comes from it), name the project in the
  description so the skill does not fire elsewhere.
- Do not add other frontmatter fields unless the user asks.

## Body

- **Write what to do, not what went wrong.** "Run `pytest -x` and quote the last line before saying
  tests pass" beats "Don't claim tests pass without running them."
- **Be concrete.** Use the exact commands, paths and checks the evidence shows worked. If the user's
  correction contained the right answer, use their words.
- **Keep it short.** Ten to forty lines. One weakness per skill. No generic advice the agent already
  follows.
- **Don't over-generalize.** Scope the rule to what the evidence supports. One session about one
  library does not justify a rule about all libraries.
- **Don't hardcode transient sandbox or environment limits.** Restrictions like "package installs are
  blocked", "network is disabled", or "files cannot be deleted" vary by session and change across app
  updates. Check any environment claim against the current session's real capabilities; prefer
  "check/ask when blocked" over asserting a restriction is permanent.
- **End with a "Why this skill exists" section**: the weakness id and one or two short quotes with
  `source · date`. This lets the user judge the skill later. Never include secrets, customer data or
  long transcript excerpts; skills are plain files the user may share.

## Updating an existing skill

- Start from the installed text (`si draft` copies it). Versions written by "you" in `si show` are
  the user's own edits: keep those lines unless the user agrees to change them.
- If the skill fired but the weakness persisted (see measurements), make the instructions firmer,
  earlier, or more specific. If the skill never fired, fix the **description**.
- Make the smallest change that addresses the new evidence. `si diff` should be easy to read.

## Example

```markdown
---
name: learned-verify-before-done
description: Use before telling the user a code change works, passes tests, or is done, in any repo with a test suite.
---

# Verify before saying it works

1. Run the narrowest test command that covers the change (find it in the README, Makefile or
   package.json; ask if none exists).
2. Quote the result line (e.g. `12 passed`) in your reply.
3. If you did not or could not run it, say so plainly instead of saying it works.

## Why this skill exists

Weakness W-003: claimed success before running tests; the user found failures.
- "you said it passed but CI is red" (claude-code · 2026-12-02)
```
