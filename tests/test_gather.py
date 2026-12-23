from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

GATHER = Path(__file__).resolve().parents[1] / "skills" / "today" / "gather.py"
TOKEN = "tok-SECRET-123"
ALT_TOKEN = "tok-ALT-456"

FAKE_GH = r'''
import json, os, sys, time
TOKENS = {"tester": "tok-SECRET-123", "alt": "tok-ALT-456"}
args = sys.argv[1:]

def opt(name):
    return args[args.index(name) + 1] if name in args else None

if args[:2] == ["auth", "token"]:
    if opt("--user") not in TOKENS:
        sys.stderr.write("no oauth token found for %s\n" % opt("--user"))
        sys.exit(1)
    print(TOKENS[opt("--user")])
    sys.exit(0)
token = os.environ.get("GH_TOKEN")
login = {v: k for k, v in TOKENS.items()}.get(token) if token else "active-user"
if not login:
    sys.stderr.write("HTTP 401: bad credentials\n")
    sys.exit(1)
if args[:2] == ["api", "user"]:
    print(json.dumps({"login": login}))
    sys.exit(0)
if args[:2] == ["search", "prs"]:
    owner = opt("--owner")
    if owner == "SlowOrg":
        time.sleep(60)
    if owner == "BadOrg":
        sys.stderr.write("HTTP 502 using token %s\n" % token)
        sys.exit(1)
    repo = {"name": "api", "nameWithOwner": owner + "/api"}
    if owner == "EmptyOrg":
        out = []
    elif owner == "SlowViewOrg" and "--state" in args and "--review-requested" not in args:
        out = [{"repository": repo, "number": n} for n in range(1, 21)]
    elif "--review-requested" in args:
        out = [{"repository": repo, "number": 7, "title": "Review me", "author": {"login": "pat"}}]
    elif "--merged" in args:
        out = [{"repository": repo, "number": 5, "closedAt": "2026-12-07T10:11:12Z",
                "title": "Merged %s by %s as %s" % (opt("--merged-at"), opt("--author"), login)}]
    else:
        out = [{"repository": repo, "number": 9}]
    print(json.dumps(out))
    sys.exit(0)
if args[:2] == ["pr", "view"]:
    if opt("--repo").startswith("SlowViewOrg/"):
        time.sleep(60)
    print(json.dumps({
        "number": int(args[2]), "title": "Open thing", "isDraft": False, "reviewDecision": "",
        "mergeable": "MERGEABLE", "updatedAt": "2026-12-07T09:00:00Z",
        "statusCheckRollup": [{"conclusion": "SUCCESS"}, {"conclusion": "SUCCESS"},
                              {"conclusion": "", "state": "PENDING"}, {"status": "IN_PROGRESS"}],
    }))
    sys.exit(0)
sys.stderr.write("unexpected: " + " ".join(args) + "\n")
sys.exit(3)
'''


