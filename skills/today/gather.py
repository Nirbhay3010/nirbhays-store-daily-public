#!/usr/bin/env python3
"""Read-only snapshot for the daily plan: unpushed local work, the last plan, the carry-over list, GitHub PRs
and Plane work items. Linear is read by the agent through its Linear tools, not here."""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, Iterable, List, NoReturn, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plane

GH_TIMEOUT = 60
GH_DEADLINE = 90
GIT_TIMEOUT = 15
RECENT_DAYS = 14
PLAN_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}$")
VIEW_FIELDS = "number,title,isDraft,reviewDecision,mergeable,updatedAt,statusCheckRollup"
BRANCH_FIELDS = "%(refname)%09%(upstream:short)%09%(upstream:track)%09%(committerdate:unix)"


class Failed(Exception):
    """A command failed; the message is safe to print."""


def die(message: str) -> NoReturn:
    print(message, file=sys.stderr)
    sys.exit(2)


def run(args: List[str], timeout: float, env: dict | None = None) -> str:
    """Run a command and return its stdout, or raise Failed with a short reason."""
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           env=env, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise Failed(f"{args[0]} not found") from None
    except subprocess.TimeoutExpired:
        raise Failed(f"timed out after {timeout:.0f}s") from None
    if p.returncode:
        detail = (p.stderr.strip().splitlines() or [""])[0][:200]
        raise Failed(f"exit {p.returncode}" + (f": {detail}" if detail else ""))
    return p.stdout


def reason(e: Exception) -> str:
    return str(e) if isinstance(e, (Failed, OSError, plane.PlaneError)) else f"{type(e).__name__}: {e}"


def json_type(value) -> str:
    return {str: "a string", list: "a list", dict: "an object", bool: "true or false",
            type(None): "null"}.get(type(value), "a number")


def org_accounts(gh: dict) -> List[Dict[str, str]]:
    """Each configured org with its PR author and gh account; an org entry may override both.
    A ValueError's message completes a sentence that starts with the config path."""
    orgs = gh.get("orgs")
    if not orgs:
        raise ValueError("is missing github.orgs (a list)")
    if not isinstance(orgs, list):
        raise ValueError(f"has github.orgs as {json_type(orgs)}; it must be a list")
    for key in ("author", "gh_user"):
        if not isinstance(gh.get(key, ""), str):
            raise ValueError(f"has github.{key} as {json_type(gh[key])}; it must be a string")
    accounts = []
    for entry in orgs:
        e = {"org": entry} if isinstance(entry, str) else entry
        if not isinstance(e, dict):
            raise ValueError(f"has a github.orgs entry that is {json_type(e)}; it must be an org name or an object")
        for key in ("org", "author", "gh_user"):
            if key in e and not isinstance(e[key], str):
                raise ValueError(f"has github.orgs entry {json.dumps(entry)} with {key} as {json_type(e[key])}; "
                                 f"it must be a string")
        if not e.get("org"):
            raise ValueError(f"is missing the org name in github.orgs entry {json.dumps(entry)}")
        author = e.get("author") or gh.get("author")
        if not author:
            raise ValueError("is missing github.author")
        accounts.append({"org": e["org"], "author": author, "gh_user": e.get("gh_user", gh.get("gh_user", ""))})
    return accounts


def time_tracking(cfg: dict) -> Dict[str, str]:
    """The tasks and timer modes, each auto, ask or off; ask when unset."""
    tt = {} if cfg.get("time_tracking") is None else cfg["time_tracking"]
    if not isinstance(tt, dict):
        raise ValueError(f"has time_tracking as {json_type(tt)}; it must be an object")
    for key in tt:
        if key not in ("tasks", "timer"):
            raise ValueError(f"has time_tracking.{key}; the keys are tasks and timer")
    modes = {key: "ask" if tt.get(key) is None else tt[key] for key in ("tasks", "timer")}
    for key, mode in modes.items():
        if mode not in ("auto", "ask", "off"):
            raise ValueError(f"has time_tracking.{key} as {json.dumps(mode)}; it must be auto, ask or off")
    return modes


