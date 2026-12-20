---
name: sync-learned-skills
description: Save the user's approved learned-* skills (written by coding-agent-self-improvement) to their Claude account from Claude Cowork, so Cowork, claude.ai and Claude Code all use them. Use when the user says "sync my learned skills", asks to add learned skills to Cowork or their account, or a scheduled task asks for it.
---

# Sync learned skills to the Claude account

The user has already approved these skills in coding-agent-self-improvement. This skill only saves them;
it never changes their text. It needs no scripts, so it works inside Cowork's sandbox.

1. **Find the folder.** The skills are in a folder named `Claude learned skills` (default
   `~/Documents/Claude learned skills`). If it isn't connected to this session, ask for access to it
   with Cowork's directory-request tool (`request_cowork_directory`). If the user keeps it elsewhere,
   ask where.
2. **Read `SYNC.json`.** Each entry has `name`, `file`, `version` and `needs_sync`. Work only on entries
   with `needs_sync: true`. If there are none, say everything is already in their account and stop.
3. **Save each one with Cowork's skill-saving tool** (`save_skill`; load its schema first if it is
   deferred, and follow its description for the parameters). Pass the skill's `SKILL.md` exactly as
   written in `file`, with name and description from its frontmatter. Do not edit, merge or shorten it.
   If the tool asks the user to confirm (for example a Save card), tell the user which skill is
   waiting for their click and why it was learned (the "Why this skill exists" section, one line).
   A skill with the same name already in the account is an older version: update it, don't duplicate it.
4. **Report** in one short list: saved, waiting for the user's confirmation, or failed (with the
   tool's error). Entries with `remove_from_account: true` were removed by the user in the plugin:
   tell them to delete those in Customize > Skills, since this skill does not delete anything.

If `save_skill` isn't available (you're not in Cowork), say so: in Claude Code the user can run
`si add-to-claude <name>` or use "Add to Claude" on the /show-me-what-you-learned page instead.

The plugin notices the saved skills on its own the next time it runs, and marks them as in the account.

## Running it on a schedule

If the user wants this to happen without asking, offer to create a Cowork scheduled task (for example
daily) whose prompt is "sync my learned skills", with the `Claude learned skills` folder connected.
Create it only after the user agrees to the schedule.
