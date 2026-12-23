#!/usr/bin/env python3
"""Run /daily:today on weekdays through macOS launchd and post the plan to Slack.

  schedule.py install [--time HH:MM] [--claude PATH]   install and load the job (macOS)
  schedule.py uninstall                                 unload and remove it
  schedule.py run                                       what the job runs (also safe by hand)
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import glob
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

LABEL = "com.nirbhays-store.daily"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
INSTALLED = Path.home() / ".claude" / "plugins" / "installed_plugins.json"
CLAUDE_JSON = Path.home() / ".claude.json"
PATH_ENV = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
TIMELOG = "mcp__plugin_timelog_timelog__"
RUN_SECONDS = 20 * 60
LATE = dt.timedelta(hours=2)
MIN_CLAUDE = (2, 1)


class ScheduleError(Exception):
    """A failure whose message is safe to print."""


def read_config(home: Path) -> dict:
    path = home / "config.json"
    try:
        cfg = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise ScheduleError(f"cannot read {path} ({type(e).__name__})") from None
    if not isinstance(cfg, dict):
        raise ScheduleError(f"{path} must hold a JSON object")
    return cfg


def config(home: Path) -> dict:
    sched = read_config(home).get("schedule")
    return sched if isinstance(sched, dict) else {}


def post_mode(home: Path) -> str:
    """slack.post as gather.py reads it: false and true mean off and ask."""
    slack = read_config(home).get("slack")
    raw = slack.get("post") if isinstance(slack, dict) else None
    return "off" if raw is None or raw is False else "ask" if raw is True else str(raw)


def parse_time(text: str) -> tuple:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", text or "")
    if not m:
        raise ScheduleError(f"schedule time must be HH:MM, got {json.dumps(text)}")
    return int(m.group(1)), int(m.group(2))


def claude_version(claude: str) -> Optional[tuple]:
    try:
        out = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    return tuple(int(x) for x in m.groups()) if m else None


def find_claude(explicit: Optional[str]) -> Tuple[str, tuple]:
    """A Claude Code new enough for plugin skills: the one given, else PATH, else the newest VS Code copy.
    Checked on every run, so an editor update that replaces its copy doesn't break the job."""
    vscode = glob.glob(str(Path.home() / ".vscode" / "extensions" / "anthropic.claude-code-*"
                           / "resources" / "native-binary" / "claude"))
    candidates = [explicit] if explicit else [shutil.which("claude", path=PATH_ENV), *reversed(sorted(
        vscode, key=lambda c: [int(x) for x in re.findall(r"\d+", Path(c).parents[2].name)]))]
    seen = []
    for claude in filter(None, candidates):
        version = claude_version(claude)
        if version and version[:2] >= MIN_CLAUDE:
            return claude, version
        seen.append(f"{claude} ({'.'.join(map(str, version)) if version else 'does not run'})")
    raise ScheduleError(f"no Claude Code {'.'.join(map(str, MIN_CLAUDE))} or newer; checked "
                        + (", ".join(seen) or "PATH and VS Code") + ". Update it, or pass --claude")


def plist_bytes(runner: Path, home: Path, claude: Optional[str], hour: int, minute: int) -> bytes:
    log = home / "logs" / "launchd.log"
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/python3", str(runner), "--home", str(home), "run",
                             "--due", f"{hour:02d}:{minute:02d}", *(["--claude", claude] if claude else [])],
        "StartCalendarInterval": [{"Weekday": day, "Hour": hour, "Minute": minute} for day in range(1, 6)],
        "EnvironmentVariables": {"PATH": PATH_ENV},
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
    })


def launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def install(home: Path, time_text: Optional[str], claude: Optional[str]) -> str:
    if sys.platform != "darwin":
        raise ScheduleError("the schedule uses macOS launchd; on Linux, run `schedule.py run` from cron instead")
    hour, minute = parse_time(time_text or config(home).get("time") or "11:30")
    if post_mode(home) != "auto":
        raise ScheduleError(f"slack.post is {post_mode(home)}; the schedule posts without review, so it needs "
                            f"slack.post set to auto first")
    found, version = find_claude(claude)
    # The job runs a copy, so it survives plugin updates that replace this folder.
    runner = home / "bin" / "daily-schedule.py"
    runner.parent.mkdir(parents=True, exist_ok=True)
    (home / "logs").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).resolve(), runner)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(plist_bytes(runner, home, claude, hour, minute))
    domain = f"gui/{os.getuid()}"
    launchctl("bootout", domain, str(PLIST))
    done = launchctl("bootstrap", domain, str(PLIST))
    if done.returncode:
        raise ScheduleError(f"launchctl bootstrap failed: {done.stderr.strip()[:200]}")
    return (f"Installed: weekdays at {hour:02d}:{minute:02d}. Today that runs {found} "
            f"({'.'.join(map(str, version))}). Logs go to {home / 'logs'}.")


def uninstall() -> str:
    launchctl("bootout", f"gui/{os.getuid()}", str(PLIST))
    if PLIST.exists():
        PLIST.unlink()
        return "Removed the daily schedule."
    return "No daily schedule was installed."