def posting(cfg: dict) -> Dict[str, str]:
    """slack.post as off, ask or auto (false and true mean off and ask), with the channel it posts to."""
    slack = {} if cfg.get("slack") is None else cfg["slack"]
    if not isinstance(slack, dict):
        raise ValueError(f"has slack as {json_type(slack)}; it must be an object")
    raw = slack.get("post")
    mode = "off" if raw is None or raw is False else "ask" if raw is True else raw
    if mode not in ("off", "ask", "auto"):
        raise ValueError(f"has slack.post as {json.dumps(raw)}; it must be off, ask or auto")
    channel = slack.get("channel_id")
    if mode != "off" and not (isinstance(channel, str) and re.fullmatch(r"[CG][A-Z0-9]{6,}", channel)):
        raise ValueError(f"has slack.post {mode} but slack.channel_id is {json.dumps(channel)}; "
                         f"it must be a channel ID such as C0123ABCD")
    return {"post": mode, "channel_id": channel if mode != "off" else ""}


def hours_in_message(cfg: dict) -> bool:
    """hours.in_message: whether the message's title shows the day's total hours (default true)."""
    hours = {} if cfg.get("hours") is None else cfg["hours"]
    if not isinstance(hours, dict):
        raise ValueError(f"has hours as {json_type(hours)}; it must be an object")
    show = hours.get("in_message", True)
    if not isinstance(show, bool):
        raise ValueError(f"has hours.in_message as {json.dumps(show)}; it must be true or false")
    return show


def linear_team(cfg: dict) -> Optional[str]:
    """None when the config turns Linear off; otherwise the team whose unassigned Todo items are team asks, or ""."""
    linear = {} if cfg.get("linear") is None else cfg["linear"]
    if linear is False:
        return None
    team = linear.get("team") if isinstance(linear, dict) else None
    if not isinstance(linear, dict) or not isinstance("" if team is None else team, str):
        raise ValueError(f"has linear as {json.dumps(linear)}; it must be an object such as {{\"team\": \"\"}} "
                         f"or false")
    return team or ""


def load_config(home: Path) -> Tuple[dict, List[Dict[str, str]]]:
    path = home / "config.json"
    if not path.is_file():
        die(f"daily: no config at {path}. Run /daily:today to set it up, "
            f"or copy config.example.json there and edit it.")
    try:
        cfg = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        die(f"daily: cannot read {path}: {e}")
    if not isinstance(cfg, dict):
        die(f"daily: {path} must hold a JSON object")
    try:
        cfg["time_tracking"] = time_tracking(cfg)
        cfg["posting"] = posting(cfg)
        cfg["hours_in_message"] = hours_in_message(cfg)
        cfg["linear_team"] = linear_team(cfg)
        cfg["plane"] = plane.workspaces(cfg)
        return cfg, org_accounts(cfg["github"] if isinstance(cfg.get("github"), dict) else {})
    except ValueError as e:
        die(f"daily: {path} {e}")


class GitHub:
    """Starts every GitHub read in background threads, all bounded by one deadline."""

    def __init__(self, accounts: List[Dict[str, str]], since: str):
        self.accounts = accounts
        self.since = since
        self.deadline = time.monotonic() + GH_DEADLINE
        self.tokens: List[str] = []
        self.problems: List[str] = []
        users = {a["gh_user"] for a in accounts}
        self.pool = ThreadPoolExecutor(max_workers=2 * len(users) + len(SEARCHES) * len(accounts))
        self.envs = {u: self.pool.submit(self.env_for, u) for u in users}
        self.logins = {u: self.pool.submit(self.login, u) for u in users}
        self.found = {fn: [self.pool.submit(fn, self, a) for a in accounts] for fn in SEARCHES}

    def time_left(self, cap: float) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise Failed(f"skipped, past the {GH_DEADLINE}s GitHub limit")
        return min(cap, left)

    def env_for(self, user: str) -> dict:
        env = dict(os.environ)
        if user:
            try:
                token = run(["gh", "auth", "token", "--user", user], self.time_left(15)).strip()
            except Failed as e:
                raise Failed(f"no gh token for {user} ({e})") from None
            if not token:
                raise Failed(f"empty gh token for {user}")
            self.tokens.append(token)
            env["GH_TOKEN"] = token
        return env

    def call(self, user: str, args: List[str]):
        env = self.envs[user].result()
        try:
            return json.loads(run(["gh", *args], self.time_left(GH_TIMEOUT), env))
        except Failed as e:
            raise Failed(self.redact(str(e))) from None
        except ValueError:
            raise Failed("gh returned invalid JSON") from None

    def login(self, user: str) -> str:
        login = self.call(user, ["api", "user"]).get("login", "?")
        return login if user else f"{login} (active account)"

    def redact(self, text: str) -> str:
        for token in self.tokens:
            text = text.replace(token, "***")
        return text

    def label(self, repo: dict) -> str:
        full = repo.get("nameWithOwner", "?")
        return full if len(self.accounts) > 1 else repo.get("name") or full.split("/")[-1]

    def lines(self, fn: Callable) -> Iterable[str]:
        """fn's lines for each org; an org that failed or found nothing yields one line saying so."""
        for a, future in zip(self.accounts, self.found[fn]):
            try:
                found = future.result()
            except Exception as e:
                self.problems.append(a["org"])
                found = [f"{a['org']}: failed ({reason(e)})"]
            yield from found or [f"{a['org']}: none"]

    def print_sections(self, deploy_check: bool, after_plan: bool) -> None:
        def login(a: dict) -> str:
            try:
                return self.logins[a["gh_user"]].result()
            except Exception as e:
                self.problems.append(a["org"])
                return f"failed ({reason(e)})"

        def tracked(lines: Callable[[], Iterable[str]]) -> Callable[[], List[str]]:
            def read() -> List[str]:
                try:
                    return list(lines())
                except Exception:
                    self.problems.append("section")
                    raise
            return read

        section("GitHub logins (org | PR author | gh account used)",
                tracked(lambda: [f"{a['org']} | {a['author']} | {login(a)}" for a in self.accounts]))
        section("Open PRs (repo#n | draft | review | checks | mergeable | updated | title)",
                tracked(lambda: self.lines(open_prs)))
        merged = [] if after_plan else ["previous working day"]
        if deploy_check or after_plan:
            merged.append("each needs a dev deploy check" if deploy_check else "done since the last plan")
        section(f"Merged since {self.since} ({'; '.join(merged)})", tracked(lambda: self.lines(merged_prs)))
        section("PRs waiting on my review", tracked(lambda: self.lines(review_requests)))
        self.pool.shutdown()
        n = len(self.problems)
        section("GitHub result", lambda: ["complete" if not n else
                                          f"partial: {n} {'read' if n == 1 else 'reads'} failed or were skipped"])


