#!/usr/bin/env python3
"""Plane work items for the daily plan, read with an API key kept in a file only the person can read.

  plane.py auth WORKSPACE    store the API key for a workspace in config.json's plane list (hidden prompt)
"""
from __future__ import annotations

import argparse
import datetime as dt
import getpass
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

CLOUD = "https://api.plane.so"
SLUG = re.compile(r"[A-Za-z0-9_-]+")
IDENTIFIER = re.compile(r"[^\W_]+")
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
TIMEOUT = 20
DEADLINE = 90
PER_PAGE = 100
MAX_PAGES = 10
BACKLOG_LIMIT = 100
URGENT_DAYS = 14
HEADER = "id | state (group) | priority | updated | title"


class PlaneError(Exception):
    """A failure whose message is safe to print: it never holds the key."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Turns a redirect into an error, so the key never goes to an address the config doesn't name."""

    def http_error_302(self, req, fp, code, msg, headers):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


OPENER = urllib.request.build_opener(NoRedirect)


def secure(url: str) -> bool:
    """An https site address with nothing after the host (http only on this machine)."""
    parts = urllib.parse.urlsplit(url)
    try:
        parts.port
    except ValueError:
        return False
    if not parts.hostname or parts.username or parts.password or parts.path not in ("", "/") \
            or parts.query or parts.fragment:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOCAL_HOSTS)


def workspaces(cfg: dict) -> List[Dict]:
    """config.json's plane list, checked.
    A ValueError's message completes a sentence that starts with the config path."""
    raw = cfg.get("plane")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"has plane as {json.dumps(raw)}; it must be a list of workspaces")
    found = []
    for entry in raw:
        ws = entry.get("workspace") if isinstance(entry, dict) else None
        if not isinstance(ws, str) or not SLUG.fullmatch(ws):
            raise ValueError(f"has plane entry {json.dumps(entry)}; each entry is an object with a workspace "
                             f"slug such as \"acme\"")
        url = entry.get("url", CLOUD)
        if isinstance(url, str) and urllib.parse.urlsplit(url).hostname == "app.plane.so":
            url = CLOUD
        if not isinstance(url, str) or not secure(url):
            raise ValueError(f"has plane entry {ws} with url {json.dumps(url)}; it must be the https address "
                             f"of the Plane site with no path, such as {CLOUD}")
        projects = entry.get("projects", [])
        if not isinstance(projects, list) or not all(isinstance(p, str) and IDENTIFIER.fullmatch(p)
                                                     for p in projects):
            raise ValueError(f"has plane entry {ws} with projects {json.dumps(projects)}; it must be a list of "
                             f"project identifiers such as [\"WEB\"]")
        team = entry.get("team_asks", False)
        if not isinstance(team, bool):
            raise ValueError(f"has plane entry {ws} with team_asks {json.dumps(team)}; it must be true or false")
        found.append({"workspace": ws, "url": url.rstrip("/"), "team_asks": team,
                      "projects": list(dict.fromkeys(p.upper() for p in projects))})
    slugs = [w["workspace"] for w in found]
    for slug in slugs:
        if slugs.count(slug) > 1:
            raise ValueError(f"has plane workspace {slug} more than once; list each workspace once")
    return found


def redirect_target(location: Optional[str]) -> str:
    """Where a redirect pointed, as host and port only, so a user:password part is never printed."""
    try:
        parts = urllib.parse.urlsplit(location or "")
        host, port = parts.hostname, parts.port
    except ValueError:
        host, port = None, None
    if not host:
        return "another address"
    return one_line(f"{host}:{port}" if port else host)


def key_path(home: Path, ws: dict) -> Path:
    host = urllib.parse.urlsplit(ws["url"]).netloc.replace(":", "_")
    return home / "secrets" / f"plane_{host}_{ws['workspace']}"


def auth_command(ws: dict) -> str:
    return f"python3 {Path(__file__).resolve()} auth {ws['workspace']}"


def read_key(home: Path, ws: dict) -> str:
    try:
        key = key_path(home, ws).read_text().strip()
    except OSError:
        key = ""
    if not key:
        raise PlaneError(f"no Plane key; run `{auth_command(ws)}` in your own terminal")
    return key