def installed(name: str) -> List[Path]:
    """Where Claude Code installed a plugin of this name, from its own record."""
    try:
        plugins = json.loads(INSTALLED.read_text()).get("plugins") or {}
    except (OSError, ValueError, AttributeError):
        plugins = {}
    return [Path(e["installPath"]) for key, entries in plugins.items()
            if key.split("@")[0] == name and isinstance(entries, list)
            for e in entries if isinstance(e, dict) and isinstance(e.get("installPath"), str)]


def skill_dir(home: Path) -> Path:
    """The installed daily skill: $DAILY_SKILL_DIR, schedule.skill_dir, or where Claude Code installed it."""
    explicit = os.environ.get("DAILY_SKILL_DIR") or config(home).get("skill_dir")
    for folder in [Path(explicit).expanduser()] if explicit else [p / "skills" / "today" for p in installed("daily")]:
        if (folder / "post.py").is_file():
            return folder
    raise ScheduleError("can't find the installed daily plugin; install it, or set schedule.skill_dir in the config")


def plugin_dirs(home: Path, skill: Path) -> List[str]:
    """The run loads no user settings, so no installed plugins either: name daily and timelog (if any) here."""
    explicit = config(home).get("timelog_dir")
    timelog = [Path(explicit).expanduser()] if explicit else installed("timelog")
    dirs = [skill.parents[1], *[d for d in timelog if (d / ".claude-plugin" / "plugin.json").is_file()][:1]]
    return [arg for d in dirs for arg in ("--plugin-dir", str(d))]


def mcp_config(home: Path) -> List[str]:
    """The MCP servers named in schedule.mcp_servers, copied from Claude Code's own config (user scope first, then
    any project's local scope) into a file only the person can read. Their saved logins carry over."""
    names = config(home).get("mcp_servers") or []
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ScheduleError("schedule.mcp_servers must be a list of MCP server names")
    if not names:
        return []
    try:
        known = json.loads(CLAUDE_JSON.read_text())
    except (OSError, ValueError):
        raise ScheduleError(f"cannot read {CLAUDE_JSON} to find schedule.mcp_servers") from None
    known = known if isinstance(known, dict) else {}
    projects = known.get("projects") if isinstance(known.get("projects"), dict) else {}
    scopes = [known.get("mcpServers"), *[p.get("mcpServers") for p in projects.values() if isinstance(p, dict)]]
    servers = {}
    for name in names:
        found = next((scope[name] for scope in scopes if isinstance(scope, dict) and name in scope), None)
        if not isinstance(found, dict):
            raise ScheduleError(f"no MCP server named {name} in {CLAUDE_JSON} (schedule.mcp_servers)")
        servers[name] = found
    path = home / "secrets" / "mcp.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"mcpServers": servers}, f)
    os.chmod(path, 0o600)
    return ["--mcp-config", str(path)]


def claude_args(home: Path, skill: Path, day: str) -> List[str]:
    """The headless run, fenced in. Only the project's settings load (none, from its empty working folder), so the
    person's user and local settings and their allow rules don't apply. It may run the skill's two commands exactly
    as written, read its own files and the notes files, write only today's plan and the carry-over list, and use
    timelog's read tools (and create_task when tasks are auto). The token, the config and the timer are denied."""
    cfg, sched = read_config(home), config(home)
    extra = sched.get("allowed_tools") or []
    if not isinstance(extra, list) or not all(isinstance(t, str) for t in extra):
        raise ScheduleError("schedule.allowed_tools must be a list of tool names")
    notes = cfg.get("notes_files") if isinstance(cfg.get("notes_files"), list) else []
    tracking = cfg.get("time_tracking") if isinstance(cfg.get("time_tracking"), dict) else {}
    timelog = ["status", "tasks", *(["create_task"] if tracking.get("tasks") == "auto" else [])]
    allow = ["Skill", f"Read(/{home}/plans/**)", f"Read(/{home}/carryover.md)", f"Read(/{home}/config.json)",
             *[f"Read(/{Path(n).expanduser().resolve()})" for n in notes if isinstance(n, str)],
             f"Edit(/{home}/plans/{day}.md)", f"Edit(/{home}/plans/{day}.draft.md)", f"Edit(/{home}/carryover.md)",
             f"Bash(python3 {skill}/gather.py)", f"Bash(python3 {skill}/post.py send)",
             *[TIMELOG + t for t in timelog], *extra]
    deny = [f"Read(/{home}/secrets/**)", f"Edit(/{home}/config.json)", f"Edit(/{home}/bin/**)",
            f"Edit(/{home}/state/**)", TIMELOG + "switch", TIMELOG + "stop"]
    return ["-p", "/daily:today scheduled", "--setting-sources", "project", "--permission-mode", "dontAsk",
            *plugin_dirs(home, skill), *mcp_config(home), "--allowedTools", *allow, "--disallowedTools", *deny]


