# daily

`/daily:today` drafts your plan for the day (about 7 to 8 hours) from Linear or Plane, your GitHub PRs, unpushed local work, your notes and any meeting notes you paste. It shows the draft and stops. Nothing is posted or changed without your yes in chat, unless you turn on automatic posting or the weekday schedule (below).

## Install

Claude Code clones plugins over SSH. If your GitHub account has no SSH key, set `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` before starting Claude Code (for example, add `export CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` to your shell profile).

In Claude Code:

```
/plugin marketplace add Nirbhay3010/nirbhays-store-public
/plugin install daily@nirbhays-store
```

## Update

Updates are not automatic. To get the latest version, run this in a terminal and restart Claude Code:

```
claude plugin marketplace update nirbhays-store
claude plugin update daily@nirbhays-store
```

## Requirements

You need `python3` (3.9 or newer), `git`, and `gh` logged in. If you set `gh_user` (at the top or for an org), the script runs `gh auth token --user`, which needs gh 2.40 or newer. A Linear MCP server is optional; without one the plan skips Linear and says so. Plane is read with your own API key (see [Plane](#plane)). If the timelog plugin is installed, approving the plan can create Hubstaff tasks for its tickets and start the timer on the first one; `time_tracking` decides whether each happens automatically, after asking (the default), or not at all. (timelog itself still follows tickets you name in prompts.)

## Settings

The first `/daily:today` asks for your settings and writes `~/.config/daily/config.json`. Set `$DAILY_HOME` to use another folder. See `skills/today/config.example.json`.

| Key | Meaning |
|---|---|
| `name` | Your name |
| `audience` | Who reads the plan, for example "my lead and the team" |
| `github.author` | GitHub login whose PRs to list (required unless every `github.orgs` entry sets its own `author`) |
| `github.orgs` | Orgs to search, one search per org (required). An entry is an org name, or an object with `org` and only the keys that differ for that org: `author`, `gh_user`. Leave `gh_user` out to use the top-level account; `""` means gh's active account |
| `github.gh_user` | Optional `gh` account to use when several are logged in (needs gh 2.40 or newer); leave it out or `""` for gh's active account |
| `repos` | Repo folders to scan for unpushed or uncommitted work (globs and `~` are fine) |
| `worktree_globs` | Extra folders to scan, as globs (`~/code/worktrees/*`) |
| `linear` | `{"team": "..."}`, where `team` is an optional team whose unassigned Todo items count as team asks; or `false` if you don't use Linear |
| `plane` | Optional list of Plane workspaces, one object each: `workspace` (its slug), `url` (only for a self-hosted site; the default is Plane Cloud), `projects` (identifiers such as `WEB`; empty reads every project) and `team_asks` (`true` to list unassigned Todo items as team asks). See [Plane](#plane) |
| `hours.target`, `hours.max` | Hours to fill, and the hard stop |
| `hours.in_message` | Whether the posted plan's title shows the day's total hours (default true). Items never show hours |
| `tie_breaks` | Order for breaking ties inside a priority level |
| `notes_files` | Optional notes or memory index files to scan for pending items |
| `merged_prs_need_deploy_check` | `true` if each merged PR needs a dev deploy check in your team (default `false`: merged PRs count as done) |
| `time_tracking.tasks`, `time_tracking.timer` | `auto`, `ask` (default) or `off`: create Hubstaff tasks for the plan's tickets, and start the timer on its first ticket, once you approve the plan. Needs the timelog plugin |
| `slack.post` | `off` (default), `ask` (asks before posting each plan you approve) or `auto` (posts each plan you approve, and lets the schedule post without review). See [Posting to Slack](#posting-to-slack) |
| `slack.channel_id` | The channel's ID, such as `C0123ABCD` (in Slack: open the channel's details; the ID is at the bottom) |
| `schedule.time` | Weekday time for the schedule, `HH:MM` local (default `11:30`). Run `install` again after changing it |
| `schedule.allowed_tools` | Extra tools the unattended run may use: list your Linear server's read tools here, for example `mcp__linear-initech__list_issues` |
| `schedule.mcp_servers` | MCP servers the unattended run needs, by name as Claude Code knows them, for example `["linear-initech"]`. They're copied from `~/.claude.json` (user or local scope; not `.mcp.json` files or claude.ai connectors) into `secrets/mcp.json`, and their saved logins carry over |
| `schedule.skill_dir`, `schedule.timelog_dir` | Optional; where the installed daily skill and timelog plugin live, if the schedule can't find them |

The same folder holds `plans/YYYY-MM-DD.md` (one per approved plan), `carryover.md` (untracked items), `secrets/` (the Slack token and Plane keys) and `logs/` (the schedule's runs).

The commands below run the plugin's scripts. In a terminal, first set `D` to the installed skill folder (or use `skills/today` in a clone of this repo):

```
D=$(ls -td ~/.claude/plugins/cache/nirbhays-store/daily/*/skills/today | head -1)
```

## Plane

`/daily:today` reads Plane tickets itself, with your own API key, alongside Linear or instead of it. It needs Plane 0.28 or newer, served over https.

1. Add a `plane` entry to the config, for example `{"workspace": "acme", "projects": ["WEB", "OPS"], "team_asks": false}`. For a self-hosted Plane, add `"url": "https://plane.example.com"`. Set `"linear": false` if you don't use Linear.
2. In Plane, open Profile Settings, then Personal Access Tokens, and add a token.
3. Run `python3 "$D/plane.py" auth acme` and paste the token at the hidden prompt. It is checked with Plane and saved under `~/.config/daily/secrets/`, readable only by you. Never paste it into a chat.

Plane's API can't filter by assignee, so each run reads the listed projects' work items, newest first, up to 1,000 per project, and keeps what the plan uses. Older items in a bigger project are not checked, and the snapshot says so. Plane allows 60 requests a minute per key, about one per project and one per 100 items, so list your projects rather than reading a workspace with dozens of them; when the limit is hit, the projects after it are not read that run, the day's Plane result is partial, and the weekday schedule then posts nothing. Public projects you haven't joined are skipped. Ticket IDs such as `WEB-12` work with timelog when a folder's mapping lists `WEB` among its ticket prefixes.

## Posting to Slack

Plans post as you, through a small Slack app of your own:

1. At api.slack.com/apps, choose Create New App, then From a manifest, pick your workspace, and paste:

   ```yaml
   display_information:
     name: Daily plan
   oauth_config:
     scopes:
       user:
         - chat:write
   settings:
     token_rotation_enabled: false
   ```

2. Install it to the workspace and copy the User OAuth Token (`xoxp-...`) from OAuth & Permissions.
3. Run `python3 "$D/post.py" auth` and paste the token at the hidden prompt. It is checked with Slack and saved to `~/.config/daily/secrets/slack_token`, readable only by you. Never paste it into a chat.
4. Set `slack.channel_id` and `slack.post` in the config, then run `python3 "$D/post.py" test` to post a test message to your own DMs.

Each day's plan posts once (post.py keeps its own record in `state/posted/`); a revised plan after that is yours to edit in Slack. A message holding anything token-shaped, or a mass mention such as `<!channel>`, is never posted.

## Weekday schedule (macOS)

With `slack.post: auto` (install refuses otherwise), the schedule builds and posts your plan every weekday at `schedule.time` without review. If you approved a plan by hand earlier that day, it posts that one instead. It never posts a plan built without its trackers (Linear, Plane) or GitHub: when one can't be read, it saves a draft, posts nothing and shows a Mac notification. It creates Hubstaff tasks when `time_tracking.tasks` is `auto`, and never starts the timer. If the Mac was asleep at that time, a run more than 2 hours late posts nothing and notifies you.

```
python3 "$D/schedule.py" install      # or: install --time 09:45
python3 "$D/schedule.py" run          # try it now
python3 "$D/schedule.py" uninstall
```

It needs Claude Code 2.1 or newer, from your PATH or the VS Code extension, checked on each run. The run is fenced in. It starts in an empty folder (`run/` here) and loads none of your settings files, so none of their allow rules apply. It approves only its own list:

- the skill's two commands, exactly as written;
- reading `plans/`, `carryover.md`, `config.json` and your `notes_files`;
- writing today's plan file and `carryover.md`;
- timelog's `status` and `tasks`, plus `create_task` when `time_tracking.tasks` is `auto`;
- the tools in `schedule.allowed_tools`.

It is denied the Slack token, the config, its own records and timelog's `switch` and `stop`. Name your Linear server in `schedule.mcp_servers` and its read tools in `schedule.allowed_tools`; never its write tools. Each day's log is in `~/.config/daily/logs/`. If your repos are under Desktop or Documents, macOS may keep the job out of them; the plan then lists them as not found, and the log shows it. After a plugin update, run `install` again to pick up a newer schedule script.

## Other agents

`skills/today/SKILL.md` is a standard skill file. The snapshot script runs on its own:

```
python3 skills/today/gather.py [--home DIR]
```

`post.py` and `schedule.py` take the same `--home`.

## Tests

From the repo root:

```
python3 -m unittest discover -s tests -t . -v
```
