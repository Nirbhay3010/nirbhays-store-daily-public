---
name: today
description: Build the person's daily work plan (about 7 to 8 hours) from Linear or Plane, GitHub PRs, local unpushed work, notes and pasted meeting notes, written for the audience in their config. Use when the user types /daily:today, or asks for "today's plan", "the daily plan" or "what are we doing today". Arguments, if any, are meeting notes to fold in; the single argument "scheduled" marks an unattended run.
---

# Today: the daily plan

Each morning this produces one plan for the day: what gets finished and started, sized to the configured hours, in plain language for the configured audience. It drafts, shows the draft, and stops. Nothing is sent or changed without an approval in chat, except what the person turned on in their config: with time tracking set to `auto`, approving the plan also sets up Hubstaff (step 6), and with posting set to `auto` it also posts the plan, and a weekday schedule can build and post it with nobody watching ("Scheduled run").

## Files

- `<home>` is `$DAILY_HOME` if set, else `~/.config/daily`. gather.py's first line shows it as `home=`.
- `<home>/config.json` holds every personal value. Its shape is in `config.example.json` next to this file.
- `<home>/plans/YYYY-MM-DD.md` holds one approved plan per day.
- `<home>/carryover.md` holds untracked items that are not in Linear or Plane.
- `<home>/secrets/` holds the Slack token and Plane keys. Never read or print anything in it.
- `<skill dir>` is this skill's base directory. The harness shows it when the skill loads. If it does not, use the folder that holds this SKILL.md.

## 0. First run

Run `python3 <skill dir>/gather.py` with a 5-minute Bash timeout (`timeout: 300000`); a slow GitHub can make it take about two minutes. If it exits with code 2, it names the config path and what is wrong. Fix that before anything else. If it exits with 0, keep its output for step 1.

If the config is missing:
1. Run `gh auth status` to see which GitHub accounts are logged in. Then ask the person, in one message, for:
   - their name, and who reads the plan (for example "my lead and the team");
   - their GitHub login and the GitHub orgs to search; if `gh auth status` listed several accounts, show them and ask which account goes with which org;
   - whether each merged PR needs a dev deploy check in their team (default no);
   - the repo folders to scan for unpushed work, and worktree folders if any (globs and `~` are fine);
   - where their tickets live: Linear (the default), Plane, or both. For Linear, the team whose unassigned Todo items count as team asks (optional). For each Plane workspace: its slug (the part after the site address in its URL), the site address if Plane is self-hosted, the project identifiers to read (none means every project) and whether unassigned Todo items count as team asks;
   - the hours to fill (default target 7.5, max 8);
   - notes or memory index files to scan for pending items (optional);
   - if they use the timelog plugin: once a plan is approved, should creating Hubstaff tasks for its tickets, and starting the timer on its first ticket, each happen automatically, after asking, or not at all (default: after asking).
2. Write `<home>/config.json` in the shape of `config.example.json`. An org whose account or login differs from the top level becomes an object in `github.orgs` with only the keys that differ: `{"org": "...", "author": "..."}` for another login, `{"org": "...", "gh_user": "..."}` for another account. Leave `gh_user` out of an org entry to use the top-level account; `"gh_user": ""` means gh's active account. Set `linear` to `false` if they don't use Linear. Add one `plane` entry per Plane workspace: `{"workspace": "...", "projects": [...], "team_asks": false}`, plus `"url": "https://..."` for a self-hosted site. Set `merged_prs_need_deploy_check` from their answer, and `time_tracking.tasks` and `time_tracking.timer` to `auto`, `ask` or `off` from theirs. Keep the default `tie_breaks` unless they give another order. Set `slack.post` to `off`; the person turns posting on later (see "Posting").
3. Show the file and ask them to confirm it. For each Plane workspace, tell them to create a personal access token in Plane (Profile Settings, Personal Access Tokens), then run `python3 <skill dir>/plane.py auth <workspace>` in their own terminal and paste it at the hidden prompt. Never ask for the key in chat. Then run `gather.py` again and go on.

If only some keys are missing, ask for those and update the file.

## 1. Gather (read-only, in parallel)

Tell the person it takes a minute or two.

