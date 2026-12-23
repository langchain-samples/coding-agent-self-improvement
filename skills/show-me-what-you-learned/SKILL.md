---
name: show-me-what-you-learned
description: Open a local page that shows what the agent has learned from the user's coding sessions - the weaknesses found, the evidence, the skills written and edited, and whether each skill reduced its weakness. Uploads nothing.
disable-model-invocation: true
---

# Show me what you learned

Use the bundled `self-improvement` MCP tools (`si_status`, `si_open_ui`) when available (such as in
Cowork). Otherwise, `si` means `python3 <skill-dir>/../_lib/si.py`. Always use the full path.

1. Call `si_status(view="measure")` (or `si measure`). It recomputes the before/after numbers from
   answers already saved. Nothing is uploaded.
2. Call `si_open_ui` (or `si ui --open`). It starts a private page server on this computer (127.0.0.1
   only, behind a random token) and opens the page in the browser. The user can read what was learned
   and edit skills right on the page: a draft waiting for approval, or an installed skill. Saving an
   installed skill records it as the user's version and copies it to the other agent; saving a draft
   keeps it waiting for approval. The server stops itself after 30 idle minutes.
   - If the browser did not open (sandbox, SSH), give the user the `open.html` path it prints.
     The page's private link is inside that file; never print or read the link itself into chat.
   - If it says editing isn't available, it fell back to a read-only file (for example a sandbox
     that forbids local servers). Say that editing isn't available in that page, and that they can
     edit the skill files directly or ask you to.
   - Approving or rejecting still happens in chat ("approve learned-x"), never on the page.
   - **Cowork and claude.ai** only use skills that are in the user's Claude account. Each installed
     instruction shows whether it is in the account. The main route is Cowork itself: the plugin
     keeps a copy of every approved skill plus `SYNC.json` in `~/Documents/Claude learned skills`,
     and the user opens Cowork and says "sync my learned skills" (the page has a copy button for
     it). That runs the sync-learned-skills skill, which saves each skill with Cowork's own
     skill-saving tool and can also set up a daily Cowork scheduled task that does this for them.
   - Fallback: "Upload it yourself" shows the upload file in Finder, and the user uploads it in the
     Claude app (Customize › Skills › Add › Upload skill). Either way the plugin notices by itself;
     the user can also click "I've added it" on the page, or you can run `si added <slug>`. Once a
     skill is in the account, Claude Code gets it from there and the plugin removes its own Claude
     Code copy so it doesn't load twice. After an edit the page says Cowork still has the old
     version: syncing again fixes that.
3. In chat, summarize in **at most three bullets**:
   - the headline: how many weaknesses, how many skills are active, and how many are working
   - the one thing that most needs the user (a draft waiting for review, an edit conflict, a skill that is not working, or skills not yet in their Claude account if they use Cowork)
   - what happens next (for example "3 more sessions until learned-verify-before-done has a verdict")

   Do not repeat the page's contents.

If nothing has been studied yet, say so and offer `/study-conversations` (`$study-conversations` in Codex).

The page contains quotes from private sessions. Its files live in `~/.coding-agent-self-improvement/ui/`.
Do not copy it into a repository or share it without the user checking it.
