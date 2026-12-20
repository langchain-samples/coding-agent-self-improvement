---
name: update-skills
description: Periodic re-run of study-conversations. Studies only new coding-agent sessions with LangChain's raven-1, measures whether each learned skill reduced its weakness, and drafts updates or removals for the user to approve. Uploads new transcripts to OpenRouter and LangChain.
disable-model-invocation: true
---

# Update skills

This is the same loop as `study-conversations`, run on what is new, plus a check on whether the
installed skills are working.

`si` means `python3 <skill-dir>/../_lib/si.py`, where `<skill-dir>` is **the folder containing this
SKILL.md**. Always use the full path and pass `--host claude-code` or `--host codex` (whichever agent you are).

Every hard rule in `<skill-dir>/../study-conversations/SKILL.md` applies. Read its Hard rules
section first: never ask for the key in chat, dry run and get a yes before uploading, work from
script output, and never install without approval.

## Steps

1. **Check.** Run `si doctor --host <you>` and `si status`. Relay any hand edits or conflicts that
   `sync` reports. If there has never been a study, run `study-conversations` instead.
2. **Dry run, then ask.** Run `si scan --host <you> --dry-run`. Only new or changed sessions upload,
   and every active weakness's question is also asked on sessions that do not have an answer yet.
   State the count and size once and ask to go ahead. After the user agrees, run the same command
   with `--yes`.
3. **New evidence.** Run `si pack`, then follow `<skill-dir>/../_lib/references/loop.md`. Assign to
   existing weaknesses first. Draft a skill for an "observed" weakness that has now reached the
   session threshold.
4. **Measure.** Run `si measure`. For each weakness with an installed skill, report the before → after
   rate with session counts, and whether the skill loaded in the sessions after:
   - **measuring**: too few sessions since install. Say how many more are needed. Change nothing.
   - **working**: say so. No change.
   - **not working, skill loaded**: the instructions are not strong enough. Draft an update. Read
     the new quotes (`si pack --weakness W-00N --all`) and make the instructions more specific or
     earlier.
   - **not working, skill rarely loaded**: the description does not trigger. Draft an update to the
     description only.
   - **no new evidence for a long time, and the rate is near zero**: offer to remove the skill
     (`si retire <slug>`) or keep it. Ask; never remove a skill on your own.
   - **locked skills**: report the numbers only. The user locked them, so draft nothing.
5. **Review** each draft with the user as in `loop.md` step 5. Show the diff, and start updates from
   the installed text so the user's own edits stay.
6. **Wrap up** in a few lines: new sessions studied, new or updated weaknesses, the verdict for each
   skill, and drafts that are approved or still waiting. From `si skills`, name approved skills not in
   the user's Claude account (Cowork can't use them) and skills whose account copy is older than the
   current version; tell the user to say "sync my learned skills" in Cowork to update them all (or
   `si add-to-claude <slug>` as a fallback). Offer `/show-me-what-you-learned`.

Measurement is a signal, not an experiment: the work in later sessions may differ. Say so when a
change is small or the counts are low.
