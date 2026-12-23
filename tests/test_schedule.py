"""schedule.py with a fake claude, a fake post.py and a recorded launchctl."""
from __future__ import annotations

import datetime as dt
import fcntl
import importlib.util
import io
import json
import os
import plistlib
import shutil
import stat
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCHEDULE = Path(__file__).resolve().parents[1] / "skills" / "today" / "schedule.py"
THURSDAY = dt.datetime(2026, 12, 10, 11, 30)

FAKE_CLAUDE = r'''
import json, os, pathlib, sys, time
if sys.argv[1:] == ["--version"]:
    print(os.environ.get("FAKE_CLAUDE_VERSION", "2.1.400") + " (Claude Code)")
    sys.exit(0)
pathlib.Path(os.environ["FAKE_RECORD"]).write_text(json.dumps({
    "argv": sys.argv[1:], "cwd": os.getcwd(), "home": os.environ.get("DAILY_HOME"),
    "automated": os.environ.get("TIMELOG_AUTOMATED"), "nested": os.environ.get("CLAUDECODE")}))
mode = os.environ.get("FAKE_CLAUDE_MODE", "post")
home = pathlib.Path(os.environ["DAILY_HOME"])
if mode == "post":
    plan = home / "plans" / "2026-12-10.md"
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text("# Plan 2026-12-10\n## Message\nhi\n\n## Posted\nnow to C0STANDUP (ts 1)\n")
    (home / "state" / "posted").mkdir(parents=True, exist_ok=True)
    (home / "state" / "posted" / "2026-12-10").write_text("now to C0STANDUP (ts 1)\n")
    print("POSTED")
elif mode == "fake-marker":
    plan = home / "plans" / "2026-12-10.md"
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text("# Plan 2026-12-10\n## Message\nhi\n\n## Posted\nnot really\n")
    print("POSTED")
elif mode == "spawn":
    import subprocess
    subprocess.Popen([sys.executable, "-c", "import pathlib, sys, time; time.sleep(3); "
                      "pathlib.Path(sys.argv[1]).write_text('x')", os.environ["FAKE_MARKER"]])
    time.sleep(10)
elif mode == "refuse":
    print("Linear could not be read.\nNOT POSTED: Linear tools unavailable")
elif mode == "sleep":
    time.sleep(10)
'''

FAKE_POST = r'''
import json, os, pathlib, sys
args = sys.argv[1:]
pathlib.Path(os.environ["FAKE_RECORD"]).write_text(json.dumps({"argv": args, "home": os.environ.get("DAILY_HOME")}))
if os.environ.get("FAKE_POST_FAIL"):
    sys.stderr.write("daily: Slack chat.postMessage refused: not_in_channel\n")
    sys.exit(1)
plan = pathlib.Path(args[args.index("--plan") + 1])
with plan.open("a") as f:
    f.write("\n## Posted\nnow to C0STANDUP (ts 1)\n")
record = pathlib.Path(os.environ["DAILY_HOME"]) / "state" / "posted" / plan.name.split(".")[0]
record.parent.mkdir(parents=True, exist_ok=True)
record.write_text("now\n")
print("Posted the plan to C0STANDUP.")
'''


