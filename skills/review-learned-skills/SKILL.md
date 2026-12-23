---
name: review-learned-skills
description: Approve, reject, edit, lock or remove the skills written by coding-agent-self-improvement (named learned-*), add them to the user's Claude account for Cowork, and resolve edit conflicts. Use when the user asks about a learned-* skill or a pending draft, e.g. "approve learned-x", "change learned-x to ...", "what drafts are waiting?", "use learned-x in Cowork", "stop changing learned-x".
---

# Review learned skills

Use the bundled `self-improvement` MCP tools (`si_status`, `si_draft_skill`, `si_manage_skill`) when
available (such as in Cowork). Otherwise, `si` means `python3 <skill-dir>/../_lib/si.py`, where
`<skill-dir>` is **the folder containing this SKILL.md**. Every command first notices the user's hand
edits and reports them; relay what it says.

| User wants | Do |
|---|---|
| See what is waiting | `si_status(view="drafts")` / `si drafts`, then for each: the weakness, one quote, `si_draft_skill(action="diff", slug=...)` / `si diff <slug>` |
| Approve | `si_manage_skill(action="approve", slug=...)` / `si approve <slug>` only on their explicit yes for that skill. In Cowork, immediately propose/save the returned `SKILL.md` into their Claude account (see `sync-learned-skills`). |
| Change a draft | Write & stage the updated draft via `si_draft_skill(action="write_and_stage", ...)` (or edit the draft's `SKILL.md` and run `si stage <slug>`), show the diff, then ask again |
| Change an installed skill | Edit the installed file directly when they dictate exact text (any installed copy; the next command records it as their version and copies it to the other agent). For anything you write yourself, make a draft, stage it, show the diff, and get approval. |
| Edit it themselves | Give them the path: the draft folder, or the installed `learned-<slug>/SKILL.md` from `si_draft_skill(action="show", ...)` / `si show <slug>`. Their edits are kept as versions by "you" and never overwritten. |
| Reject a draft | `si_manage_skill(action="reject", slug=..., reason=...)` / `si reject <slug> --reason "<their reason>"` |
| Remove an installed skill | Confirm, then `si_manage_skill(action="retire", slug=..., reason=...)` / `si retire <slug> --reason "..."`. Its history is kept. |
| Stop the agent changing it | `si_manage_skill(action="lock", slug=...)` / `si lock <slug>` (`unlock` to undo). Locked skills are still measured. |
| Resolve a conflict | `show` shows the copies that differ. Show both, ask which to keep, then `si_manage_skill(action="resolve", slug=..., keep=...)` / `si resolve <slug> --keep <claude-code|codex>` |
| History | `si_draft_skill(action="show", slug=...)` / `si show <slug>`: versions with author (agent, you, or agent + your edits) and notes |
| Use it in Cowork / add it to their Claude account | In Cowork, follow `sync-learned-skills` (via `si_manage_skill(action="get_sync_bundle")` or `~/Documents/Claude learned skills`). Elsewhere, tell the user to open Cowork and say "sync my learned skills" (or fall back to `si add-to-claude <slug>` and upload in Customize > Skills > Add > Upload skill). Once saved, mark `added` if not auto-detected. |
| "I removed it from my Claude account" | `si_manage_skill(action="not_added", slug=...)` / `si not-added <slug>` (puts the local Claude Code copy back) |

Claude account notes:
- There is no upload API outside Cowork. In Cowork, "sync my learned skills" saves them with Cowork's own
  skill-saving tool; elsewhere the user uploads the file in the Claude app. Never call the Claude app's
  private endpoints.
- Once a skill is in the account, Claude Code gets it through account sync, so the plugin removes its
  local Claude Code copy (otherwise it would load twice). Codex still gets a local copy.
- After an edit or an approved update, the account copy is older (`si skills` says so) until the
  user syncs again: tell them to say "sync my learned skills" in Cowork (or `si add-to-claude <slug>`).

Rules:
- Never approve, retire, resolve, `--force`, `added` or `not-added` without the user's explicit say-so for that skill.
- If `approve` says the skill changed since the draft was made, the user edited it. Re-draft from the
  current version (`si reject`, then `si draft`) and redo the change on top of their edit. Use
  `--force` only if they want their edit replaced.
- When rewriting any text, keep lines from versions by "you" unless the user agrees to change them.
- See `<skill-dir>/../_lib/references/writing-skills.md` when changing a skill's content.