- **Script:** reuse step 0's output if gather.py ran there without a config problem. Otherwise run `python3 <skill dir>/gather.py` with a 5-minute Bash timeout. It prints:
  - the time tracking modes, `time_tracking: tasks=<mode> timer=<mode>`, used in step 6;
  - the posting mode, `posting: <mode> to <channel>`, used in "Posting";
  - where tickets come from, `trackers: ...`: `linear` unless the config turned it off, and each Plane workspace;
  - local work: branches with commits on no remote (last 14 days) and worktrees with uncommitted changes (any age);
  - the last plan's items and the carry-over list;
  - the GitHub login used for each org;
  - their open PRs in each configured org, with review, CI and merge state;
  - PRs merged since `since` (done; each needs a dev deploy check only when `merged_prs_need_deploy_check` is true);
  - PRs waiting on their review;
  - for each Plane workspace, a `Plane <workspace>` section, then a closing `Plane result`.

  `since` is the date of the last saved plan, so Mondays cover the weekend; with no saved plan it is the previous working day.

  Reading the local work lines:
  - `ahead=N` counts commits that are on no remote. `dirty=N` counts uncommitted files.
  - `upstream gone (probably merged) | ahead=N`: the upstream branch no longer exists (often merged and deleted). Mention it once in the chat as cleanup: "remote branch gone, probably merged; delete it?" Plan it only if the person says it was not merged. If `dirty` is above 0, plan the uncommitted changes.
  - `<repo> | <branch> | no commits yet | dirty=N`: a new branch with uncommitted files. That is work.
  - `<repo> | no remote-tracking refs (bare clone? ...)`: the repo is bare (a bare clone or mirror) and has nothing to compare against, so only branches checked out in scanned folders are listed, and `ahead=N` counts commits on no other local branch. Pass the hint on in the chat.
  - `<entry> | not found`, `<folder> | not a git repo` and `<folder> | no commits yet | dirty=N` point at `repos` entries to fix; a new repo's uncommitted files are work. `<folder> | failed (...)` and `<repo> | failed (...)` mean git could not read that folder or repo. Mention these in the chat.

  On the GitHub side, a line saying an org failed or timed out, or `<org>: N PRs not checked`, means that source is missing or partial; the closing `GitHub result` section then says `partial` instead of `complete`. `<org>: none` means the search found nothing; if that looks wrong, check the login printed for that org.