def load_gather():
    spec = importlib.util.spec_from_file_location("daily_gather", GATHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GatherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="daily-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(f"#!{sys.executable}\n{FAKE_GH}")
        gh.chmod(0o755)
        self.env = dict(
            os.environ,
            DAILY_HOME=str(self.home),
            PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.com",
            GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.com",
        )
        self.env.pop("GH_TOKEN", None)

    def write_config(self, repos=(), globs=(), top=None, **github):
        gh = {"gh_user": "tester", "author": "tester", "orgs": ["GoodOrg"]}
        gh.update(github)
        cfg = {"name": "Test", "audience": "the team", "github": gh,
               "repos": str(repos) if isinstance(repos, Path) else [str(r) for r in repos],
               "worktree_globs": [str(g) for g in globs], **(top or {})}
        (self.home / "config.json").write_text(json.dumps(cfg))

    def gather(self, *args):
        return subprocess.run([sys.executable, str(GATHER), *args], capture_output=True,
                              text=True, env=self.env, timeout=120)

    def git(self, repo, *args, **env):
        subprocess.run(["git", *args], cwd=repo, env={**self.env, **env}, check=True, capture_output=True)

    def make_repo(self, name, unpushed, days_ago=0):
        repo = self.tmp / name
        repo.mkdir()
        remote = self.tmp / f"{name}.git"
        when = f"{int(time.time()) - days_ago * 86400} +0000"
        dates = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        self.git(repo, "init", "-q")
        self.git(repo, "checkout", "-q", "-b", "main")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "one", **dates)
        self.git(self.tmp, "clone", "-q", "--bare", str(repo), str(remote))
        self.git(repo, "remote", "add", "origin", str(remote))
        self.git(repo, "fetch", "-q", "origin")
        self.git(repo, "branch", "-q", "-u", "origin/main")
        if unpushed:
            self.git(repo, "commit", "-q", "--allow-empty", "-m", "two", **dates)
        return repo

    def test_missing_config_exits_2_and_names_path(self):
        other = self.tmp / "elsewhere"
        r = self.gather("--home", str(other))
        self.assertEqual(r.returncode, 2)
        self.assertIn(str(other / "config.json"), r.stderr)

    def test_missing_required_keys_named(self):
        (self.home / "config.json").write_text(json.dumps({"github": {"orgs": ["GoodOrg"]}}))
        r = self.gather()
        self.assertEqual(r.returncode, 2)
        self.assertIn("github.author", r.stderr)
        self.assertIn(str(self.home / "config.json"), r.stderr)

    def test_since_is_latest_plan_date(self):
        self.write_config()
        plans = self.home / "plans"
        plans.mkdir()
        (plans / "2026-12-01.md").write_text("# Plan 2026-12-01\n## Items\n| OLD-1 |\n")
        (plans / "2026-12-05.md").write_text(
            "# Plan 2026-12-05\n## Message\nsecret message\n## Items\n| ABC-101 | 2 |\n")
        (plans / "notes.md").write_text("not a plan")
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("since=2026-12-05", r.stdout.splitlines()[0])
        self.assertIn(f"== Last plan: {plans / '2026-12-05.md'}", r.stdout)
        self.assertIn("| ABC-101 | 2 |", r.stdout)
        self.assertNotIn("secret message", r.stdout)
        self.assertIn("api#5 | 2026-12-07T10:11 | Merged >=2026-12-05", r.stdout)
        self.assertIn("== Merged since 2026-12-05 (done since the last plan)", r.stdout)

    def test_since_defaults_to_previous_workday(self):
        gather = load_gather()
        for day, expected in [("2026-12-07", "2026-12-04"), ("2026-12-08", "2026-12-07"),
                              ("2026-12-06", "2026-12-04"), ("2026-12-05", "2026-12-04")]:
            self.assertEqual(gather.previous_workday(dt.date.fromisoformat(day)).isoformat(), expected, day)
        self.write_config()
        r = self.gather()
        previous = gather.previous_workday(dt.date.today())
        self.assertIn(f"since={previous}", r.stdout.splitlines()[0])
        self.assertIn("== Last plan: none", r.stdout)
        self.assertIn(f"== Merged since {previous} (previous working day)\n", r.stdout)

    def test_pr_sections_and_carryover_printed(self):
        self.write_config()
        (self.home / "carryover.md").write_text("# Carry-over\n\n- [ ] push the record branch (added 2026-12-08)\n")
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("api#9 | draft=false | no-review | IN_PROGRESS=1,PENDING=1,SUCCESS=2 "
                      "| MERGEABLE | 2026-12-07 | Open thing", r.stdout)
        self.assertIn("api#7 | pat | Review me", r.stdout)
        self.assertIn("== Carry-over list\n# Carry-over\n\n- [ ] push the record branch", r.stdout)

    def test_failing_org_prints_one_line_and_others_continue(self):
        self.write_config(orgs=["GoodOrg", "BadOrg"])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("GoodOrg/api#9 | draft=false", r.stdout)
        self.assertIn("BadOrg: failed (exit 1: HTTP 502", r.stdout)
        self.assertIn("== Carry-over list\n(none)", r.stdout)

    def test_token_never_printed(self):
        self.write_config(orgs=["GoodOrg", "BadOrg", {"org": "BadOrg", "gh_user": "alt"}])
        r = self.gather()
        for token in (TOKEN, ALT_TOKEN):
            self.assertNotIn(token, r.stdout)
            self.assertNotIn(token, r.stderr)
        self.assertIn("using token ***", r.stdout)

    def test_token_failure_skips_github_sections_only(self):
        self.write_config(gh_user="nobody")
        (self.home / "carryover.md").write_text("- [ ] item\n")
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("GoodOrg: failed (no gh token for nobody", r.stdout)
        self.assertIn("== Carry-over list\n- [ ] item", r.stdout)

    def test_org_entries_override_account_and_author(self):
        self.write_config(orgs=["GoodOrg", {"org": "AltOrg", "gh_user": "alt", "author": "alt-author"}])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("GoodOrg | tester | tester\nAltOrg | alt-author | alt\n", r.stdout)
        self.assertIn("GoodOrg/api#5 | 2026-12-07T10:11 | Merged >=", r.stdout)
        self.assertRegex(r.stdout, r"GoodOrg/api#5 .* by tester as tester\n")
        self.assertRegex(r.stdout, r"AltOrg/api#5 .* by alt-author as alt\n")

    def test_active_account_login_shown_and_empty_org_named(self):
        self.write_config(gh_user="", orgs=["GoodOrg", "EmptyOrg"])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("GoodOrg | tester | active-user (active account)", r.stdout)
        self.assertIn("GoodOrg/api#7 | pat | Review me\nEmptyOrg: none", r.stdout)

    def test_merged_section_mentions_deploy_check_only_when_configured(self):
        self.write_config()
        r = self.gather()
        self.assertNotIn("deploy", r.stdout)
        self.write_config(top={"merged_prs_need_deploy_check": True})
        r = self.gather()
        self.assertRegex(r.stdout, r"== Merged since [\d-]+ \(previous working day; each needs a dev deploy check\)")
        (self.home / "plans").mkdir()
        (self.home / "plans" / "2026-12-05.md").write_text("# Plan 2026-12-05\n")
        r = self.gather()
        self.assertIn("== Merged since 2026-12-05 (each needs a dev deploy check)", r.stdout)

    def test_local_sections_first_and_slow_org_times_out(self):
        gather = load_gather()
        repo = self.make_repo("ahead-repo", unpushed=True)
        self.write_config(repos=[repo], orgs=["SlowOrg", "GoodOrg"])
        (self.home / "carryover.md").write_text("- [ ] item\n")
        out = io.StringIO()
        start = time.monotonic()
        with mock.patch.object(gather, "GH_DEADLINE", 2), mock.patch.dict(os.environ, self.env, clear=True), \
                redirect_stdout(out):
            self.assertEqual(gather.main([]), 0)
        self.assertLess(time.monotonic() - start, 20)
        text = out.getvalue()
        order = ["== Local work: commits on no remote", "ahead-repo | main | ahead=1", "== Carry-over list\n- [ ] item",
                 "== GitHub logins", "== Open PRs", "SlowOrg: failed (timed out", "GoodOrg/api#9 | draft=false"]
        found = [text.find(s) for s in order]
        self.assertNotIn(-1, found, text)
        self.assertEqual(found, sorted(found), text)
        self.assertEqual(text.count("SlowOrg: failed ("), 3, text)

    def test_git_calls_leave_the_index_alone(self):
        repo = self.make_repo("index-repo", unpushed=False)
        (repo / "f.txt").write_text("a\n")
        self.git(repo, "add", "f.txt")
        self.git(repo, "commit", "-q", "-m", "file")
        later = time.time() + 5
        os.utime(repo / "f.txt", (later, later))
        before = os.stat(repo / ".git" / "index")
        self.write_config(repos=[repo])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        after = os.stat(repo / ".git" / "index")
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))

    def test_unpushed_repo_listed_and_clean_repo_skipped(self):
        ahead = self.make_repo("ahead-repo", unpushed=True)
        clean = self.make_repo("clean-repo", unpushed=False)
        self.write_config(repos=[ahead, clean, self.tmp / "gone"])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"ahead-repo \| main \| ahead=1 \| dirty=0 \| last commit \d\d-\d\d")
        self.assertNotIn("clean-repo", r.stdout)
        self.assertIn(f"{self.tmp / 'gone'} | not found", r.stdout)

    def test_repos_as_one_string_and_detached_head_with_changes(self):
        repo = self.make_repo("detached-repo", unpushed=False)
        self.git(repo, "checkout", "-q", "--detach")
        (repo / "notes.txt").write_text("wip")
        self.write_config(repos=repo)
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"detached-repo \| detached at [0-9a-f]+ \| ahead=0 \(no upstream\) \| dirty=1")

    def test_other_branches_and_old_uncommitted_work_listed(self):
        repo = self.make_repo("multi-repo", unpushed=False)
        self.git(repo, "checkout", "-q", "-b", "side")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "side work")
        self.git(repo, "checkout", "-q", "main")
        old = self.make_repo("old-repo", unpushed=False, days_ago=30)
        (old / "wip.txt").write_text("wip")
        self.write_config(repos=[repo, old])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"multi-repo \| side \| ahead=1 \(no upstream\) \| dirty=0 \| last commit")
        self.assertRegex(r.stdout, r"old-repo \| main \| ahead=0 \| dirty=1 \| last commit")

    def test_worktrees_of_one_repo_report_each_branch_once(self):
        repo = self.make_repo("wt-repo", unpushed=False)
        tree = self.tmp / "trees" / "wt-feat"
        self.git(repo, "worktree", "add", "-q", "-b", "feat", str(tree))
        self.git(tree, "commit", "-q", "--allow-empty", "-m", "feat work")
        (tree / "wip.txt").write_text("wip")
        self.write_config(repos=[repo, tree], globs=[self.tmp / "trees" / "*"])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.count("| feat |"), 1, r.stdout)
        self.assertRegex(r.stdout, r"wt-repo \| feat \| ahead=1 \(no upstream\) \| dirty=1 \| last commit")

    def test_clean_detached_tree_skipped_and_gone_upstream_labelled(self):
        detached = self.make_repo("detached-repo", unpushed=False)
        self.git(detached, "checkout", "-q", "--detach")
        gone = self.make_repo("gone-repo", unpushed=False)
        self.git(gone, "checkout", "-q", "-b", "done")
        self.git(gone, "commit", "-q", "--allow-empty", "-m", "done work")
        self.git(gone, "push", "-q", "-u", "origin", "done")
        self.git(gone, "checkout", "-q", "main")
        self.git(gone, "merge", "-q", "--ff-only", "done")
        self.git(gone, "push", "-q", "origin", "main")
        self.git(gone, "push", "-q", "origin", "--delete", "done")
        self.git(gone, "checkout", "-q", "-b", "feat")
        self.git(gone, "commit", "-q", "--allow-empty", "-m", "feat work")
        self.git(gone, "push", "-q", "-u", "origin", "feat")
        self.git(gone, "push", "-q", "origin", "--delete", "feat")
        empty_remote = self.tmp / "fresh.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(empty_remote))
        self.git(self.tmp, "clone", "-q", str(empty_remote), "fresh-clone")
        self.git(self.tmp / "fresh-clone", "commit", "-q", "--allow-empty", "-m", "first")
        self.git(self.tmp / "fresh-clone", "branch", "second")
        self.write_config(repos=[detached, gone, self.tmp / "fresh-clone"])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("detached-repo", r.stdout)
        self.assertRegex(r.stdout, r"gone-repo \| feat \| upstream gone \(probably merged\) \| ahead=1 \| dirty=0")
        self.assertRegex(r.stdout, r"fresh-clone \| main \| upstream gone \(probably merged\) \| ahead=1 \| dirty=0")
        self.assertRegex(r.stdout, r"fresh-clone \| second \| ahead=1 \(no upstream\) \| dirty=0")
        self.assertNotIn("no remote-tracking refs", r.stdout)
        self.assertNotIn("| done |", r.stdout)
        self.assertNotIn("no-upstream", r.stdout)

    def test_bad_repo_entries_explain_themselves(self):
        self.env["HOME"] = str(self.tmp)
        plain = self.tmp / "plain"
        plain.mkdir()
        empty = self.tmp / "empty"
        self.git(self.tmp, "init", "-q", str(empty))
        self.make_repo("globbed-a", unpushed=True)
        (self.tmp / "globbed-b").mkdir()
        (self.tmp / "trees" / "not-a-tree").mkdir(parents=True)
        self.write_config(repos=[plain, empty, "~/globbed-?", "~/nothing-*"], globs=["~/trees/*"])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"{plain} | not a git repo", r.stdout)
        self.assertIn(f"{empty} | no commits yet", r.stdout)
        self.assertRegex(r.stdout, r"globbed-a \| main \| ahead=1 \| dirty=0")
        self.assertIn("~/nothing-* | not found", r.stdout)
        self.assertEqual(r.stdout.count("not a git repo"), 1, r.stdout)


    def test_wrongly_typed_config_values_exit_2_and_name_the_type(self):
        cases = [({"gh_user": ["x"]}, "github.gh_user as a list"),
                 ({"orgs": ["A", {"org": "B", "gh_user": {"a": 1}}]}, "with gh_user as an object"),
                 ({"orgs": [{"org": 5}]}, "with org as a number"),
                 ({"author": 7}, "github.author as a number"),
                 ({"orgs": [["A"]]}, "entry that is a list"),
                 ({"orgs": "GoodOrg"}, "has github.orgs as a string; it must be a list")]
        for github, message in cases:
            self.write_config(**github)
            r = self.gather()
            self.assertEqual(r.returncode, 2, (github, r.stdout, r.stderr))
            self.assertIn(message, r.stderr)
            self.assertNotIn("missing", r.stderr)

    def test_time_tracking_modes_print_with_ask_as_the_default(self):
        for top, line in [(None, "time_tracking: tasks=ask timer=ask"),
                          ({"time_tracking": None}, "time_tracking: tasks=ask timer=ask"),
                          ({"time_tracking": {"tasks": None}}, "time_tracking: tasks=ask timer=ask"),
                          ({"time_tracking": {"tasks": "auto"}}, "time_tracking: tasks=auto timer=ask"),
                          ({"time_tracking": {"tasks": "off", "timer": "auto"}}, "time_tracking: tasks=off timer=auto")]:
            self.write_config(top=top)
            r = self.gather()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(f"\n{line}\n", r.stdout)

    def test_bad_time_tracking_values_exit_2_and_name_the_choices(self):
        for value, message in [("auto", "has time_tracking as a string; it must be an object"),
                               ({"timer": "yes"}, "has time_tracking.timer as \"yes\"; it must be auto, ask or off"),
                               ({"tasks": True}, "has time_tracking.tasks as true; it must be auto, ask or off"),
                               ({"timers": "auto"}, "has time_tracking.timers; the keys are tasks and timer")]:
            self.write_config(top={"time_tracking": value})
            r = self.gather()
            self.assertEqual(r.returncode, 2, (value, r.stdout, r.stderr))
            self.assertIn(message, r.stderr)

    def test_a_repos_fsmonitor_setting_never_runs(self):
        repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, repo, ignore_errors=True)
        marker = repo.parent / f"{repo.name}-fsmonitor-ran"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "core.fsmonitor", f"touch {marker}; false"], check=True)
        (repo / "new.txt").write_text("x")
        lines = list(load_gather().local_work([str(repo)], []))
        self.assertFalse(marker.exists(), lines)
        self.assertTrue(any("dirty=1" in line for line in lines), lines)

    def test_github_result_is_complete_only_when_every_read_worked(self):
        for orgs, result in [(["GoodOrg"], "complete"), (["EmptyOrg"], "complete"),
                             (["GoodOrg", "BadOrg"], "partial: 3 reads failed or were skipped")]:
            self.write_config(orgs=orgs)
            r = self.gather()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(r.stdout.endswith(f"\n== GitHub result\n{result}\n"), (orgs, r.stdout[-300:]))

    def test_posting_mode_prints_with_off_as_the_default_and_old_booleans_mapped(self):
        for top, line in [(None, "posting: off"),
                          ({"slack": None}, "posting: off"),
                          ({"slack": {"post": False, "channel_id": "C0123ABCD"}}, "posting: off"),
                          ({"slack": {"post": True, "channel_id": "C0123ABCD"}}, "posting: ask to C0123ABCD"),
                          ({"slack": {"post": "auto", "channel_id": "G0123ABCD"}}, "posting: auto to G0123ABCD")]:
            self.write_config(top=top)
            r = self.gather()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(f"\n{line}\n", r.stdout)

    def test_hours_in_message_line_defaults_to_yes(self):
        for top, line in [(None, "hours in message: yes"),
                          ({"hours": {"target": 7.5, "max": 8}}, "hours in message: yes"),
                          ({"hours": {"target": 7.5, "max": 8, "in_message": False}}, "hours in message: no")]:
            self.write_config(top=top)
            r = self.gather()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(f"\n{line}\n", r.stdout)

    def test_bad_hours_values_exit_2(self):
        for value, message in [([7.5], "has hours as a list; it must be an object"),
                               ({"in_message": "no"}, 'has hours.in_message as "no"; it must be true or false')]:
            self.write_config(top={"hours": value})
            r = self.gather()
            self.assertEqual(r.returncode, 2, (value, r.stdout))
            self.assertIn(message, r.stderr)

    def test_linear_must_be_an_object_or_false(self):
        for value in ("off", True, [], {"team": 5}):
            with self.subTest(linear=value):
                self.write_config(top={"linear": value})
                p = self.gather()
                self.assertEqual(p.returncode, 2)
                self.assertIn(f"has linear as {json.dumps(value)}; it must be an object such as", p.stderr)
        for value in (None, {"team": None}):
            self.write_config(top={"linear": value})
            self.assertIn("trackers: linear\n", self.gather().stdout)

    def test_bad_posting_values_exit_2_and_name_the_choices(self):
        for value, message in [("auto", "has slack as a string; it must be an object"),
                               ({"post": "yes"}, "has slack.post as \"yes\"; it must be off, ask or auto"),
                               ({"post": 1}, "has slack.post as 1; it must be off, ask or auto"),
                               ({"post": "auto"}, "has slack.post auto but slack.channel_id is null"),
                               ({"post": "ask", "channel_id": "#dev-standup"},
                                "has slack.post ask but slack.channel_id is \"#dev-standup\"; it must be a channel ID")]:
            self.write_config(top={"slack": value})
            r = self.gather()
            self.assertEqual(r.returncode, 2, (value, r.stdout, r.stderr))
            self.assertIn(message, r.stderr)

    def test_org_entry_with_empty_gh_user_uses_the_active_account(self):
        self.write_config(orgs=["GoodOrg", {"org": "OwnOrg", "gh_user": ""}])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("GoodOrg | tester | tester\nOwnOrg | tester | active-user (active account)\n", r.stdout)

    def test_prs_left_at_the_deadline_collapse_into_one_line(self):
        gather = load_gather()
        self.write_config(orgs=["SlowViewOrg"])
        out = io.StringIO()
        with mock.patch.object(gather, "GH_DEADLINE", 2), mock.patch.dict(os.environ, self.env, clear=True), \
                redirect_stdout(out):
            self.assertEqual(gather.main([]), 0)
        text = out.getvalue()
        self.assertIn("SlowViewOrg: 20 PRs not checked (past the 2s GitHub limit)\n", text)
        self.assertNotIn("view failed", text)

    def test_ahead_counts_commits_on_no_remote(self):
        repo = self.make_repo("pushed-repo", unpushed=False)
        self.git(repo, "checkout", "-q", "-b", "x", "origin/main")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "x work")
        self.git(repo, "push", "-q", "origin", "HEAD")
        self.write_config(repos=[repo])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("pushed-repo", r.stdout)

    def test_bare_clone_lists_only_checked_out_branches(self):
        origin = self.make_repo("origin-repo", unpushed=False)
        self.git(origin, "checkout", "-q", "-b", "mate")
        self.git(origin, "commit", "-q", "--allow-empty", "-m", "teammate work")
        self.git(self.tmp, "clone", "-q", "--bare", str(origin), "team.git")
        tree = self.tmp / "team-mine"
        self.git(self.tmp / "team.git", "worktree", "add", "-q", "-b", "mine", str(tree), "main")
        self.git(tree, "commit", "-q", "--allow-empty", "-m", "my work")
        self.write_config(repos=[tree])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("team | no remote-tracking refs (bare clone? set remote.origin.fetch and fetch), "
                      "so only checked-out branches are shown", r.stdout)
        self.assertRegex(r.stdout, r"team \| mine \| ahead=1 \(no upstream\) \| dirty=0")
        self.assertNotIn("| mate |", r.stdout)
        self.assertNotIn("| main |", r.stdout)

    def test_unborn_branch_keeps_its_changes_and_other_branches(self):
        repo = self.make_repo("orphan-repo", unpushed=False)
        self.git(repo, "checkout", "-q", "-b", "side")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "side work")
        self.git(repo, "checkout", "-q", "--orphan", "fresh")
        (repo / "new.txt").write_text("new")
        self.write_config(repos=[repo])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("orphan-repo | fresh | no commits yet | dirty=1", r.stdout)
        self.assertRegex(r.stdout, r"orphan-repo \| side \| ahead=1 \(no upstream\) \| dirty=0")
        self.assertNotIn(f"{repo} | no commits yet", r.stdout)


    def test_bare_mode_covers_mirrors_and_unfetched_remotes(self):
        up = self.make_repo("up-repo", unpushed=False)
        self.git(up, "checkout", "-q", "-b", "mate")
        self.git(up, "commit", "-q", "--allow-empty", "-m", "teammate work")
        self.git(up, "push", "-q", "origin", "mate")
        upstream = str(self.tmp / "up-repo.git")
        self.git(self.tmp, "clone", "-q", "--mirror", upstream, "mirror.git")
        self.git(self.tmp, "clone", "-q", "--bare", upstream, "forked.git")
        self.git(self.tmp / "forked.git", "remote", "add", "fork", str(self.tmp / "nowhere.git"))
        trees = []
        for base in ("mirror", "forked"):
            tree = self.tmp / f"wt-{base}"
            self.git(self.tmp / f"{base}.git", "worktree", "add", "-q", "-b", f"mine-{base}", str(tree), "main")
            self.git(tree, "commit", "-q", "--allow-empty", "-m", "my work")
            trees.append(tree)
        self.write_config(repos=trees)
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        for base in ("mirror", "forked"):
            self.assertIn(f"{base} | no remote-tracking refs", r.stdout)
            self.assertRegex(r.stdout, rf"{base} \| mine-{base} \| ahead=1[^|]* \| dirty=0")
        self.assertNotIn("| mate |", r.stdout)
        self.assertNotIn("| main |", r.stdout)

    def test_detached_head_without_local_branches_is_listed(self):
        self.make_repo("src-repo", unpushed=False)
        repo = self.tmp / "fetched-repo"
        self.git(self.tmp, "init", "-q", str(repo))
        self.git(repo, "remote", "add", "origin", str(self.tmp / "src-repo.git"))
        self.git(repo, "fetch", "-q", "origin", "main")
        self.git(repo, "checkout", "-q", "FETCH_HEAD")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "mine")
        (repo / "wip.txt").write_text("wip")
        empty = self.tmp / "new-repo"
        self.git(self.tmp, "init", "-q", str(empty))
        (empty / "draft.txt").write_text("draft")
        self.write_config(repos=[repo, empty])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"fetched-repo \| detached at [0-9a-f]+ \| ahead=1 \(no upstream\) \| dirty=1")
        self.assertIn(f"{empty} | no commits yet | dirty=1", r.stdout)

    def test_glob_matched_worktree_git_cannot_read_is_reported(self):
        repo = self.make_repo("moved-repo", unpushed=False)
        tree = self.tmp / "trees" / "moved-tree"
        self.git(repo, "worktree", "add", "-q", "-b", "t", str(tree))
        (tree / "wip.txt").write_text("wip")
        repo.rename(self.tmp / "moved-repo-elsewhere")
        (self.tmp / "trees" / "plain").mkdir()
        self.write_config(globs=[self.tmp / "trees" / "*"])
        r = self.gather()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"{tree} | failed (exit 128", r.stdout)
        self.assertNotIn("plain", r.stdout)


if __name__ == "__main__":
    unittest.main()