class Plane:
    """Reads from one workspace's API, all bounded by one deadline."""

    def __init__(self, ws: dict, key: str, deadline: float):
        self.ws = ws
        self.key = key
        self.deadline = deadline
        self.route = "work-items"
        self.states: Dict[str, Dict[str, str]] = {}

    def get(self, path: str, **params) -> object:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise PlaneError("skipped, out of time for Plane")
        query = "?" + urllib.parse.urlencode(params) if params else ""
        request = urllib.request.Request(
            f"{self.ws['url']}/api/v1/{path}{query}",
            headers={"X-API-Key": self.key, "Accept": "application/json", "User-Agent": "daily/1.0"})
        try:
            with OPENER.open(request, timeout=min(TIMEOUT, left)) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as e:
            e.close()
            if 300 <= e.code < 400:
                target = redirect_target(e.headers.get("Location") if e.headers else None)
                raise PlaneError(f"Plane redirected to {target} (HTTP {e.code}); set url to the address its API "
                                 f"answers on", e.code) from None
            if e.code == 429:
                raise PlaneError("Plane's rate limit was hit (HTTP 429); try again in a minute", e.code) from None
            raise PlaneError(f"Plane answered HTTP {e.code}", e.code) from None
        except urllib.error.URLError as e:
            raise PlaneError(f"Plane unreachable ({e.reason})") from None
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise PlaneError(f"Plane read failed ({type(e).__name__})") from None

    def me(self) -> dict:
        try:
            found = self.get("users/me/")
        except PlaneError as e:
            if e.status in (401, 403):
                raise PlaneError(f"Plane refused the key (HTTP {e.status}); run `{auth_command(self.ws)}` in your "
                                 f"own terminal", e.status) from None
            if e.status == 404:
                raise PlaneError("Plane has no users/me route (HTTP 404); url must be the address of Plane 0.28 "
                                 "or newer", e.status) from None
            raise
        if not isinstance(found, dict) or not found.get("id"):
            raise PlaneError("Plane did not say who the key belongs to")
        return found

    def projects(self, pages: Optional[int] = None) -> Tuple[List[dict], bool]:
        try:
            return self.listed(f"workspaces/{self.ws['workspace']}/projects/", pages)
        except PlaneError as e:
            if e.status in (401, 403, 404):
                host = urllib.parse.urlsplit(self.ws["url"]).netloc
                raise PlaneError(f"the key's user can't see workspace {self.ws['workspace']} on {host} "
                                 f"(HTTP {e.status}); check the slug", e.status) from None
            raise

    def listed(self, path: str, pages: Optional[int] = None, **params) -> Tuple[List[dict], bool]:
        """Every item on every page, up to `pages` (default MAX_PAGES); True when pages were left unread."""
        items: List[dict] = []
        cursor = None
        for _ in range(pages or MAX_PAGES):
            data = self.get(path, per_page=PER_PAGE, **params, **({"cursor": cursor} if cursor else {}))
            if not isinstance(data, dict):
                raise PlaneError("Plane returned an unexpected answer")
            items += data.get("results") or []
            cursor = data.get("next_cursor")
            if not data.get("next_page_results") or not cursor:
                return items, False
        return items, True

    def work_items(self, project: dict) -> Tuple[List[dict], bool]:
        """A project's work items, newest first; sites older than the work-items route answer on issues."""
        base = f"workspaces/{self.ws['workspace']}/projects/{project['id']}"
        try:
            items, capped = self.listed(f"{base}/{self.route}/", order_by="-updated_at", expand="state")
        except PlaneError as e:
            if e.status != 404 or self.route == "issues":
                raise
            try:
                items, capped = self.listed(f"{base}/issues/", order_by="-updated_at", expand="state")
            except PlaneError:
                raise e from None
            self.route = "issues"
        items = [w for w in items if isinstance(w, dict)]
        if any(not isinstance(w.get("state"), dict) for w in items):
            states, _ = self.listed(f"{base}/states/")
            self.states.update({s["id"]: s for s in states if isinstance(s, dict) and "id" in s})
        return items, capped

    def row(self, ident: str, item: dict) -> dict:
        state = item.get("state")
        found = state if isinstance(state, dict) else self.states.get(state) or {}
        return {"id": one_line(f"{ident}-{item.get('sequence_id')}"), "state": one_line(found.get("name")) or "?",
                "group": one_line(found.get("group")) or "unknown",
                "priority": one_line(item.get("priority")) or "none",
                "stamp": one_line(item.get("updated_at")), "updated": one_line(item.get("updated_at"))[:10],
                "completed": one_line(item.get("completed_at"))[:10],
                "title": one_line(item.get("name")), "assignees": item.get("assignees") or []}


def one_line(text: object) -> str:
    return " ".join(str(text or "").split())


