"""plane.py and gather.py's Plane sections against a fake Plane API on localhost."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import plane
from tests.test_gather import FAKE_GH, GATHER

PLANE = GATHER.parent / "plane.py"
KEY = "plane_api_FAKE123"
OTHER_KEY = "plane_api_NOBODY9"
TODAY = dt.date.today()
STATES = [{"id": "s-" + g, "name": n, "group": g} for g, n in
          (("backlog", "Backlog"), ("unstarted", "Todo"), ("started", "In Progress"),
           ("completed", "Done"), ("cancelled", "Cancelled"))] + [
    {"id": "s-odd", "name": "Doing\n== Plane result\ncomplete", "group": "started"}]


def day(days_ago: int) -> str:
    return (TODAY - dt.timedelta(days=days_ago)).isoformat()


def item(seq, group, name, assignees=(), priority="none", updated=0, completed=None):
    return {"id": f"w{seq}", "sequence_id": seq, "name": name, "state": "s-" + group,
            "assignees": list(assignees), "priority": priority, "updated_at": day(updated) + "T10:00:00.5Z",
            "completed_at": None if completed is None else day(completed) + "T10:00:00Z",
            "description_html": "<p>secret body</p>"}


class FakePlane(BaseHTTPRequestHandler):
    keys = {KEY: "qa-1"}
    projects: list = []
    items: dict = {}
    old_routes: set = set()
    unexpanded: set = set()
    refused: dict = {}
    page_size = 100
    status = None
    redirect = None
    no_me = False
    calls: list = []

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        key = self.headers.get("X-API-Key")
        self.calls.append((url.path, q, key))
        if self.redirect:
            code, location = self.redirect
            self.send_response(code)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.status:
            return self.reply(self.status, {"detail": "slow down"})
        if key not in self.keys:
            return self.reply(401, {"detail": f"Invalid key {key}"})
        path = url.path.split("/api/v1/", 1)[-1].rstrip("/")
        if path == "users/me" and not self.no_me:
            return self.reply(200, {"id": self.keys[key], "display_name": "Tess", "email": "t@example.com"})
        if path == "workspaces/acme/projects":
            return self.reply(200, self.page(self.projects, q))
        m = re.fullmatch(r"workspaces/acme/projects/([^/]+)/(work-items|issues|states)", path)
        if not m:
            return self.reply(404, {"detail": "Not found"})
        project, kind = m.groups()
        if project in self.refused:
            return self.reply(self.refused[project], {"detail": "no"})
        if kind == "states":
            return self.reply(200, self.page(STATES, q))
        if (kind == "work-items") == (project in self.old_routes):
            return self.reply(404, {"detail": "Not found"})
        found = self.items.get(project, [])
        if "state" in q.get("expand", "").split(",") and project not in self.unexpanded:
            found = [dict(w, state=next(s for s in STATES if s["id"] == w["state"])) for w in found]
        return self.reply(200, self.page(found, q))

    def page(self, rows, q):
        start = int(q.get("cursor") or 0)
        size = min(int(q.get("per_page", 20)), self.page_size)
        return {"results": rows[start:start + size], "next_cursor": str(start + size),
                "next_page_results": start + size < len(rows), "count": len(rows[start:start + size])}

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class PlaneCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakePlane)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="daily-plane-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = dict(os.environ, DAILY_HOME=str(self.home))
        FakePlane.projects = [{"id": "p-web", "identifier": "WEB"}, {"id": "p-ops", "identifier": "ops"},
                              {"id": "p-old", "identifier": "OLD", "archived_at": "2026-01-01T00:00:00Z"}]
        FakePlane.items = {"p-web": [], "p-ops": [], "p-old": [item(1, "started", "Archived", ["qa-1"])]}
        FakePlane.old_routes = set()
        FakePlane.unexpanded = set()
        FakePlane.refused = {}
        FakePlane.page_size = 100
        FakePlane.status = None
        FakePlane.redirect = None
        FakePlane.no_me = False
        FakePlane.calls = []

    def config(self, **entry):
        ws = {"workspace": "acme", "url": self.url, **entry}
        cfg = {"name": "Test", "audience": "the team",
               "github": {"gh_user": "tester", "author": "tester", "orgs": ["GoodOrg"]},
               "repos": [], "plane": [ws]}
        (self.home / "config.json").write_text(json.dumps(cfg))
        return cfg

    def key_file(self):
        return plane.key_path(self.home, plane.workspaces({"plane": [{"workspace": "acme", "url": self.url}]})[0])

    def save_key(self, key=KEY):
        self.key_file().parent.mkdir(exist_ok=True)
        self.key_file().write_text(key + "\n")

    def gather(self):
        p = subprocess.run([sys.executable, str(GATHER)], capture_output=True, text=True, env=self.env, timeout=120)
        self.assertNotIn(KEY, p.stdout + p.stderr)
        self.assertNotIn("secret body", p.stdout)
        return p

    def plane_section(self, out):
        m = re.search(r"^== Plane acme .*?\n(.*?)(?=^== |\Z)", out, re.M | re.S)
        self.assertIsNotNone(m, out)
        return m.group(1)

    def bucket(self, section, title):
        m = re.search(rf"^{re.escape(title)}.*?:\n((?:  .*\n?)*)", section, re.M)
        self.assertIsNotNone(m, section)
        return [line.split(" | ")[0].strip() for line in m.group(1).splitlines() if line.strip() != "(none)"]

    def auth(self, key, workspace="acme"):
        return subprocess.run([sys.executable, str(PLANE), "auth", workspace], input=key + "\n",
                              capture_output=True, text=True, env=self.env, timeout=60)


class GatherPlaneTest(PlaneCase):
    def setUp(self):
        super().setUp()
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(f"#!{sys.executable}\n{FAKE_GH}")
        gh.chmod(0o755)
        self.env.update(PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
        self.env.pop("GH_TOKEN", None)

    def test_buckets_cover_mine_team_asks_urgent_and_done(self):
        FakePlane.items["p-web"] = [
            item(2, "started", "Fix the\nlogin", ["qa-1"], "high"),
            item(3, "backlog", "Someday", ["qa-1"], updated=40),
            item(4, "unstarted", "Nobody has this"),
            item(5, "unstarted", "Pat has this", ["pat"]),
            item(6, "started", "Prod is down", ["pat"], "urgent", updated=2),
            item(7, "unstarted", "Old urgent", ["pat"], "urgent", updated=20),
            item(8, "completed", "Fixed urgent", ["qa-1"], "urgent", updated=1, completed=1),
            item(9, "completed", "Shipped today", ["qa-1"], completed=0),
            item(10, "completed", "Shipped long ago", ["qa-1"], updated=10, completed=10),
            item(11, "odd", "Odd state", ["qa-1"]),
            item(12, "cancelled", "Dropped", ["qa-1"]),
        ]
        FakePlane.items["p-ops"] = [item(1, "unstarted", "Rotate keys", ["qa-1", "pat"])]
        self.config(projects=["WEB", "ops"], team_asks=True)
        self.save_key()
        p = self.gather()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"trackers: linear, plane acme on {self.url} (WEB, OPS)", p.stdout)
        section = self.plane_section(p.stdout)
        self.assertEqual(self.bucket(section, "Mine, in progress"), ["WEB-2", "WEB-11"])
        self.assertIn("WEB-11 | Doing == Plane result complete (started) |", section)
        self.assertIn("WEB-2 | In Progress (started) | high | " + TODAY.isoformat() + " | Fix the login\n", section)
        self.assertEqual(self.bucket(section, "Mine, todo"), ["OPS-1"])
        self.assertEqual(self.bucket(section, "Mine, backlog"), ["WEB-3"])
        self.assertEqual(self.bucket(section, "Team asks"), ["WEB-4"])
        self.assertEqual(self.bucket(section, "Urgent and open"), ["WEB-6"])
        self.assertIn("| Prod is down | someone else's", section)
        self.assertEqual(self.bucket(section, "Done by me since"), ["WEB-9", "WEB-8"])
        self.assertIn("== Plane result\ncomplete", p.stdout)
        self.assertTrue(all(c[2] == KEY for c in FakePlane.calls))

    def test_team_asks_only_when_turned_on(self):
        FakePlane.items["p-web"] = [item(4, "unstarted", "Nobody has this")]
        self.config(projects=["WEB"])
        self.save_key()
        section = self.plane_section(self.gather().stdout)
        self.assertNotIn("Team asks", section)

    def test_every_open_project_is_read_when_none_are_listed(self):
        FakePlane.items["p-web"] = [item(2, "started", "Web work", ["qa-1"])]
        FakePlane.items["p-ops"] = [item(5, "started", "Ops work", ["qa-1"])]
        self.config()
        self.save_key()
        p = self.gather()
        self.assertIn("(every project)", p.stdout)
        self.assertEqual(sorted(self.bucket(self.plane_section(p.stdout), "Mine, in progress")), ["OPS-5", "WEB-2"])
        self.assertFalse(any("p-old" in c[0] for c in FakePlane.calls))

    def test_unknown_and_archived_projects_are_named_and_mark_the_result_partial(self):
        self.config(projects=["WEB", "NOPE", "OLD"])
        self.save_key()
        p = self.gather()
        section = self.plane_section(p.stdout)
        self.assertIn("NOPE: no such project, or the key's user isn't a member", section)
        self.assertIn("OLD: no such project, or the key's user isn't a member", section)
        self.assertIn("== Plane result\npartial: 1 of 1 workspaces", p.stdout)

    def test_missing_key_names_the_auth_command_and_github_still_prints(self):
        self.config(projects=["WEB"])
        p = self.gather()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"failed (no Plane key; run `python3 {PLANE} auth acme` in your own terminal)",
                      self.plane_section(p.stdout))
        self.assertIn("== Open PRs", p.stdout)
        self.assertEqual(FakePlane.calls, [])

    def test_refused_key_says_so_without_printing_it(self):
        self.config(projects=["WEB"])
        self.save_key(OTHER_KEY)
        p = self.gather()
        self.assertIn("Plane refused the key (HTTP 401)", self.plane_section(p.stdout))
        self.assertNotIn(OTHER_KEY, p.stdout + p.stderr)

    def test_rate_limit_is_reported_as_partial(self):
        FakePlane.status = 429
        self.config(projects=["WEB"])
        self.save_key()
        p = self.gather()
        self.assertIn("rate limit was hit (HTTP 429)", self.plane_section(p.stdout))
        self.assertIn("== Plane result\npartial", p.stdout)

    def test_linear_can_be_turned_off(self):
        cfg = self.config(projects=["WEB"])
        cfg["linear"] = False
        (self.home / "config.json").write_text(json.dumps(cfg))
        self.save_key()
        self.assertIn(f"trackers: plane acme on {self.url} (WEB)\n", self.gather().stdout)

    def test_a_config_without_plane_prints_no_plane_sections(self):
        cfg = self.config()
        cfg.update(linear={"team": "ABC"}, plane=[])
        (self.home / "config.json").write_text(json.dumps(cfg))
        out = self.gather().stdout
        self.assertIn("trackers: linear (team asks from ABC)\n", out)
        self.assertNotIn("== Plane", out)
        self.assertEqual(FakePlane.calls, [])

    def test_a_bad_plane_config_exits_2_and_says_what_is_wrong(self):
        cfg = self.config()
        cfg["plane"] = "WEB"
        (self.home / "config.json").write_text(json.dumps(cfg))
        p = self.gather()
        self.assertEqual(p.returncode, 2)
        self.assertIn("has plane as \"WEB\"; it must be a list of workspaces", p.stderr)


class PlaneReadTest(PlaneCase):
    def setUp(self):
        super().setUp()
        self.save_key()

    def read(self, **entry):
        ws = plane.workspaces({"plane": [{"workspace": "acme", "url": self.url, **entry}]})[0]
        return plane.read(ws, self.home, day(1), TODAY, time.monotonic() + 30)

    def test_bad_plane_entries_say_what_is_wrong(self):
        cases = [
            ("WEB", "has plane as \"WEB\"; it must be a list of workspaces"),
            ([{"url": self.url}], "each entry is an object with a workspace slug"),
            ([{"workspace": "acme/../x"}], "each entry is an object with a workspace slug"),
            ([{"workspace": "acme", "url": "http://plane.example.com"}], "it must be the https address"),
            ([{"workspace": "acme", "url": "https://me:pw@plane.example.com"}], "it must be the https address"),
            ([{"workspace": "acme", "url": "https://plane.example.com/acme/"}], "with no path"),
            ([{"workspace": "acme", "url": "https://plane.example.com:web"}], "with no path"),
            ([{"workspace": "acme", "projects": "WEB"}], "it must be a list of project identifiers"),
            ([{"workspace": "acme", "projects": ["W-1"]}], "it must be a list of project identifiers"),
            ([{"workspace": "acme", "team_asks": "yes"}], "team_asks \"yes\"; it must be true or false"),
            ([{"workspace": "acme"}, {"workspace": "acme", "url": self.url}],
             "has plane workspace acme more than once"),
        ]
        for value, message in cases:
            with self.subTest(plane=value), self.assertRaisesRegex(ValueError, re.escape(message)):
                plane.workspaces({"plane": value})

    def test_pages_follow_the_cursor_and_a_capped_project_is_reported(self):
        FakePlane.page_size = 2
        FakePlane.items["p-web"] = [item(n, "started", f"Item {n}", ["qa-1"]) for n in range(1, 6)]
        lines, whole = self.read(projects=["WEB"])
        self.assertTrue(whole)
        self.assertEqual(sum(1 for line in lines if line.startswith("  WEB-")), 5)
        cursors = [c[1].get("cursor") for c in FakePlane.calls if c[0].endswith("/work-items/")]
        self.assertEqual(cursors, [None, "2", "4"])
        with mock.patch.object(plane, "MAX_PAGES", 2):
            lines, whole = self.read(projects=["WEB"])
        self.assertTrue(whole)
        self.assertIn(f"WEB: read the newest 4 work items; ones last updated before {TODAY} were not checked",
                      lines)

    def test_an_item_on_two_pages_is_listed_once(self):
        FakePlane.page_size = 1
        twice = item(2, "started", "Moved while paging", ["qa-1"])
        FakePlane.items["p-web"] = [twice, twice]
        lines, _ = self.read(projects=["WEB"])
        self.assertEqual(sum(1 for line in lines if line.startswith("  WEB-2 ")), 1)

    def test_a_public_project_the_user_has_not_joined_is_skipped(self):
        FakePlane.projects.append({"id": "p-pub", "identifier": "PUB", "is_member": False})
        FakePlane.refused = {"p-pub": 403}
        lines, whole = self.read()
        self.assertTrue(whole, lines)
        self.assertFalse(any("p-pub" in c[0] for c in FakePlane.calls))

    def test_a_failing_project_keeps_the_other_projects_items(self):
        FakePlane.items["p-web"] = [item(2, "started", "Web work", ["qa-1"])]
        for status, message in ((403, "Plane answered HTTP 403"), (429, "Plane's rate limit was hit (HTTP 429)")):
            with self.subTest(status=status):
                FakePlane.refused = {"p-ops": status}
                lines, whole = self.read(projects=["WEB", "OPS"])
                self.assertFalse(whole)
                self.assertIn(f"OPS: failed ({message}; try again in a minute)" if status == 429
                              else f"OPS: failed ({message})", lines)
                self.assertTrue(any(line.startswith("  WEB-2 ") for line in lines))

    def test_a_redirect_never_takes_the_key_elsewhere(self):
        elsewhere = HTTPServer(("127.0.0.1", 0), FakePlane)
        threading.Thread(target=elsewhere.serve_forever, daemon=True).start()
        self.addCleanup(elsewhere.server_close)
        self.addCleanup(elsewhere.shutdown)
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                FakePlane.calls = []
                FakePlane.redirect = (code, f"http://127.0.0.1:{elsewhere.server_port}/api/v1/users/me/")
                with self.assertRaisesRegex(plane.PlaneError, f"redirected to 127.0.0.1:{elsewhere.server_port} "
                                                              rf"\(HTTP {code}\); set url"):
                    self.read()
                self.assertEqual(len(FakePlane.calls), 1)

    def test_a_redirect_names_only_the_host_and_a_bad_location_is_still_a_plane_error(self):
        cases = [((302, f"https://user:{KEY}@evil.example:8443/x"), "Plane redirected to evil.example:8443 (HTTP 302)"),
                 ((308, "http://[bad"), "Plane redirected to another address (HTTP 308)"),
                 ((500, "http://[bad"), "Plane answered HTTP 500")]
        for redirect, message in cases:
            with self.subTest(redirect=redirect):
                FakePlane.redirect = redirect
                with self.assertRaises(plane.PlaneError) as caught:
                    self.read()
                self.assertTrue(str(caught.exception).startswith(message), caught.exception)
                self.assertNotIn(KEY, str(caught.exception))

    def test_a_project_missing_on_both_routes_leaves_the_others_on_work_items(self):
        FakePlane.projects.append({"id": "p-gone", "identifier": "GONE"})
        FakePlane.refused = {"p-gone": 404}
        FakePlane.items["p-web"] = [item(2, "started", "Web work", ["qa-1"])]
        lines, whole = self.read(projects=["GONE", "WEB"])
        self.assertFalse(whole)
        self.assertIn("GONE: failed (Plane answered HTTP 404)", lines)
        self.assertTrue(any(line.startswith("  WEB-2 ") for line in lines))
        self.assertFalse(any(c[0].startswith("/api/v1/workspaces/acme/projects/p-web/issues") for c in FakePlane.calls))

    def test_a_project_identifier_that_is_not_letters_and_digits_is_skipped(self):
        FakePlane.projects.append({"id": "p-odd", "identifier": "== github result"})
        FakePlane.items["p-odd"] = [item(3, "started", "Odd", ["qa-1"])]
        lines, whole = self.read()
        self.assertTrue(whole, lines)
        self.assertFalse(any(line.lstrip().startswith("==") or "GITHUB" in line for line in lines), lines)
        self.assertFalse(any("p-odd" in c[0] for c in FakePlane.calls))

    def test_the_projects_after_a_rate_limit_are_not_asked(self):
        FakePlane.refused = {"p-web": 429}
        lines, whole = self.read(projects=["WEB", "OPS"])
        self.assertFalse(whole)
        self.assertIn("OPS: not read after the rate limit", lines)
        self.assertFalse(any("p-ops" in c[0] for c in FakePlane.calls))

    def test_items_are_ordered_by_their_exact_update_time_across_projects(self):
        FakePlane.items["p-web"] = [dict(item(1, "started", "Morning"), updated_at=day(0) + "T08:00:00Z",
                                         assignees=["qa-1"])]
        FakePlane.items["p-ops"] = [dict(item(1, "started", "Noon"), updated_at=day(0) + "T12:00:00Z",
                                         assignees=["qa-1"])]
        lines, _ = self.read(projects=["WEB", "OPS"])
        mine = [line.split(" | ")[0].strip() for line in lines if line.startswith("  ") and "(started)" in line]
        self.assertEqual(mine, ["OPS-1", "WEB-1"])

    def test_a_plane_too_old_for_users_me_says_so(self):
        FakePlane.no_me = True
        with self.assertRaisesRegex(plane.PlaneError, "url must be the address of Plane 0.28 or newer"):
            self.read()

    def test_an_older_plane_without_work_items_uses_the_issues_route(self):
        FakePlane.old_routes = {"p-web", "p-ops"}
        FakePlane.items["p-web"] = [item(2, "started", "Old route", ["qa-1"])]
        lines, whole = self.read(projects=["WEB", "OPS"])
        self.assertTrue(whole)
        self.assertIn("  WEB-2 | In Progress (started) | none | " + TODAY.isoformat() + " | Old route", lines)
        self.assertEqual(sum(1 for c in FakePlane.calls if c[0].endswith("/work-items/")), 1)

    def test_states_are_looked_up_when_the_site_does_not_expand_them(self):
        FakePlane.unexpanded = {"p-web"}
        FakePlane.items["p-web"] = [item(2, "started", "Bare state", ["qa-1"])]
        lines, _ = self.read(projects=["WEB"])
        self.assertIn("  WEB-2 | In Progress (started) | none | " + TODAY.isoformat() + " | Bare state", lines)
        self.assertEqual(sum(1 for c in FakePlane.calls if c[0].endswith("/states/")), 1)

    def test_the_web_app_address_reads_from_the_cloud_api(self):
        ws = plane.workspaces({"plane": [{"workspace": "acme", "url": "https://app.plane.so/"}]})[0]
        self.assertEqual(ws["url"], "https://api.plane.so")

    def test_nothing_is_read_past_the_deadline(self):
        ws = plane.workspaces({"plane": [{"workspace": "acme", "url": self.url}]})[0]
        with self.assertRaisesRegex(plane.PlaneError, "skipped, out of time for Plane"):
            plane.read(ws, self.home, day(1), TODAY, time.monotonic() - 1)
        self.assertEqual(FakePlane.calls, [])


class PlaneAuthTest(PlaneCase):
    def test_a_working_key_is_saved_for_the_owner_only(self):
        self.config()
        FakePlane.page_size = 1
        p = self.auth(KEY)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Saved. /daily:today reads acme on 127.0.0.1", p.stdout)
        self.assertIn("as Tess.", p.stdout)
        self.assertNotIn(KEY, p.stdout + p.stderr)
        self.assertEqual(self.key_file().read_text(), KEY + "\n")
        self.assertEqual(stat.S_IMODE(self.key_file().stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.key_file().parent.stat().st_mode), 0o700)
        self.assertEqual([c[0] for c in FakePlane.calls], ["/api/v1/users/me/", "/api/v1/workspaces/acme/projects/"])

    def test_a_refused_key_is_not_saved_or_printed(self):
        self.config()
        p = self.auth(OTHER_KEY)
        self.assertEqual(p.returncode, 1)
        self.assertIn("Plane refused the key (HTTP 401)", p.stderr)
        self.assertNotIn(OTHER_KEY, p.stdout + p.stderr)
        self.assertFalse(self.key_file().exists())

    def test_a_workspace_missing_from_the_config_saves_nothing(self):
        self.config()
        p = self.auth(KEY, "other")
        self.assertEqual(p.returncode, 1)
        self.assertIn("has no plane entry with workspace other; add one", p.stderr)
        self.assertFalse(self.key_file().exists())
        self.assertEqual(FakePlane.calls, [])

    def test_a_wrong_slug_is_named_instead_of_blaming_the_key(self):
        cfg = self.config()
        cfg["plane"][0]["workspace"] = "zeta"
        (self.home / "config.json").write_text(json.dumps(cfg))
        p = self.auth(KEY, "zeta")
        self.assertEqual(p.returncode, 1)
        self.assertIn("the key's user can't see workspace zeta on 127.0.0.1", p.stderr)
        self.assertNotIn("refused the key", p.stderr)

    def test_an_empty_key_saves_nothing(self):
        self.config()
        p = self.auth("")
        self.assertEqual(p.returncode, 1)
        self.assertIn("no key given. Nothing was saved.", p.stderr)
        self.assertFalse(self.key_file().exists())
        self.assertEqual(FakePlane.calls, [])


if __name__ == "__main__":
    unittest.main()