def notify(text: str) -> Optional[str]:
    """Show a Mac notification, passing the text as an argument so no quoting can break it. Returns why it failed."""
    if sys.platform != "darwin":
        return None
    script = ["-e", "on run argv", "-e", 'display notification (item 1 of argv) with title "Daily plan"', "-e", "end run"]
    try:
        r = subprocess.run(["osascript", *script, text], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return type(e).__name__
    return (r.stderr.strip()[:200] or f"exit {r.returncode}") if r.returncode else None


def posted(home: Path, day: str) -> bool:
    """post.py's own record, which the run can't write; the plan file's "## Posted" line is only for people."""
    return (home / "state" / "posted" / day).is_file()


def run_fenced(args: List[str], cwd: Path, env: dict, timeout: int, out) -> None:
    """Run in its own process group, so a timeout also stops whatever it started (such as a post.py send)."""
    proc = subprocess.Popen(args, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            cwd=str(cwd), env=env, start_new_session=True)
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        raise


def reason_from(log_text: str) -> str:
    """Why this run posted nothing: its last NOT POSTED line, else its last line of output."""
    lines = [ln.strip() for ln in log_text.rsplit("\n== ", 1)[-1].splitlines()[1:] if ln.strip()]
    flagged = [ln[len("NOT POSTED:"):].strip() for ln in lines if ln.startswith("NOT POSTED:")]
    return (flagged or lines or ["no output"])[-1][:200]


def run(home: Path, claude: Optional[str], due: Optional[str] = None, now: Optional[dt.datetime] = None) -> int:
    now = now or dt.datetime.now()
    today = now.date()
    if today.weekday() >= 5:
        print(f"{today}: weekend, nothing to do")
        return 0
    late = dt.timedelta(0)
    if due:
        hour, minute = parse_time(due)
        late = now - now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if late < dt.timedelta(0):
            # launchd runs a job missed in sleep once on wake; before today's time, today's own run still comes.
            print(f"{today}: a missed run catching up before {due}; today's {due} run will post")
            return 0
    day = today.isoformat()
    plan = home / "plans" / f"{day}.md"
    log = home / "logs" / f"{day}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    if posted(home, day):
        print(f"{today}: already posted")
        return 0
    with open(home / "schedule.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"{today}: another run is going")
            return 0
        with log.open("a") as out:
            out.write(f"\n== {now.isoformat(timespec='seconds')}\n")
        try:
            if late > LATE:
                raise ScheduleError(f"the {due} run started at {now:%H:%M} (the Mac was probably asleep); "
                                    f"run /daily:today by hand")
            mode = post_mode(home)
            if mode != "auto":
                raise ScheduleError(f"slack.post is {mode}; the schedule posts only when it is auto")
            skill = skill_dir(home)
            (home / "plans").mkdir(parents=True, exist_ok=True)
            # An empty folder the run can't write: no CLAUDE.md, settings or files of its own to pick up.
            cwd = home / "run"
            cwd.mkdir(parents=True, exist_ok=True)
            env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
            env.update(DAILY_HOME=str(home), TIMELOG_AUTOMATED="1")
            if plan.is_file():
                # Approved by hand earlier today: post that plan as it is.
                args, timeout = [sys.executable, str(skill / "post.py"), "send", "--plan", str(plan)], 60
            else:
                args, timeout = [find_claude(claude)[0], *claude_args(home, skill, day)], RUN_SECONDS
            with log.open("a") as out:
                run_fenced(args, cwd, env, timeout, out)
        except Exception as e:
            with log.open("a") as out:
                out.write(f"NOT POSTED: {e if isinstance(e, ScheduleError) else type(e).__name__}\n")
        if posted(home, day):
            print(f"{today}: posted")
            return 0
        reason = reason_from(log.read_text())
        failed = notify(f"Today's plan was not posted: {reason}")
        if failed:
            with log.open("a") as out:
                out.write(f"notification failed: {failed}\n")
        print(f"{today}: not posted ({reason})")
        return 1


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description="Schedule the daily plan.")
    ap.add_argument("--home", help="daily home folder (default: $DAILY_HOME or ~/.config/daily)")
    sub = ap.add_subparsers(dest="command", required=True)
    inst = sub.add_parser("install")
    inst.add_argument("--time", help="HH:MM, local time (default: schedule.time, else 11:30)")
    inst.add_argument("--claude", help="Claude Code binary (default: found on each run, PATH then VS Code)")
    sub.add_parser("uninstall")
    run_p = sub.add_parser("run")
    run_p.add_argument("--claude", help="Claude Code binary (default: found on each run)")
    run_p.add_argument("--due", help="HH:MM the run was scheduled for; it posts nothing if over 2 hours late")
    args = ap.parse_args(argv)
    home = Path(args.home or os.environ.get("DAILY_HOME") or "~/.config/daily").expanduser().resolve()
    try:
        if args.command == "install":
            print(install(home, args.time, args.claude))
        elif args.command == "uninstall":
            print(uninstall())
        else:
            return run(home, args.claude, args.due)
    except ScheduleError as e:
        print(f"daily: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