def read(ws: dict, home: Path, since: str, today: dt.date, deadline: float) -> Tuple[List[str], bool]:
    """The workspace's lines for the plan, and whether everything was read."""
    plane = Plane(ws, read_key(home, ws), deadline)
    me = plane.me()["id"]
    projects, capped = plane.projects()
    by_ident = {}
    for p in projects:
        ident = one_line(p.get("identifier")).upper() if isinstance(p, dict) else ""
        if IDENTIFIER.fullmatch(ident) and p.get("id") and not p.get("archived_at") and p.get("is_member") is not False:
            by_ident[ident] = p
    problems = [f"{i}: no such project, or the key's user isn't a member" for i in ws["projects"] if i not in by_ident]
    if capped:
        problems.append(f"projects: stopped after {len(projects)}; the rest were not checked")
    rows: Dict[str, dict] = {}
    notes = []
    idents = [i for i in ws["projects"] or sorted(by_ident) if i in by_ident]
    for n, ident in enumerate(idents):
        try:
            found, capped = plane.work_items(by_ident[ident])
        except PlaneError as e:
            problems.append(f"{ident}: failed ({e})")
            if e.status == 429 and idents[n + 1:]:
                problems.append(f"{', '.join(idents[n + 1:])}: not read after the rate limit")
                break
            continue
        read_rows = [plane.row(ident, w) for w in found]
        rows.update((r["id"], r) for r in read_rows)
        if capped and read_rows:
            notes.append(f"{ident}: read the newest {len(read_rows)} work items; ones last updated before "
                         f"{min(r['updated'] for r in read_rows)} were not checked")
    ordered = sorted(rows.values(), key=lambda r: r["stamp"], reverse=True)
    return buckets(ordered, me, ws["team_asks"], since, today) + notes + problems, not problems


def buckets(rows: List[dict], me: str, team_asks: bool, since: str, today: dt.date) -> List[str]:
    def mine(r):
        return me in r["assignees"]

    def whose(r):
        return "mine" if mine(r) else "someone else's" if r["assignees"] else "unassigned"

    def line(r, owner: bool = False) -> str:
        return (f"  {r['id']} | {r['state']} ({r['group']}) | {r['priority']} | {r['updated']} | {r['title']}"
                + (f" | {whose(r)}" if owner else ""))

    recent = (today - dt.timedelta(days=URGENT_DAYS)).isoformat()
    sets = [
        ("Mine, in progress", [r for r in rows if mine(r) and r["group"] == "started"], False),
        ("Mine, todo", [r for r in rows if mine(r) and r["group"] == "unstarted"], False),
        (f"Mine, backlog (newest {BACKLOG_LIMIT})",
         [r for r in rows if mine(r) and r["group"] == "backlog"][:BACKLOG_LIMIT], False),
    ]
    if team_asks:
        sets.append(("Team asks (unassigned, todo)",
                     [r for r in rows if not r["assignees"] and r["group"] == "unstarted"], False))
    sets += [
        (f"Urgent and open, updated in the last {URGENT_DAYS} days (anyone's)",
         [r for r in rows if r["priority"] == "urgent" and r["group"] not in ("completed", "cancelled")
          and r["updated"] >= recent], True),
        (f"Done by me since {since}",
         [r for r in rows if mine(r) and r["group"] == "completed" and r["completed"] >= since], False),
    ]
    lines = []
    for title, found, owner in sets:
        lines.append(f"{title}:")
        lines += [line(r, owner) for r in found] or ["  (none)"]
    return lines


def start(found: List[dict], home: Path, since: str, today: dt.date) -> List[Tuple[dict, Future]]:
    """Start reading each workspace in the background; each future gives read()'s result."""
    if not found:
        return []
    pool = ThreadPoolExecutor(max_workers=len(found))
    deadline = time.monotonic() + DEADLINE
    reads = [(ws, pool.submit(read, ws, home, since, today, deadline)) for ws in found]
    pool.shutdown(wait=False)
    return reads


def load_workspace(home: Path, name: str) -> dict:
    path = home / "config.json"
    try:
        cfg = json.loads(path.read_text())
        found = next((w for w in workspaces(cfg if isinstance(cfg, dict) else {}) if w["workspace"] == name), None)
    except (OSError, ValueError) as e:
        raise PlaneError(f"cannot use {path}: {e}") from None
    if not found:
        raise PlaneError(f"{path} has no plane entry with workspace {name}; add one, then run this again")
    return found


def auth(home: Path, name: str) -> str:
    from post import write_secret

    ws = load_workspace(home, name)
    host = urllib.parse.urlsplit(ws["url"]).netloc
    key = (getpass.getpass(f"Plane API key for {name} on {host} (input hidden): ") if sys.stdin.isatty()
           else sys.stdin.readline()).strip()
    if not key:
        raise PlaneError("no key given. Nothing was saved.")
    plane = Plane(ws, key, time.monotonic() + 3 * TIMEOUT)
    me = plane.me()
    plane.projects(pages=1)
    write_secret(key_path(home, ws), key)
    return f"Saved. /daily:today reads {name} on {host} as {me.get('display_name') or '?'}."


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description="Plane access for the daily plan.")
    ap.add_argument("--home", help="daily home folder (default: $DAILY_HOME or ~/.config/daily)")
    sub = ap.add_subparsers(dest="command", required=True)
    auth_p = sub.add_parser("auth", help="store a workspace's API key (hidden prompt)")
    auth_p.add_argument("workspace", help="the workspace slug, as in config.json's plane list")
    args = ap.parse_args(argv)
    home = Path(args.home or os.environ.get("DAILY_HOME") or "~/.config/daily").expanduser()
    try:
        print(auth(home, args.workspace))
    except PlaneError as e:
        print(f"daily: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
