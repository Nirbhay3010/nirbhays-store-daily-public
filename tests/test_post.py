"""post.py against a fake Slack API on localhost."""
from __future__ import annotations

import datetime as dt
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

POST = Path(__file__).resolve().parents[1] / "skills" / "today" / "post.py"
TOKEN = "xoxp-FAKE-123"
PLAN = """# Plan 2026-12-10
## Message
*Plan for Thu 10 Dec* (about 7.5 h)
1. Ship the filters (ABC-1).
## Items
| ID | Hours | Kind | Status when planned |
"""


class FakeSlack(BaseHTTPRequestHandler):
    replies: dict = {}
    calls: list = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode())
        method = self.path.rsplit("/", 1)[-1]
        self.calls.append({"method": method, "auth": self.headers.get("Authorization"),
                           "type": self.headers.get("Content-Type"), "body": body})
        status, reply = self.replies.get(method, (200, {"ok": True}))
        time.sleep(reply.get("delay", 0))
        data = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data) + (100 if reply.get("truncate") else 0)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class PostTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeSlack)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeSlack.calls = []
        FakeSlack.replies = {"auth.test": (200, {"ok": True, "user": "tester", "team": "Acme", "user_id": "U0TESTER"}),
                             "chat.postMessage": (200, {"ok": True, "ts": "1765350000.000100"})}
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.home, ignore_errors=True))
        self.api = f"http://127.0.0.1:{self.server.server_port}/api"
        self.plan = self.home / "plans" / "2000-01-03.md"
        self.plan.parent.mkdir()
        self.plan.write_text(PLAN)
        self.config({"post": "auto", "channel_id": "C0STANDUP"})

    def config(self, slack):
        (self.home / "config.json").write_text(json.dumps({"slack": slack}))

    def store_token(self):
        (self.home / "secrets").mkdir(exist_ok=True)
        (self.home / "secrets" / "slack_token").write_text(TOKEN + "\n")

    def post(self, *args, stdin="", api=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DAILY_", "SLACK"))}
        env.update(DAILY_HOME=str(self.home), DAILY_SLACK_API=api or self.api)
        r = subprocess.run([sys.executable, str(POST), *args], input=stdin, capture_output=True, text=True,
                           env=env, timeout=30)
        self.assertNotIn(TOKEN, r.stdout + r.stderr)
        return r

    def send(self):
        return self.post("send", "--plan", str(self.plan))

    def test_send_posts_only_the_message_section_once_and_marks_the_plan(self):
        self.store_token()
        r = self.send()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "Posted the plan to C0STANDUP.")
        [call] = FakeSlack.calls
        self.assertEqual(call["method"], "chat.postMessage")
        self.assertEqual(call["auth"], f"Bearer {TOKEN}")
        self.assertEqual(call["type"], "application/json; charset=utf-8")
        self.assertEqual(call["body"], {"channel": "C0STANDUP", "unfurl_links": False,
                                        "text": "*Plan for Thu 10 Dec* (about 7.5 h)\n1. Ship the filters (ABC-1)."})
        self.assertRegex(self.plan.read_text(), r"\n## Posted\n\S+ to C0STANDUP \(ts 1765350000\.000100\)\n$")
        self.assertRegex((self.home / "state" / "posted" / "2000-01-03").read_text(), r"to C0STANDUP \(ts 1765350000")
        again = self.send()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("Already posted", again.stdout)
        self.assertEqual(len(FakeSlack.calls), 1)

    def test_a_slack_refusal_or_http_error_leaves_the_plan_unmarked(self):
        self.store_token()
        for reply, message in [((200, {"ok": False, "error": "channel_not_found"}),
                                "Slack chat.postMessage refused: channel_not_found"),
                               ((500, {"ok": False}), "Slack chat.postMessage failed with HTTP 500")]:
            FakeSlack.replies["chat.postMessage"] = reply
            r = self.send()
            self.assertEqual(r.returncode, 1)
            self.assertIn(message, r.stderr)
            self.assertNotIn("## Posted", self.plan.read_text())

    def test_a_cut_off_reply_is_a_short_error_and_leaves_the_plan_unmarked(self):
        self.store_token()
        FakeSlack.replies["chat.postMessage"] = (200, {"ok": True, "ts": "1", "truncate": True})
        r = self.send()
        self.assertEqual(r.returncode, 1)
        self.assertIn("Slack chat.postMessage failed (IncompleteRead)", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertNotIn("## Posted", self.plan.read_text())

    def test_only_post_pys_own_record_counts_as_posted(self):
        self.store_token()
        self.plan.write_text(PLAN + "\n## Posted\nwritten by hand, not posted\n")
        self.assertEqual(self.send().returncode, 0)
        self.assertEqual(len(FakeSlack.calls), 1, "a Posted line in the plan is not a post")
        self.plan.write_text(PLAN)
        self.assertIn("Already posted", self.send().stdout, "rewriting the plan doesn't undo the post")
        self.assertEqual(len(FakeSlack.calls), 1)

    def test_two_sends_at_once_post_once(self):
        self.store_token()
        FakeSlack.replies["chat.postMessage"] = (200, {"ok": True, "ts": "1", "delay": 1})
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DAILY_", "SLACK"))}
        env.update(DAILY_HOME=str(self.home), DAILY_SLACK_API=self.api)
        procs = [subprocess.Popen([sys.executable, str(POST), "send", "--plan", str(self.plan)], env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        outs = sorted(p.communicate(timeout=30)[0].strip() for p in procs)
        self.assertEqual(outs, ["Already posted: 2000-01-03.md", "Posted the plan to C0STANDUP."])
        self.assertEqual(len(FakeSlack.calls), 1)

    def test_a_mass_mention_is_never_posted(self):
        self.store_token()
        for mention in ("<!channel>", "<!here>", "<!everyone>", "<!subteam^S123>"):
            self.plan.write_text(PLAN.replace("Ship the filters", f"Ship {mention}"))
            r = self.send()
            self.assertEqual(r.returncode, 1)
            self.assertIn("mass mention", r.stderr)
        self.assertEqual(FakeSlack.calls, [])

    def test_a_message_holding_anything_token_shaped_is_never_posted(self):
        self.store_token()
        for leak in (TOKEN, "xoxb-123", "xapp-1-abc"):
            self.plan.write_text(PLAN.replace("Ship the filters", f"Ship {leak}"))
            r = self.send()
            self.assertEqual(r.returncode, 1)
            self.assertIn("looks like a Slack token; nothing was posted", r.stderr)
        self.assertEqual(FakeSlack.calls, [])

    def test_unreachable_slack_is_a_short_error(self):
        self.store_token()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        r = self.post("send", "--plan", str(self.plan), api=f"http://127.0.0.1:{port}/api")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Slack unreachable", r.stderr)
        self.assertNotIn("## Posted", self.plan.read_text())

    def test_send_needs_a_token_a_message_and_a_channel_id_before_calling_slack(self):
        r = self.send()
        self.assertEqual(r.returncode, 1)
        self.assertIn("no Slack token at", r.stderr)
        self.store_token()
        self.plan.write_text("# Plan 2026-12-10\n## Items\n")
        self.assertIn("no '## Message' section", self.send().stderr)
        self.plan.write_text(PLAN)
        for slack in [{"post": "auto", "channel_id": "#dev-standup"}, {"post": "auto"}, None]:
            self.config(slack)
            r = self.send()
            self.assertEqual(r.returncode, 1)
            self.assertIn("slack.channel_id", r.stderr)
        self.assertIn("no plan at", self.post("send", "--plan", str(self.home / "missing.md")).stderr)
        self.assertEqual(FakeSlack.calls, [])

    def test_send_defaults_to_todays_plan(self):
        self.store_token()
        self.plan.rename(self.home / "plans" / f"{dt.date.today().isoformat()}.md")
        r = self.post("send")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("## Posted", (self.home / "plans" / f"{dt.date.today().isoformat()}.md").read_text())

    def test_auth_checks_the_token_with_slack_and_saves_it_for_the_owner_only(self):
        r = self.post("auth", stdin=TOKEN + "\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "Saved. Posts go out as tester in Acme.")
        self.assertEqual([(c["method"], c["auth"]) for c in FakeSlack.calls], [("auth.test", f"Bearer {TOKEN}")])
        path = self.home / "secrets" / "slack_token"
        self.assertEqual(path.read_text(), TOKEN + "\n")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)

    def test_auth_saves_nothing_for_a_wrong_kind_of_token_or_one_slack_refuses(self):
        r = self.post("auth", stdin="xoxb-bot-token\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("starts with xoxp-. Nothing was saved.", r.stderr)
        self.assertEqual(FakeSlack.calls, [])
        FakeSlack.replies["auth.test"] = (200, {"ok": False, "error": "invalid_auth"})
        r = self.post("auth", stdin=TOKEN + "\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("refused: invalid_auth", r.stderr)
        self.assertFalse((self.home / "secrets" / "slack_token").exists())

    def test_test_posts_to_the_persons_own_dms(self):
        self.store_token()
        r = self.post("test")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c["method"] for c in FakeSlack.calls], ["auth.test", "chat.postMessage"])
        self.assertEqual(FakeSlack.calls[1]["body"]["channel"], "U0TESTER")
        self.assertIn("<#C0STANDUP>", FakeSlack.calls[1]["body"]["text"])
        self.assertIn("as tester", r.stdout)


if __name__ == "__main__":
    unittest.main()