def check_state(check: dict) -> str:
    return check.get("conclusion") or check.get("state") or check.get("status") or "?"


def pr_line(gh: GitHub, user: str, pr: dict) -> str:
    """One open PR's state, or "" when the GitHub deadline passed before it was read."""
    label = f"{gh.label(pr['repository'])}#{pr['number']}"
    try:
        v = gh.call(user, ["pr", "view", str(pr["number"]), "--repo",
                           pr["repository"]["nameWithOwner"], "--json", VIEW_FIELDS])
    except Failed as e:
        gh.problems.append(label)
        return "" if time.monotonic() >= gh.deadline else f"{label} | view failed ({e})"
    checks = Counter(check_state(c) for c in v.get("statusCheckRollup") or [])
    return " | ".join([
        label,
        f"draft={json.dumps(v.get('isDraft'))}",
        v.get("reviewDecision") or "no-review",
        ",".join(f"{k}={n}" for k, n in sorted(checks.items())),
        v.get("mergeable") or "?",
        (v.get("updatedAt") or "")[:10],
        v.get("title", ""),
    ])


def open_prs(gh: GitHub, a: dict) -> List[str]:
    found = gh.call(a["gh_user"], ["search", "prs", "--author", a["author"], "--owner", a["org"],
                                   "--state", "open", "--limit", "50", "--json", "repository,number"])
    with ThreadPoolExecutor(max_workers=8) as pool:
        lines = list(pool.map(lambda pr: pr_line(gh, a["gh_user"], pr), found))
    missed = lines.count("")
    return [line for line in lines if line] + (
        [f"{a['org']}: {missed} PRs not checked (past the {GH_DEADLINE}s GitHub limit)"] if missed else [])


def merged_prs(gh: GitHub, a: dict) -> List[str]:
    found = gh.call(a["gh_user"], ["search", "prs", "--author", a["author"], "--owner", a["org"],
                                   "--merged", "--merged-at", f">={gh.since}", "--limit", "30",
                                   "--json", "repository,number,title,closedAt"])
    return [f"{gh.label(p['repository'])}#{p['number']} | {(p.get('closedAt') or '')[:16]} "
            f"| {p.get('title', '')}" for p in found]


def review_requests(gh: GitHub, a: dict) -> List[str]:
    found = gh.call(a["gh_user"], ["search", "prs", "--review-requested", a["author"], "--owner", a["org"],
                                   "--state", "open", "--limit", "30", "--json", "repository,number,title,author"])
    return [f"{gh.label(p['repository'])}#{p['number']} | {(p.get('author') or {}).get('login', '?')} "
            f"| {p.get('title', '')}" for p in found]


