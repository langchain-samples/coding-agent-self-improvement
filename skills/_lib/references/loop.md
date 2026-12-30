# The loop: group → question → draft → review

Shared by `study-conversations`, `update-skills` and `capture`.

How to call the plugin tools:
- **When the `self-improvement` MCP tools are available** (for example in Claude Cowork): call
  `si_pack`, `si_weakness`, `si_draft_skill`, `si_manage_skill`, `si_status`, and `si_open_ui`.
- **Otherwise** (Claude Code / Codex terminal): `si` means `python3 <skill-dir>/../_lib/si.py`,
  where `<skill-dir>` is the folder containing the SKILL.md you were loaded from. Always use the full path.

raven-1 has already answered fixed questions and quoted evidence. Your job is the part it cannot do:
name the weaknesses, write a question for each, and write the skills.

## 1. Read the evidence

`si_pack` (or `si pack`, adding `--session <id-prefix>` for one session). It prints unassigned signals,
each with an id, the question that flagged it, source, project or title, date, and quotes with their
transcript line, followed by the weaknesses that already exist.

Work only from this output. Do not open transcripts and echo them back. Read every quote before you
rely on it: a quote is the passage raven-1 pointed to and may not support the flag. A flag with no
quote is unverified (hidden from default `si_pack`); leave unverified flags unassigned. Before
proposing or approving a draft that states sandbox or tool restrictions, check whether those limits
still hold in the current environment; reject or rewrite stale environment-constraint drafts.

## 2. Group signals into weaknesses

A weakness is one recurring, fixable behavior of the agent, e.g. "claims tests pass without running
them" or "edits generated files instead of the source". Not a weakness: one bad session, a missing
fact about a single task, or the user changing their mind.

- First try to fit each signal to an **existing** weakness: `si_weakness(action="assign", id="W-00N", signals=[...])`
  (or `si assign W-00N <sig> ...`).
- Group the rest by the behavior the quotes show, not by which question flagged them. One weakness
  usually collects signals from several questions.
- Signals that are noise (misfires, the user's own mistake, one-off context):
  `si_weakness(action="dismiss", signals=[...])` (or `si dismiss <sig> ...`).
- For a new weakness, pass the spec object to `si_weakness(action="add", spec=...)` (or write a spec
  file in a temp directory — never in a repo — and run `si weakness add --file <spec.json>`):

  ```json
  {"title": "Claims success without running the tests",
   "summary": "Says a fix works before running the test suite; the user then finds failures.",
   "question": {"type": "noul", "instructions": "...", "criteria": {"true": "...", "false": "..."}},
   "signals": ["s1a2b3c4d5", "s9f8e7d6c5"]}
  ```

  The `question` is how this weakness gets measured before and after a skill ships. Read
  `<skill-dir>/../_lib/references/questions.md` before writing one.

Do not pause to ask for confirmation before assigning signals, dismissing noise, adding weaknesses,
or drafting skills. Run steps 2–4 straight through so all qualifying drafts are staged and waiting
for human review.

## 3. Decide what each weakness needs

- **A skill** when the fix is a procedure: steps, checks, commands, an order of operations.
- **An instructions-file line** when the fix is a standing preference or fact ("we use pnpm",
  "never push to main"). Propose the line for `CLAUDE.md` (Claude Code) or `AGENTS.md` (Codex) with
  its quote and `session · line`. Propose only; never edit those files yourself.
- **Nothing yet** when the weakness has evidence in fewer sessions than `min_sessions_for_skill`
  (default 2). It stays "observed" and is measured; it gets a skill when it recurs, or sooner if the
  user asks.

## 4. Draft the skill

1. Start the draft with `si_draft_skill(action="draft", weakness="W-00N", slug="<slug>")` (or
   `si draft W-00N <slug>`). The slug is short and lowercase with hyphens (no `claude` or `anthropic`);
   the installed name is `learned-<slug>`.
   - For a weakness that already has a skill, use that skill's slug. The draft starts from the
     **currently installed text**, which may include the user's own edits. Keep every line the user
     wrote unless the user agrees to change it. `si_draft_skill(action="show", slug="<slug>")` (or
     `si show <slug>`) shows the version history and who wrote each version.
   - If `draft` refuses because the skill is locked, stop: the user locked it so you would not
     change it. Mention what you found instead.
2. Read `<skill-dir>/../_lib/references/writing-skills.md`, then write and stage the `SKILL.md`:
   - Via MCP: `si_draft_skill(action="write_and_stage", weakness="W-00N", slug="<slug>", content="...", note="<why>")`.
   - Via CLI: write `SKILL.md` at the printed path, then run `si stage <slug> --note "<why, in one line>"`.
   - Validation checks claude.ai/Cowork rules (frontmatter `name`, single-line quoted `description` if it
     contains `: `, no `<` or `>`, no reserved words). Fix anything it reports.

## 5. Open the review UI and review with the user

Nothing is installed without the user's explicit approval.

As soon as all qualifying drafts are staged, **automatically open the local review UI** by calling
`si_open_ui()` (or running `si ui --open`), and include its URL in your summary. The user can
inspect, edit, approve, or reject every drafted skill directly in the browser UI, or reply in chat.

For each staged draft, show: the weakness, two or three evidence quotes with their locations, and
`si_draft_skill(action="diff", slug="<slug>")` (or `si diff <slug>`). Then tell the user they can
review it in the browser UI that just opened, or in chat:

- **approve** it as is, or
- **edit** it: in the UI, by telling you the change, or by editing the file directly (give the path
  from `si draft`) and then approving, or
- **reject** it (ask for a reason; it helps the next draft).

Run `si_manage_skill(action="approve", slug="<slug>")` (or `si approve <slug>`) only after the user
says so. If `approve` reports that the skill changed since the draft was made, the user edited the
installed skill: re-draft from their version and redo the change. Use `force=true` / `--force` only
if the user explicitly wants their edit replaced.

After approval:
- **In Cowork:** `si_manage_skill(action="approve", ...)` returns the approved `SKILL.md` verbatim.
  Immediately save/propose it into the user's Claude account using Cowork's available skill tool
  (`propose_skills`, `save_skill`, or `SendUserFile` — follow `sync-learned-skills/SKILL.md`), and
  once the user saves it, call `si_manage_skill(action="added", slug="<slug>")`.
- **In Claude Code / Codex:** tell the user where it was installed and that they can edit it there at
  any time; the next command keeps their edit as a new version and copies it to the other agent.
  Every approved skill is also mirrored to `~/Documents/Claude learned skills`; tell the user to open
  Cowork and say "sync my learned skills" (or fall back to `si add-to-claude <slug>` and Customize >
  Skills > Add > Upload skill).
