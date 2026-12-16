# THE CLOUD PICKER: your Claude picks clips every morning and evening (kit 1.9.0, 16 Dec 2026)

Kamay, 16 Dec 2026: every affiliate's factory must run 24/7 fully automatically on their own
Claude Pro. Before 1.9.0 the kit picked clips once a week, in a scheduled task on the member's
computer: it only ran while the computer was on. The cloud picker is a **scheduled task in the
cloud** (formerly "routine") on the member's own Claude account. It runs twice a day with the
computer off, the way the pilot account (KT) and Awakened Rise ran: GitHub stocks, transcribes,
cuts and posts; the picker only chooses the moments and writes the plans.

It costs nothing extra: it uses their Claude Pro (each run counts against their Pro usage, like
a chat). One factory, two lean runs a day. Run 1 skips in seconds when the queue is full.

## How you (their Claude) set it up - once, about 3 minutes
1. **Already set up?** If `my_brand/picker.json` exists, it is done: never make a second one.
2. Read their transcript key from `~/.REPO-NAME.keys` (line `TRANSCRIPT_KEY=`). Never print it,
   never show it in the chat.
3. Create the scheduled task with your own scheduling tool (in Claude Code: the `/schedule`
   command or its tool). If you have none, ask them to type `/schedule` in this session, or open
   **claude.ai/code/routines → New** with them, and fill in:
   - **Name:** `My Factory clip picker`
   - **Repository:** this factory (their own GitHub copy). Leave the default `claude/` branches.
   - **Environment:** Default
   - **Schedule:** every day at 6:17 AM and 6:17 PM their time (custom cron
     `17 6,18 * * *` in their time zone). Never more often than every 6 hours.
   - **Prompt:** the text below, with REPO and THE-KEY filled in.
4. Run it once now (**Run now**, or `/schedule run`). Wait for it to finish and check that a
   `claude/plans-...` branch arrived and `plans-merge` took it (Actions tab, green). If it
   failed, read the run, fix the cause, run it again. Never leave it broken.
5. Write `my_brand/picker.json`: `{"cloud_picker": "My Factory clip picker", "since": "YYYY-MM-DD", "times": "6:17 AM and 6:17 PM"}`,
   commit and push it.
6. Tell them in one line: *"Your Claude now picks new clips in the cloud every morning and
   evening, even with your computer off. Nothing for you to do."*

## The prompt (fill in REPO and THE-KEY)
```
You are the clip picker for REPO, an Affiliate Factory copy (Kevin Trudeau clips). GitHub Actions stocks, cuts, builds and posts. You only choose the moments and write plan files. Spend nothing and use no outside AI keys. Work alone: no subagents.

0. Setup: if a tool named add_repo (it may be deferred: search for it) is available, attach REPO with access "push" first, then work in that clone. If there is none, the repository is already attached to this task: go on.
1. Gate: python factory/queue_gate.py
   SKIP -> reply with that line and stop. MOVIE ONLY -> do only what it says. PLAN -> go on.
2. Prep: TRANSCRIPT_KEY='THE-KEY' python factory/routine_prep.py --max 4
   Set the key only on that command. Never write it into a file, commit, branch, message or report.
3. Read the `plan` section of CLAUDE.md, my_brand/BRAND.md and my_brand/hooks.json, then factory/PLANNING.md, and follow PLANNING.md step by step. my_brand wins on taste: lane, voice, hooks. Read each work/<id>_blocks.txt once. Never read code.
4. Pick only moments where Kevin himself speaks (no guest, host or caller), starting and ending on a whole sentence, inside the brand's lane. Build each hook from what Kevin says in the clip's first seconds, following my_brand/hooks.json, and make sure the clip pays it off. New moments only: never re-cut a minute an existing plan uses. Clip folders are KT_<ONEWORD>, never AR_. Aim for 8-12 clips; never pad with a weak one.
5. Write the plans in factory/plans/. Run python factory/check_plan.py on all new plans in one call. Fix what it prints until they pass; drop any clip you can't fix.
6. Commit only factory/plans/ (plus factory/source_plan.json, append only, if the prep says the list ran out) to a new branch claude/plans-<YYYY-MM-DD>-<UTC hour> and push it. GitHub merges and builds it. Never push to main. Never commit work/ (decrypted transcripts; the repository is public).

Stop at once on SKIP, after the push, or when a command fails: then report exactly which command failed and its error, and don't work around it. Never post anything, never change keys, secrets, workflows or any other file. Finish with one short line: clips planned, or SKIP.
```

## Members set up before 1.9.0
At their next `plan` or `update`, if `my_brand/picker.json` is missing, set the cloud picker up
(steps above) before planning, and tell them in the one line of step 6. Their Monday task stays:
it still installs updates that change workflow files and gives them the weekly report.