SEARCHES = (open_prs, merged_prs, review_requests)


def git(folder: str, *args: str) -> str:
    """git in a scanned folder, with core.fsmonitor off so a repo's own config can't make status run a command."""
    return run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", folder, *args], GIT_TIMEOUT).strip()


def as_list(value) -> List[str]:
    """A config value given as one string or a list of strings."""
    return [value] if isinstance(value, str) else [str(v) for v in value or []]


def repo_name(common_dir: str) -> str:
    base = os.path.basename(common_dir)
    if base == ".git":
        return os.path.basename(os.path.dirname(common_dir))
    return base[:-4] if base.endswith(".git") else base


def work_line(name: str, branch: str, push: str, dirty: int, ts: int) -> str:
    return f"{name} | {branch} | {push} | dirty={dirty} | last commit {dt.datetime.fromtimestamp(ts):%m-%d}"


def git_or_empty(folder: str, *args: str) -> str:
    """git's output, or "" when the command fails (for checks that fail by design)."""
    try:
        return git(folder, *args)
    except Failed:
        return ""


def repo_lines(common: str, worktrees: List[Tuple[str, str, int]], cutoff: float) -> Iterable[str]:
    """One repo's branches with commits on no remote, and its scanned worktrees' uncommitted changes."""
    name = repo_name(common)
    checked_out = {head: dirty for _, head, dirty in worktrees if head}
    rows = [row.split("\t") for row in git(common, "for-each-ref", "--sort=-committerdate",
                                            f"--format={BRANCH_FIELDS}", "refs/heads").splitlines()]
    branches = rows
    bare_mode = (git_or_empty(common, "config", "--bool", "core.bare") == "true"
                 and not git(common, "for-each-ref", "--count=1", "refs/remotes"))
    if bare_mode:
        yield (f"{name} | no remote-tracking refs (bare clone? set remote.origin.fetch and fetch), "
               "so only checked-out branches are shown")
        branches = [row for row in rows if row[0] in checked_out]
    for ref, upstream, track, ts in branches:
        dirty = checked_out.get(ref, 0)
        if int(ts) < cutoff and not dirty:
            continue
        branch = ref[len("refs/heads/"):]
        others = [f"--exclude={branch}", "--branches"] if bare_mode else ["--remotes"]
        ahead = int(git(common, "rev-list", "--count", ref, "--not", *others))
        if ahead or dirty:
            push = (f"upstream gone (probably merged) | ahead={ahead}" if track == "[gone]"
                    else f"ahead={ahead}" if upstream else f"ahead={ahead} (no upstream)")
            yield work_line(name, branch, push, dirty, int(ts))
    born = {row[0] for row in rows}
    for folder, head, dirty in worktrees:
        if head:
            if head not in born and dirty:
                yield f"{name} | {head[len('refs/heads/'):]} | no commits yet | dirty={dirty}"
            continue
        sha, ts = git(folder, "log", "-1", "--format=%h%x09%ct").split("\t")
        if int(ts) < cutoff and not dirty:
            continue
        ahead = int(git(folder, "rev-list", "--count", "HEAD", "--not", "--branches" if bare_mode else "--remotes"))
        if ahead or dirty:
            yield work_line(os.path.basename(os.path.normpath(folder)), f"detached at {sha}",
                            f"ahead={ahead} (no upstream)", dirty, int(ts))


def local_work(repos: List[str], globs: List[str]) -> Iterable[str]:
    """Yield one line per recent branch with commits on no remote and per worktree with uncommitted changes."""
    folders: List[Tuple[str, bool]] = []
    for patterns, from_repos in ((repos, True), (globs, False)):
        for pattern in patterns:
            path = os.path.expanduser(pattern)
            literal = os.path.isdir(path)
            found = [path] if literal else sorted(p for p in glob.glob(path) if os.path.isdir(p))
            if from_repos and not found:
                yield f"{pattern} | not found"
            folders += [(p, from_repos and literal) for p in found]
    seen = set()
    by_repo: Dict[str, List[Tuple[str, str, int]]] = {}
    for folder, literal in folders:
        try:
            bare, git_dir, common = git(folder, "rev-parse", "--is-bare-repository",
                                        "--absolute-git-dir", "--git-common-dir").splitlines()
        except (Failed, ValueError) as e:
            if os.path.lexists(os.path.join(folder, ".git")):
                yield f"{folder} | failed ({reason(e)})"
            elif literal:
                yield f"{folder} | not a git repo"
            continue
        key = os.path.realpath(git_dir)
        if key in seen:
            continue
        seen.add(key)
        try:
            dirty = 0 if bare == "true" else len(git(folder, "status", "--porcelain").splitlines())
            if (not git(folder, "for-each-ref", "--count=1", "refs/heads")
                    and not git_or_empty(folder, "rev-parse", "--verify", "-q", "HEAD")):
                yield f"{folder} | no commits yet | dirty={dirty}"
                continue
            worktrees = by_repo.setdefault(os.path.realpath(os.path.join(folder, common)), [])
            if bare != "true":
                worktrees.append((folder, git_or_empty(folder, "symbolic-ref", "-q", "HEAD"), dirty))
        except Failed as e:
            yield f"{folder} | failed ({e})"
    cutoff = time.time() - RECENT_DAYS * 86400
    for common, worktrees in by_repo.items():
        try:
            yield from repo_lines(common, worktrees, cutoff)
        except (Failed, ValueError) as e:
            yield f"{repo_name(common)} | failed ({reason(e)})"