def load_schedule():
    spec = importlib.util.spec_from_file_location("daily_schedule", SCHEDULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(0o755)
    return path


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        self.s = load_schedule()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "daily"
        self.home.mkdir()
        self.config({"time": "11:30", "allowed_tools": ["mcp__linear__list_issues"]})
        self.skill = self.tmp / "plugin" / "skills" / "today"
        script(self.skill / "post.py", FAKE_POST)
        self.claude = script(self.tmp / "bin" / "claude", FAKE_CLAUDE)
        self.record = self.tmp / "record.json"
        self.plan = self.home / "plans" / "2026-12-10.md"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DAILY_", "FAKE_"))}
        env.update(HOME=str(self.tmp / "user"), DAILY_SKILL_DIR=str(self.skill), FAKE_RECORD=str(self.record))
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.notes = []
        for name, value in (("notify", self.notes.append), ("INSTALLED", self.tmp / "installed_plugins.json")):
            patcher = mock.patch.object(self.s, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def config(self, schedule, post="auto", **top):
        (self.home / "config.json").write_text(json.dumps({"slack": {"post": post}, "schedule": schedule, **top}))

    def run_job(self, now=THURSDAY, due="11:30", claude=None):
        with redirect_stdout(io.StringIO()):
            return self.s.run(self.home, str(claude or self.claude), due, now)

    def unpost(self):
        self.plan.unlink()
        (self.home / "state" / "posted" / "2026-12-10").unlink()

    def recorded(self):
        return json.loads(self.record.read_text())

    def test_no_plan_runs_the_skill_headless_fenced_in(self):
        os.environ["CLAUDECODE"] = "1"
        notes = self.tmp / "notes" / "MEMORY.md"
        self.config({"allowed_tools": ["mcp__linear__list_issues"]}, notes_files=[str(notes)])
        self.assertEqual(self.run_job(), 0)
        rec = self.recorded()
        h, t = self.home, "mcp__plugin_timelog_timelog__"
        self.assertEqual(rec["argv"], [
            "-p", "/daily:today scheduled", "--setting-sources", "project", "--permission-mode", "dontAsk",
            "--plugin-dir", str(self.tmp / "plugin"),
            "--allowedTools", "Skill", f"Read(/{h}/plans/**)", f"Read(/{h}/carryover.md)", f"Read(/{h}/config.json)",
            f"Read(/{notes.resolve()})",
            f"Edit(/{h}/plans/2026-12-10.md)", f"Edit(/{h}/plans/2026-12-10.draft.md)", f"Edit(/{h}/carryover.md)",
            f"Bash(python3 {self.skill}/gather.py)", f"Bash(python3 {self.skill}/post.py send)",
            t + "status", t + "tasks", "mcp__linear__list_issues",
            "--disallowedTools", f"Read(/{h}/secrets/**)", f"Edit(/{h}/config.json)", f"Edit(/{h}/bin/**)",
            f"Edit(/{h}/state/**)", t + "switch", t + "stop"])
        self.assertTrue(f"Read(/{h}/plans/**)".startswith("Read(//"), "an absolute path needs // in a permission rule")
        self.assertFalse(any(":*" in a for a in rec["argv"]), "no rule may take extra arguments")
        self.assertEqual((rec["cwd"], rec["home"], rec["automated"], rec["nested"]),
                         (os.path.realpath(h / "run"), str(h), "1", None))
        self.assertEqual(list((h / "run").iterdir()), [])
        self.assertEqual(self.notes, [])
        self.assertIn("POSTED", (h / "logs" / "2026-12-10.log").read_text())

    def test_create_task_is_allowed_only_when_tasks_are_auto(self):
        for tasks, allowed in (("auto", True), ("ask", False), ("off", False)):
            self.config({}, time_tracking={"tasks": tasks})
            args = self.s.claude_args(self.home, self.skill, "2026-12-10")
            self.assertEqual("mcp__plugin_timelog_timelog__create_task" in args, allowed, tasks)

    def test_a_posted_line_written_into_the_plan_is_not_a_post(self):
        os.environ["FAKE_CLAUDE_MODE"] = "fake-marker"
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(len(self.notes), 1)
        os.environ["FAKE_CLAUDE_MODE"] = "post"
        self.assertEqual(self.run_job(), 0, "the next run posts the plan by hand path, as nothing was recorded")
        self.assertEqual(self.recorded()["argv"], ["send", "--plan", str(self.plan)])

    def test_a_timeout_stops_everything_the_run_started(self):
        marker = self.tmp / "late-post"
        os.environ.update(FAKE_CLAUDE_MODE="spawn", FAKE_MARKER=str(marker))
        with mock.patch.object(self.s, "RUN_SECONDS", 1):
            self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.notes[-1], "Today's plan was not posted: TimeoutExpired")
        time.sleep(3.5)
        self.assertFalse(marker.exists(), "a child of the timed-out run lived on")

    def test_any_unexpected_error_still_notifies(self):
        self.config({"skill_dir": 42})
        os.environ.pop("DAILY_SKILL_DIR")
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.notes[-1], "Today's plan was not posted: TypeError")

    def test_named_mcp_servers_are_copied_into_a_private_file_and_passed(self):
        claude_json = self.tmp / "claude.json"
        claude_json.write_text(json.dumps({
            "mcpServers": {"slack": {"type": "http", "url": "https://slack.example/mcp"}},
            "projects": {"/work/a": {"mcpServers": {"linear-team": {"type": "http", "url": "https://linear.example/mcp"},
                                                   "other": {"type": "stdio", "command": "x"}}}}}))
        self.config({"mcp_servers": ["linear-team"]})
        with mock.patch.object(self.s, "CLAUDE_JSON", claude_json):
            self.assertEqual(self.run_job(), 0)
            argv = self.recorded()["argv"]
            path = self.home / "secrets" / "mcp.json"
            self.assertEqual(argv[argv.index("--mcp-config") + 1], str(path))
            self.assertEqual(json.loads(path.read_text()),
                             {"mcpServers": {"linear-team": {"type": "http", "url": "https://linear.example/mcp"}}})
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.unpost()
            self.config({"mcp_servers": ["linear-gone"]})
            self.assertEqual(self.run_job(), 1)
            self.assertIn("no MCP server named linear-gone", self.notes[-1])
            self.config({"mcp_servers": "linear-team"})
            self.assertEqual(self.run_job(), 1)
            self.assertIn("schedule.mcp_servers must be a list", self.notes[-1])
            path.chmod(0o644)
            self.config({"mcp_servers": ["linear-team"]})
            for shape in (["not", "an", "object"], {"projects": {"/a": "text", "/b": {"mcpServers": []}}}):
                claude_json.write_text(json.dumps(shape))
                self.assertEqual(self.run_job(), 1)
                self.assertIn("no MCP server named linear-team", self.notes[-1])
            claude_json.write_text(json.dumps({"mcpServers": {"linear-team": {"type": "http", "url": "u"}}}))
            self.assertEqual(self.run_job(), 0)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, "a file left loose is tightened")

    def test_timelog_comes_in_by_plugin_dir_when_installed(self):
        timelog = self.tmp / "timelog"
        (timelog / ".claude-plugin").mkdir(parents=True)
        (timelog / ".claude-plugin" / "plugin.json").write_text("{}")
        self.s.INSTALLED.write_text(json.dumps({"plugins": {"timelog@nirbhays-store": [{"installPath": str(timelog)}]}}))
        self.assertEqual(self.s.plugin_dirs(self.home, self.skill),
                         ["--plugin-dir", str(self.tmp / "plugin"), "--plugin-dir", str(timelog)])
        self.config({"timelog_dir": str(self.tmp / "nowhere")})
        self.assertEqual(self.s.plugin_dirs(self.home, self.skill), ["--plugin-dir", str(self.tmp / "plugin")])

    def test_only_auto_posting_runs_anything(self):
        for post in ("off", "ask", True, False, None):
            self.config({}, post=post)
            self.assertEqual(self.run_job(), 1)
            self.assertIn("the schedule posts only when it is auto", self.notes[-1])
        self.plan.parent.mkdir(exist_ok=True)
        self.plan.write_text("# Plan 2026-12-10\n## Message\nhi\n")
        self.assertEqual(self.run_job(), 1, "not even a plan approved by hand")
        self.assertFalse(self.record.exists())
        self.assertNotIn("## Posted", self.plan.read_text())

    def test_a_missed_run_catching_up_before_the_days_time_skips_quietly(self):
        self.assertEqual(self.run_job(now=THURSDAY.replace(hour=9)), 0)
        self.assertFalse(self.record.exists())
        self.assertEqual(self.notes, [])
        self.assertFalse((self.home / "logs").exists())

    def test_a_second_run_while_one_is_going_does_nothing(self):
        with open(self.home / "schedule.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(self.run_job(), 0)
        self.assertFalse(self.record.exists())
        self.assertEqual(self.notes, [])

    def test_the_notification_passes_its_text_as_an_argument(self):
        fresh = load_schedule()
        done = mock.Mock(returncode=0, stderr="")
        with mock.patch.object(fresh.sys, "platform", "darwin"), \
                mock.patch.object(fresh.subprocess, "run", return_value=done) as run:
            self.assertIsNone(fresh.notify("Linear\u2019s \"server\" \\ down"))
        argv = run.call_args[0][0]
        self.assertEqual(argv[0], "osascript")
        self.assertEqual(argv[-1], "Linear\u2019s \"server\" \\ down")
        self.assertNotIn("Linear", " ".join(argv[1:-1]))
        failed = mock.Mock(returncode=1, stderr="syntax error")
        with mock.patch.object(fresh.sys, "platform", "darwin"), mock.patch.object(fresh.subprocess, "run",
                                                                                  return_value=failed):
            self.assertEqual(fresh.notify("x"), "syntax error")

    def test_a_failed_notification_is_logged(self):
        self.s.notify = lambda text: "exit 1"
        os.environ["FAKE_CLAUDE_MODE"] = "refuse"
        self.assertEqual(self.run_job(), 1)
        self.assertIn("notification failed: exit 1", (self.home / "logs" / "2026-12-10.log").read_text())

    def test_a_plan_approved_by_hand_is_posted_as_it_is(self):
        self.plan.parent.mkdir(exist_ok=True)
        self.plan.write_text("# Plan 2026-12-10\n## Message\nhi\n")
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(self.recorded(), {"argv": ["send", "--plan", str(self.plan)], "home": str(self.home)})

    def test_an_already_posted_plan_or_a_weekend_runs_nothing(self):
        self.assertEqual(self.run_job(now=dt.datetime(2026, 12, 12, 11, 30)), 0)
        (self.home / "state" / "posted").mkdir(parents=True)
        (self.home / "state" / "posted" / "2026-12-10").write_text("now\n")
        self.assertEqual(self.run_job(), 0)
        self.assertFalse(self.record.exists())
        self.assertEqual(self.notes, [])

    def test_a_run_that_posts_nothing_notifies_with_its_reason(self):
        os.environ["FAKE_CLAUDE_MODE"] = "refuse"
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.notes, ["Today's plan was not posted: Linear tools unavailable"])

    def test_a_failed_direct_post_notifies_with_post_errors_last_line(self):
        os.environ["FAKE_POST_FAIL"] = "1"
        self.plan.parent.mkdir(exist_ok=True)
        self.plan.write_text("# Plan 2026-12-10\n## Message\nhi\n")
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.notes, ["Today's plan was not posted: daily: Slack chat.postMessage refused: not_in_channel"])

    def test_the_reason_comes_from_this_run_not_an_earlier_one(self):
        os.environ["FAKE_CLAUDE_MODE"] = "refuse"
        self.run_job()
        os.environ["FAKE_CLAUDE_MODE"] = "silent"
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.notes[-1], "Today's plan was not posted: no output")

    def test_a_run_over_two_hours_late_posts_nothing(self):
        self.assertEqual(self.run_job(now=THURSDAY.replace(hour=13, minute=31)), 1)
        self.assertFalse(self.record.exists())
        self.assertIn("the 11:30 run started at 13:31", self.notes[0])
        self.assertEqual(self.run_job(now=THURSDAY.replace(hour=13, minute=30)), 0)
        self.assertTrue(self.record.exists())
        self.unpost()
        self.record.unlink()
        self.assertEqual(self.run_job(now=THURSDAY.replace(hour=18), due=None), 0, "a run by hand is never late")
        self.assertTrue(self.record.exists())

    def test_a_claude_too_old_or_a_hung_run_notifies(self):
        os.environ["FAKE_CLAUDE_VERSION"] = "2.0.19"
        self.assertEqual(self.run_job(), 1)
        self.assertIn("no Claude Code 2.1 or newer; checked", self.notes[-1])
        self.assertIn("(2.0.19)", self.notes[-1])
        del os.environ["FAKE_CLAUDE_VERSION"]
        os.environ["FAKE_CLAUDE_MODE"] = "sleep"
        with mock.patch.object(self.s, "RUN_SECONDS", 1):
            self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.notes[-1], "Today's plan was not posted: TimeoutExpired")

    def test_bad_allowed_tools_or_a_missing_skill_post_nothing(self):
        self.config({"allowed_tools": "mcp__linear__list_issues"})
        self.assertEqual(self.run_job(), 1)
        self.assertIn("schedule.allowed_tools must be a list", self.notes[-1])
        self.config({})
        os.environ["DAILY_SKILL_DIR"] = str(self.tmp / "nowhere")
        self.assertEqual(self.run_job(), 1)
        self.assertIn("can't find the installed daily plugin", self.notes[-1])

    def test_the_skill_folder_is_the_one_claude_code_recorded_at_install(self):
        del os.environ["DAILY_SKILL_DIR"]
        installed = self.tmp / "installed_plugins.json"
        cache = self.tmp / "cache" / "daily" / "abc123"
        script(cache / "skills" / "today" / "post.py", FAKE_POST)
        installed.write_text(json.dumps({"version": 2, "plugins": {
            "timelog@nirbhays-store": [{"installPath": str(self.tmp / "other")}],
            "daily@nirbhays-store": [{"scope": "user", "installPath": str(cache)}]}}))
        with mock.patch.object(self.s, "INSTALLED", installed):
            self.assertEqual(self.s.skill_dir(self.home), cache / "skills" / "today")

    def test_claude_is_the_one_given_else_path_else_the_newest_vscode_copy(self):
        ext = Path(os.environ["HOME"]) / ".vscode" / "extensions"
        for version in ("2.1.9", "2.1.10"):
            script(ext / f"anthropic.claude-code-{version}-darwin-arm64" / "resources" / "native-binary" / "claude",
                   f"print('{version} (Claude Code)')")
        old = script(self.tmp / "old" / "claude", "print('2.0.19 (Claude Code)')")
        with mock.patch.object(self.s, "PATH_ENV", str(old.parent)):
            found, version = self.s.find_claude(None)
            self.assertEqual(version, (2, 1, 10))
            self.assertIn("anthropic.claude-code-2.1.10-", found)
            with self.assertRaises(self.s.ScheduleError):
                self.s.find_claude(str(old))
        with mock.patch.object(self.s, "PATH_ENV", str(self.claude.parent)):
            self.assertEqual(self.s.find_claude(None), (str(self.claude), (2, 1, 400)))

    def test_install_copies_the_runner_writes_a_weekday_plist_and_loads_it(self):
        plist = self.tmp / "LaunchAgents" / "com.nirbhays-store.daily.plist"
        calls = []
        done = mock.Mock(returncode=0, stderr="")
        with mock.patch.object(self.s, "PLIST", plist), mock.patch.object(self.s.sys, "platform", "darwin"), \
                mock.patch.object(self.s, "launchctl", lambda *a: calls.append(a) or done):
            self.config({"time": "9:05"})
            message = self.s.install(self.home, None, str(self.claude))
        self.assertIn("weekdays at 09:05", message)
        runner = self.home / "bin" / "daily-schedule.py"
        self.assertEqual(runner.read_bytes(), SCHEDULE.read_bytes())
        job = plistlib.loads(plist.read_bytes())
        self.assertEqual(job["Label"], "com.nirbhays-store.daily")
        self.assertEqual(job["ProgramArguments"], ["/usr/bin/python3", str(runner), "--home", str(self.home), "run",
                                                   "--due", "09:05", "--claude", str(self.claude)])
        self.assertEqual(job["StartCalendarInterval"],
                         [{"Weekday": d, "Hour": 9, "Minute": 5} for d in range(1, 6)])
        self.assertEqual(job["StandardOutPath"], str(self.home / "logs" / "launchd.log"))
        self.assertIn("/usr/bin", job["EnvironmentVariables"]["PATH"])
        domain = f"gui/{os.getuid()}"
        self.assertEqual(calls, [("bootout", domain, str(plist)), ("bootstrap", domain, str(plist))])

    def test_the_installed_job_parses_its_own_arguments(self):
        plist = self.tmp / "job.plist"
        with mock.patch.object(self.s, "PLIST", plist), mock.patch.object(self.s.sys, "platform", "darwin"), \
                mock.patch.object(self.s, "PATH_ENV", str(self.claude.parent)), \
                mock.patch.object(self.s, "launchctl", lambda *a: mock.Mock(returncode=0, stderr="")):
            self.s.install(self.home, "11:30", None)
        args = plistlib.loads(plist.read_bytes())["ProgramArguments"][2:]
        with mock.patch.object(self.s, "run", return_value=0) as run:
            self.assertEqual(self.s.main(args), 0)
        run.assert_called_once_with(self.home.resolve(), None, "11:30")

    def test_install_refuses_unless_posting_is_auto(self):
        self.config({}, post="ask")
        with mock.patch.object(self.s.sys, "platform", "darwin"), \
                mock.patch.object(self.s, "PLIST", self.tmp / "job.plist"):
            with self.assertRaisesRegex(self.s.ScheduleError, "slack.post is ask; .* set to auto first"):
                self.s.install(self.home, None, str(self.claude))
        self.assertFalse((self.tmp / "job.plist").exists())

    def test_install_refuses_off_macos_a_bad_time_and_a_failed_load(self):
        with mock.patch.object(self.s.sys, "platform", "linux"):
            with self.assertRaisesRegex(self.s.ScheduleError, "macOS launchd"):
                self.s.install(self.home, None, str(self.claude))
        with mock.patch.object(self.s.sys, "platform", "darwin"), \
                mock.patch.object(self.s, "PLIST", self.tmp / "job.plist"):
            with self.assertRaisesRegex(self.s.ScheduleError, "HH:MM"):
                self.s.install(self.home, "25:00", str(self.claude))
            failed = mock.Mock(returncode=5, stderr="Bootstrap failed: 5: Input/output error")
            with mock.patch.object(self.s, "launchctl", lambda *a: failed):
                with self.assertRaisesRegex(self.s.ScheduleError, "bootstrap failed: Bootstrap failed: 5"):
                    self.s.install(self.home, None, str(self.claude))

    def test_uninstall_unloads_and_removes_the_job(self):
        plist = self.tmp / "job.plist"
        plist.write_text("x")
        calls = []
        with mock.patch.object(self.s, "PLIST", plist), \
                mock.patch.object(self.s, "launchctl", lambda *a: calls.append(a[0])):
            self.assertEqual(self.s.uninstall(), "Removed the daily schedule.")
            self.assertEqual(self.s.uninstall(), "No daily schedule was installed.")
        self.assertEqual(calls, ["bootout", "bootout"])
        self.assertFalse(plist.exists())


if __name__ == "__main__":
    unittest.main()