- **Plane:** gather.py's `Plane <workspace>` sections hold the same groups as the Linear queries below: mine in progress, mine todo, mine backlog, team asks (only when `team_asks` is on), urgent and open items updated in the last 14 days with whose they are, and mine done since `since`. Each line is `ID | state (group) | priority | updated | title`. A `failed (...)`, `no such project`, `not read after the rate limit` or `stopped after` line means that workspace is missing or partial, and `Plane result` then says `partial`; say so in the chat. A `read the newest N work items` line only says how far back it looked. When a key is missing or refused, the line names the command the person runs in their own terminal.
- **Linear:** only when the `trackers:` line lists `linear`. Use whichever Linear MCP tools are available (any server with a `list_issues` tool). Ask for title, status, priority, team, project and updatedAt. Parameter names below are the official Linear server's; adapt them to the server you have.
  - `assignee: me`, `state: started` (In Progress and In Review)
  - `assignee: me`, `state: unstarted` (Todo)
  - `assignee: me`, `state: backlog`, limit 100
  - only if `linear.team` is set: `team: <linear.team>`, `assignee: null`, `state: unstarted` (team asks)
  - `priority: 1`, `updatedAt: -P14D`, no assignee or team filter (production problems and urgent bugs anywhere in the workspace). Leave out done and cancelled items in the query itself: if the state filter takes one value (the official server's does), run the query once per open state type, `triage`, `backlog`, `unstarted` and `started`. Fetch further pages while `hasNextPage` is true, at most 3 pages per query.
  - `assignee: me`, `completedAt: <since>` (done since the last plan)

  If no Linear tools are available, say so in the chat and plan from the rest.
- **Notes:** read each file in `notes_files`. Keep only lines that say something is still pending: unpushed, awaiting a go, not enabled, held, to send, to decide. Skip history.
- **Meeting notes:** if the person passed notes as arguments or pastes them, pull out the action items, deadlines and decisions. Asks for the person become candidates. Asks for other people go under "Waiting on others". Never save the notes verbatim anywhere: not in the plan file, not in `carryover.md`. Only short action items in your own words go there. Client names and transcript content stay out of the plan and the carry-over list.

If a source fails (MCP down, gh token missing), say which one in the chat and plan from the rest.

## 2. Prioritize

Rank candidates in this order. Inside a level, break ties in the `tie_breaks` order from the config.

1. Production problems and Urgent bugs that are the person's or unassigned. One assigned to someone else is theirs: leave it out of the plan and mention it in the chat lines.
2. Finish what is started: PRs waiting to merge, red CI, merged PRs needing a dev deploy check (only when `merged_prs_need_deploy_check` is true; a merged PR whose ticket is Done already has its evidence, so skip it), In Review items, unpushed branches and uncommitted changes, then In Progress items. Unfinished items from the last plan go here. Otherwise merged PRs are done: list them under "Since last plan".
3. Asks with a date, from the audience, or from the meeting notes.
4. High priority, then Medium priority Backlog and team Todo items.

Never plan:
- Items waiting on a product decision. They go under "Needs a decision".
- Items whose next step belongs to someone else. They go under "Waiting on others", with who and what.
- Draft PRs untouched for over 14 days, unless their ticket is picked anyway. Mention them once as parked in the chat, not in the message.
- Branches marked `upstream gone (probably merged)`, unless the person says they were not merged. Their uncommitted changes (`dirty` above 0) can be planned.

## 3. Size the day

Tickets have no estimates, so give each item one of these. Count the full delivery loop: review, tests, a check in the running app and CI. When `merged_prs_need_deploy_check` is true, add the deploy check, and a dev deploy check with evidence on its own is 1 h.

| Hours | Typical work |
|---|---|
| 0.5 | Merge and verify a green PR, flip a flag with evidence, answer a decision |
| 1 | Small fix with a test, reviewing a teammate's PR |
| 2 | A contained bug fix across a few files, with tests and a browser check |
| 3 | A feature slice, or a fix that spans two repos |
| 4 | The most for one item. Anything bigger gets a slice with a visible outcome ("first PR: ...") |

The sizes only fill the day. They go in the saved plan, never in the message. Fill to `hours.target`. Stop at `hours.max`. Waiting items count as zero. What does not fit goes under "Next if time allows" (at most three).

## 4. Draft

Write for the `audience` in the config: plain words, the outcome a person will see, the ticket ID in brackets. Never put hours on items. The title carries the total, as in the example, only when gather's `hours in message:` line says `yes`; with `no` the title is just `*Plan for Wed 9 Dec*` and the message mentions no hours at all. No file names, branches, PR numbers, commands or internal jargon. No em or en dashes. Slack markup only (`*bold*`, numbered lines).

```
*Plan for Wed 9 Dec* (about 7.5 h)
Since last plan: done ABC-101, ABC-102. Carried over: ABC-103.
1. Release the searchable filter dropdowns to dev (ABC-104).
2. Fix the export that drops accented names (ABC-105).
3. ...
*Waiting on others:* Sam, merge order for the billing PRs (ABC-106)
*Next if time allows:* the two remaining year-end reports (ABC-107, ABC-108)
*Needs a decision:* cancelling a task that has approved but unpaid work (ABC-109)
```

Leave out any section that would be empty. Then, in the chat only (not in the message), add at most four short lines for the person: why the top items won, what was left out and why, and anything a source could not show (for example "calendar not connected, so meetings are not subtracted").

## 5. Approve, save, send

- Show the draft in a code block so it pastes cleanly.
- Ask for changes. Apply them and show the new draft.
- When the person approves it and timelog's tools are available, do step 6's parts 1 and 2 first, in that same turn: the timer may only start within 2 minutes of the approval.
- Save `<home>/plans/YYYY-MM-DD.md` (create the folder if needed):

  ```
  # Plan YYYY-MM-DD
  ## Message
  <the approved text>
  ## Items
  | ID | Hours | Kind | Status when planned |
  ## Not planned
  - <ID or item>: waiting / decision / next / parked
  ```

  Carry-over items without a ticket use a short slug as the ID. If today's plan file already has a `## Posted` section, the plan went out already: keep that section unchanged at the end of the new file.
- Update `<home>/carryover.md`. Remove items the sources show as done. Add new untracked items the person mentions, one line each: `- [ ] <item> (added YYYY-MM-DD)`. Ask before removing anything the sources cannot prove done. If the file is missing, start it with `# Carry-over (untracked items, not in Linear or Plane)`.
- Finish step 6. Then post as "Posting" says for the mode; with posting `off`, stop: the person pastes the message.

Linear is not changed by this skill unless the person asks. If they ask to assign picked team items to them or move items to In Progress, name each change and wait for their yes before making it. Plane is read-only here: if they ask for a Plane change, tell them to make it in Plane.

## 6. Time tracking

Only when the timelog plugin's MCP tools are available: tool names containing `timelog`, including `tasks`, `create_task` and `switch`. The modes come from gather.py's `time_tracking:` line. Each is `auto` (do it without asking: the person's standing yes, given in their config, for that one action), `ask` (ask once, act only on a yes) or `off` (skip). `off` only stops this skill; timelog itself still follows tickets the person names in prompts.

timelog lets an agent start a stopped timer only within 2 minutes of the person's prompt, so parts 1 and 2 come first, right after the approval and before saving the plan (step 5). If both modes are `ask`, ask both questions in one message; the person's answer is a new prompt and restarts those 2 minutes.

1. **Tickets.** Call timelog's `status` once; look up tasks only for item 1 now (part 2), the rest in part 3. Its `mappings` list each folder's `project` and `ticket_prefixes`. A planned ticket belongs to the project whose prefixes include the ticket's prefix; skip tickets no mapping covers. If mappings with different projects share a prefix, ask the person which project those tickets go to. A ticket has a task when `tasks`, called with its `project` and `query` set to the ticket ID, returns a name that starts with the ticket ID (after an optional `[` or `(`) followed by a character that is not a letter or digit, or by the end of the name. The query matches anywhere in a name, so `ABC-12` also returns "ABC-123 ...".
2. **Start the day** (`timer` mode), on item 1 of the plan only:
   - Skip it, saying why in one line, if item 1 has no ticket or no mapping covers it, or if `status` shows `hands_off` true (the person set the timer by hand). Approving the plan means starting item 1, so a timer timelog started on another ticket does move.
   - Find item 1's task. If it has none, create it now when `tasks` mode is `auto` (or `ask` and the person said yes) with `create_task`, passing `ticket`, `title` (its ticket's title) and `project`. If it still has no task, skip the timer and say so.
   - `auto`: call `switch` with item 1's `ticket` and its `project`. `ask`: ask "Start the timer on <ticket> <title>?" and call `switch` only on a yes, in that reply's turn.
   - Pass timelog's reply on as it is, including a refusal. Never call `stop`, never retry a refused `switch`, and never drive the tracker any other way.
3. **Other tasks** (`tasks` mode), for every covered ticket part 2 did not handle (all of them when part 2 was skipped): make all the `tasks` calls in one message, in parallel. For the tickets with no task:
   - `auto`: call `create_task` for each, with `ticket`, `title` and `project`.
   - `ask`: if not already asked, ask once, "Create Hubstaff tasks for the N planned tickets that have none?", and create them only on a yes.
   - Report what was created and any errors. Never create tasks in `off` mode or, in `ask` mode, without a yes.
4. **Through the day** (`timer` mode): timelog moves the timer by itself when a prompt names a ticket. When the work moves to another planned ticket that the prompt did not name: in `auto`, call `switch` with that ticket and its `project`; in `ask`, ask first; in `off`, do nothing.

If there are no covered tickets, skip this step without a word.

## Posting

`slack.post` in the config is `off` (the default), `ask` or `auto`; in older configs `false` and `true` mean `off` and `ask`. Posting runs `python3 <skill dir>/post.py send` with a 2-minute Bash timeout. It posts the saved plan's `## Message` to `slack.channel_id` as the person, with the Slack user token they stored with `post.py auth` in their own terminal. Never ask for a token in chat, and never read or print anything in `<home>/secrets/`.

After the plan is saved (step 5):
- `off`: stop. The person pastes the message.
- `ask`: ask in a paragraph of its own, "Post this plan to <channel>?", and run `post.py send` only on a yes.
- `auto`: run `post.py send` without asking. The person's approval of the plan is the review.

Pass post.py's one-line result on. It posts each day's plan once: it keeps its own record of each post in `<home>/state/posted/` and adds a `## Posted` section to the plan file for people to read. So when the person revises a plan that already went out, save the revision (keeping `## Posted`), don't post it, and tell them to edit the Slack message by hand.

## Scheduled run

With the single argument `scheduled`, `schedule.py` started this run on a weekday with nobody watching. Nobody can answer, so ask nothing and wait for nothing: where a step says to ask, skip that action instead. Write only to today's files in `<home>/plans/` and to `carryover.md`; never edit `config.json` or anything else, even where a step says to fix the config. Otherwise it runs like a normal run, except:

- `schedule.py` starts this run only when today has no plan yet. Start by running gather.py (step 1, with no meeting notes); it shows `<home>`. This run allows only the commands this skill writes, run exactly as written: add nothing to them (no `;`, `&&`, `|`, redirects or `echo`), since the Bash tool already reports the exit code. If one is refused permission, run it again exactly as written, once. Never run `post.py send` a second time: if it fails, end with its error. Other tools that are refused aren't needed here.
- After gathering, check the sources. Stop if gather.py exited with an error, its `GitHub result` or `Plane result` section says `partial`, or the `trackers:` line lists `linear` and no Linear tools are available or any Linear query failed. Also stop if the `posting:` line isn't `auto`. To stop, save the draft as `<home>/plans/YYYY-MM-DD.draft.md` (it never counts as a plan) and end with one line, `NOT POSTED: <which source or setting, and why>`. Never post a plan built without its trackers or GitHub.
- Otherwise the draft counts as approved; `slack.post: auto` is the person's standing yes. Just before saving, Read `<home>/plans/YYYY-MM-DD.md`: the person may have approved a plan meanwhile. If it exists, never overwrite it; go to the last bullet. If not, save the draft as in step 5. In `carryover.md`, only remove items the sources show as done.
- Step 6: never start the timer (skip part 2; the person isn't there). Do part 3 only when `tasks` mode is `auto`.
- Post: run `python3 <skill dir>/post.py send` with a 2-minute Bash timeout. End with one line: `POSTED` if it worked, else `NOT POSTED: <its error>`.