def trackers(cfg: dict) -> str:
    """Where tickets come from: Linear unless the config says "linear": false, and each Plane workspace."""
    team = cfg["linear_team"]
    found = [] if team is None else ["linear" + (f" (team asks from {team})" if team else "")]
    found += [f"plane {w['workspace']} on {w['url']} ({', '.join(w['projects']) or 'every project'})"
              for w in cfg["plane"]]
    return ", ".join(found) or "none"


def plane_sections(reads: List[Tuple[dict, Future]]) -> None:
    partial = 0
    for ws, future in reads:
        try:
            lines, whole = future.result()
        except Exception as e:
            lines, whole = [f"failed ({reason(e)})"], False
        partial += not whole
        section(f"Plane {ws['workspace']} ({plane.HEADER})", lambda: lines)
    if reads:
        section("Plane result", lambda: ["complete" if not partial else
                                         f"partial: {partial} of {len(reads)} workspaces failed or were cut short"])


def previous_workday(day: dt.date) -> dt.date:
    day -= dt.timedelta(days=1)
    while day.weekday() >= 5:
        day -= dt.timedelta(days=1)
    return day


def last_plan(home: Path) -> Path | None:
    plans = sorted(p for p in (home / "plans").glob("*.md") if PLAN_NAME.match(p.stem))
    return plans[-1] if plans else None


def plan_items(plan: Path) -> List[str]:
    text = plan.read_text()
    m = re.search(r"^## Items", text, re.M)
    return text[m.start():].rstrip().splitlines() if m else []


def carryover(home: Path) -> List[str]:
    path = home / "carryover.md"
    return path.read_text().rstrip().splitlines() if path.is_file() else ["(none)"]


def section(title: str, lines: Callable[[], Iterable[str]]) -> None:
    print(f"\n== {title}", flush=True)
    try:
        for line in lines():
            print(line, flush=True)
    except Exception as e:
        print(f"(failed: {reason(e)})", flush=True)


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Print the daily plan snapshot.")
    ap.add_argument("--home", help="daily home folder (default: $DAILY_HOME or ~/.config/daily)")
    args = ap.parse_args(argv)
    home = Path(args.home or os.environ.get("DAILY_HOME") or "~/.config/daily").expanduser()
    cfg, accounts = load_config(home)
    today = dt.date.today()
    plan = last_plan(home)
    since = plan.stem if plan else previous_workday(today).isoformat()
    gh = GitHub(accounts, since)
    reads = plane.start(cfg["plane"], home, since, today)
    print(f"today={today} ({today:%a}) since={since} home={home}", flush=True)
    print("time_tracking: " + " ".join(f"{k}={v}" for k, v in cfg["time_tracking"].items()), flush=True)
    post = cfg["posting"]
    print(f"posting: {post['post']}" + (f" to {post['channel_id']}" if post["channel_id"] else ""), flush=True)
    print(f"hours in message: {'yes' if cfg['hours_in_message'] else 'no'}", flush=True)
    print(f"trackers: {trackers(cfg)}", flush=True)
    section(f"Local work: commits on no remote (last {RECENT_DAYS} days) and uncommitted changes",
            lambda: local_work(as_list(cfg.get("repos")), as_list(cfg.get("worktree_globs"))))
    section(f"Last plan: {plan or 'none'}", lambda: plan_items(plan) if plan else [])
    section("Carry-over list", lambda: carryover(home))
    gh.print_sections(cfg.get("merged_prs_need_deploy_check") is True, plan is not None)
    plane_sections(reads)
    return 0


if __name__ == "__main__":
    sys.exit(main())
