#!/usr/bin/env python3
"""Post the day's plan to Slack as the person, with a user token kept in a file only they can read.

  post.py auth    store the token (hidden prompt; run it in a normal terminal)
  post.py test    post a test message to your own Slack DMs
  post.py send    post today's saved plan (or --plan FILE) to slack.channel_id, once per day
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import getpass
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

TOKEN_LIKE = re.compile(r"xox[a-z]-|xapp-")


class PostError(Exception):
    """A failure whose message is safe to print: it never holds the token."""


def api() -> str:
    return os.environ.get("DAILY_SLACK_API", "https://slack.com/api")


def token_path(home: Path) -> Path:
    return home / "secrets" / "slack_token"


def posted_record(home: Path, plan: Path) -> Path:
    """Where post.py records that a plan went out: outside plans/, so editing a plan can neither fake nor undo it."""
    return home / "state" / "posted" / plan.name.split(".")[0]


def read_token(home: Path) -> str:
    try:
        token = token_path(home).read_text().strip()
    except OSError:
        token = ""
    if not token:
        raise PostError(f"no Slack token at {token_path(home)}. "
                        f"Run `python3 {Path(__file__).resolve()} auth` in a normal terminal.")
    return token


def write_secret(path: Path, value: str) -> None:
    """Write value to a file only the person can read, in a folder only they can open."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value + "\n")
    os.chmod(path, 0o600)


def call(method: str, token: str, body: dict) -> dict:
    request = urllib.request.Request(
        f"{api()}/{method}", data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read().decode())
    except urllib.error.HTTPError as e:
        e.close()
        raise PostError(f"Slack {method} failed with HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise PostError(f"Slack unreachable ({e.reason})") from None
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise PostError(f"Slack {method} failed ({type(e).__name__})") from None
    if not data.get("ok"):
        raise PostError(f"Slack {method} refused: {data.get('error', 'no reason given')}")
    return data


def channel(home: Path) -> str:
    path = home / "config.json"
    try:
        slack = json.loads(path.read_text()).get("slack") or {}
    except (OSError, ValueError, AttributeError):
        raise PostError(f"cannot read {path}") from None
    ch = slack.get("channel_id") if isinstance(slack, dict) else None
    if not isinstance(ch, str) or not re.fullmatch(r"[CG][A-Z0-9]{6,}", ch):
        raise PostError(f"slack.channel_id in {path} must be a channel ID such as C0123ABCD")
    return ch


def message(plan_text: str) -> str:
    m = re.search(r"^## Message\n(.*?)(?=^## |\Z)", plan_text, re.S | re.M)
    text = m.group(1).strip() if m else ""
    if not text:
        raise PostError("the plan has no '## Message' section to post")
    return text


def send(home: Path, plan: Path) -> str:
    home.mkdir(parents=True, exist_ok=True)
    # One send at a time, so two runs can't both see the plan unposted.
    with open(home / "post.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record = posted_record(home, plan)
        if record.exists():
            return f"Already posted: {plan.name}"
        try:
            text = plan.read_text()
        except OSError:
            raise PostError(f"no plan at {plan}") from None
        body, ch, token = message(text), channel(home), read_token(home)
        if TOKEN_LIKE.search(body):
            raise PostError("the message holds something that looks like a Slack token; nothing was posted")
        if "<!" in body:
            raise PostError("the message holds a Slack mass mention such as <!channel>; nothing was posted")
        ts = call("chat.postMessage", token, {"channel": ch, "text": body, "unfurl_links": False})["ts"]
        line = f"{dt.datetime.now().isoformat(timespec='seconds')} to {ch} (ts {ts})"
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(line + "\n")
        with plan.open("a") as f:
            f.write(f"\n## Posted\n{line}\n")
    return f"Posted the plan to {ch}."


def test(home: Path) -> str:
    token = read_token(home)
    me = call("auth.test", token, {})
    call("chat.postMessage", token, {"channel": me["user_id"],
                                     "text": "Test post from the daily plugin. Plans go to <#" + channel(home) + ">."})
    return f"Posted a test message to your own DMs as {me.get('user', '?')}."


def auth(home: Path) -> str:
    token = (getpass.getpass("Slack user token (xoxp-..., input hidden): ") if sys.stdin.isatty()
             else sys.stdin.readline()).strip()
    if not token.startswith("xoxp-"):
        raise PostError("that isn't a Slack user token; it starts with xoxp-. Nothing was saved.")
    me = call("auth.test", token, {})
    write_secret(token_path(home), token)
    return f"Saved. Posts go out as {me.get('user', '?')} in {me.get('team', '?')}."


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description="Post the daily plan to Slack.")
    ap.add_argument("--home", help="daily home folder (default: $DAILY_HOME or ~/.config/daily)")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("auth", help="store the Slack user token (hidden prompt)")
    sub.add_parser("test", help="post a test message to your own DMs")
    send_p = sub.add_parser("send", help="post today's plan once")
    send_p.add_argument("--plan", help="plan file (default: today's plan)")
    args = ap.parse_args(argv)
    home = Path(args.home or os.environ.get("DAILY_HOME") or "~/.config/daily").expanduser()
    try:
        if args.command == "auth":
            print(auth(home))
        elif args.command == "test":
            print(test(home))
        else:
            plan = Path(args.plan) if args.plan else home / "plans" / f"{dt.date.today().isoformat()}.md"
            print(send(home, plan))
    except PostError as e:
        print(f"daily: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
