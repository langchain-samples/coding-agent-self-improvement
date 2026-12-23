---
name: sync-learned-skills
description: Save the user's approved learned-* skills (written by coding-agent-self-improvement) to their Claude account from Claude Cowork, so Cowork, claude.ai and Claude Code all use them. Use when the user says "sync my learned skills", asks to add learned skills to Cowork or their account, or a scheduled task asks for it.
---

# Sync learned skills to the Claude account

The user has already approved these skills in coding-agent-self-improvement. This skill only saves
them to the user's Claude account; it never changes their text.

1. **Get the skills that need syncing.**
   - **Preferred (works in both cloud and local Cowork):** if the `self-improvement` MCP tools are
     available, call `si_manage_skill(action="get_sync_bundle")`. It returns every approved skill with
     `name`, `slug`, `version`, `needs_sync`, and the verbatim `skill_md` text.
   - **Fallback (without MCP):** read `SYNC.json` from the `Claude learned skills` folder (default
     `~/Documents/Claude learned skills`). If it isn't connected to this session, ask for access with
     Cowork's directory-request tool (`request_cowork_directory`). If the user keeps it elsewhere, ask where.
   - Work only on entries with `needs_sync: true`. If there are none, say everything is already in their
     account and stop.

2. **Save each skill using whichever Cowork skill tool is available in this session** (load its schema
   first if deferred, and pass the `SKILL.md` text verbatim — do not edit, merge, or shorten it):
   - **`propose_skills`** (preferred in current Cowork): propose at most **3 skills per call**. For an
     existing account skill (`state: "changed"`), pass `edits` if the schema requires updates via edits,
     otherwise pass the full `SKILL.md`.
   - **`save_skill`** (older Cowork builds): pass the verbatim `SKILL.md` with `name` and `description`
     from its frontmatter. Update an existing skill in place rather than duplicating it.
   - **`SendUserFile`** (file-delivery mode): write `<name>.skill` (a ZIP archive containing
     `<name>/SKILL.md` at the top level) or `<name>.md` to outputs and present it with `SendUserFile`
     so the user gets the one-click **Save skill** button.
   - If the tool shows a Save card for confirmation, tell the user which skill is waiting for their
     click and why it was learned (one line from "Why this skill exists").

3. **Mark synced & report.**
   - Once a skill is saved to the user's account, call `si_manage_skill(action="added", slug=<slug>)`
     if MCP is available (otherwise the plugin detects it on its next run).
   - Report in one short list: saved, waiting for confirmation, or failed (with the tool's error).
   - Entries with `remove_from_account: true` were retired in the plugin: tell the user to delete those
     in **Customize > Skills**, since this skill never deletes account skills.

If none of `propose_skills`, `save_skill`, or `SendUserFile` is available (you're not in Cowork, or
organization policy disables skill creation), say so clearly and point the user to
`si add-to-claude <slug>` (or **Add to Claude** on `/show-me-what-you-learned`) to upload the file in
**Customize > Skills > Add > Upload skill**.

## Running it on a schedule

If the user wants this to happen without asking, offer to create a Cowork scheduled task (for example
daily) whose prompt is "sync my learned skills". Create it only after the user agrees to the schedule.
