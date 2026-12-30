---
name: update-skills
description: Periodic re-run of study-conversations. Studies only new coding-agent and Cowork sessions with LangChain's raven-1, measures whether each learned skill reduced its weakness, and drafts updates or removals for the user to approve. Uploads new transcripts to OpenRouter and LangChain.
disable-model-invocation: true
---

# Update skills

This is the same loop as `study-conversations`, run on what is new, plus a check on whether the
installed skills are working.

Use the bundled `self-improvement` MCP tools (`si_doctor`, `si_status`, `si_scan`, `si_pack`,
`si_weakness`, `si_draft_skill`, `si_manage_skill`, `si_open_setup`, `si_open_ui`) when available
(such as in Cowork). Otherwise, `si` means `python3 <skill-dir>/../_lib/si.py` with `--host claude-code`
or `--host codex`.

Every hard rule in `<skill-dir>/../study-conversations/SKILL.md` applies. Read its Hard rules
section first: never ask for the key in chat (open the local setup page instead), work from
tool/script output, and never install a skill without approval.

## Steps

1. **Check.** Call `si_doctor` and `si_status(view="status")` (or `si doctor --host <you>` and
   `si status`). Relay any hand edits or conflicts that `sync` reports. If no valid OpenRouter or
   LangSmith API key is configured, the private local setup page opens automatically (or call
   `si_open_setup`) — wait for the user to save a key before scanning. If there has never been a
   study, run `study-conversations` instead.
2. **Scan new sessions.** Call `si_scan()` (or `si scan --host <you>`). Only new or changed sessions
   (including newly synced cloud Cowork sessions) upload, and every active weakness's question is
   also asked on sessions that do not have an answer yet (brand-new sessions combine detect + up to
   4 weaknesses into a single pass). If `si_scan` returns a running `job_id`, poll
   `si_scan_status(job_id=..., wait_seconds=30)` until it completes.
3. **New evidence.** Call `si_pack` (`si pack`), then follow steps 1–4 of
   `<skill-dir>/../_lib/references/loop.md` straight through without pausing to ask before assigning
   signals, adding weaknesses, or staging drafts. Assign to existing weaknesses first, and draft a
   skill for any "observed" weakness that has now reached the session threshold.
4. **Measure.** Call `si_status(view="measure")` (`si measure`). For each weakness with an installed
   skill, report the before → after rate with session counts, and whether the skill loaded in the
   sessions after:
   - **measuring**: too few sessions since install. Say how many more are needed. Change nothing.
   - **working**: say so. No change.
   - **not working, skill loaded**: the instructions are not strong enough. Draft and stage an update.
     Read the new quotes (`si_pack(weakness="W-00N", include_all=True)` / `si pack --weakness W-00N --all`)
     and make the instructions more specific or earlier.
   - **not working, skill rarely loaded**: the description does not trigger. Draft and stage an update
     to the description only.
   - **no new evidence for a long time, and the rate is near zero**: offer to remove the skill
     (`si_manage_skill(action="retire", slug=...)` / `si retire <slug>`) or keep it. Ask; never
     remove a skill on your own.
   - **locked skills**: report the numbers only. The user locked them, so draft nothing.
5. **Open review UI and review.** Follow `loop.md` step 5: automatically call `si_open_ui()` (or
   run `si ui --open`) so the user can inspect, edit, approve, or reject all staged drafts in their
   browser (or in chat). Show each draft's diff, and start updates from the installed text so the
   user's own edits stay.
6. **Wrap up** in a few lines: new sessions studied, new or updated weaknesses, the verdict for each
   skill, the local review UI URL you opened, and drafts that are approved or still waiting. From
   `si_status(view="skills")` (`si skills`), name approved skills not in the user's Claude account or
   whose account copy is older; in Cowork offer to sync them right away (or tell the user to say
   "sync my learned skills" / `si add-to-claude`). Mention `/show-me-what-you-learned` to reopen the
   UI later.

Measurement is a signal, not an experiment: the work in later sessions may differ. Say so when a
change is small or the counts are low.
