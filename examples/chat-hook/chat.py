#!/usr/bin/env python3
"""Example ftask hook: tells a chat channel when you answered, approved, wrote or finished something on your board.

Works with an incoming webhook of Slack, Discord, or anything that takes {"text": "..."} (Mattermost, Google Chat).
Set-up: docs/EXTEND.md, "A message in your chat app". The webhook address is the only line in the file `chat-webhook` in
ftask's config folder. Keep it to yourself: whoever has it can post in your channel.

It sends the project, the title and what you did. It does not send your answer, your note or any text you approved.
"""
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

SAY = {"done": "Done", "cancelled": "Cancelled", "reopened": "Opened again", "answer": "Answered", "message": "New message on",
       "note": "New note on", "upload": "File added to"}         # a ticked step is left out: too many messages. Take out what you do not want.


def body(url, text):
    host = url.split("/")[2].lower()
    if host.endswith(("discord.com", "discordapp.com")):
        return {"content": text[:2000], "allowed_mentions": {"parse": []}}       # an @everyone in a title calls nobody
    if host.endswith(("slack.com", "slack-gov.com")):
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return {"text": text}


def main():
    event = json.load(sys.stdin)                                 # everything about the event; the parts used here are in the environment too
    if event["kind"] not in SAY:
        return 0
    where = Path(__file__).resolve().parent.parent / "chat-webhook"
    if not where.exists():
        print(f"no webhook address yet: put it in {where}")      # what a hook prints goes to hooks.log, beside the database
        return 1
    url = where.read_text(encoding="utf-8-sig").strip()
    if not url.startswith(("https://", "http://127.0.0.1:")):    # plain http only to a chat server on this computer
        print(f"the address in {where} has to start with https://")
        return 1
    if not url.isascii() or len(url.split()) != 1:
        print(f"the address in {where} has to be one line, without spaces")
        return 1
    text = f"{SAY[event['kind']]}: {os.environ['FTASK_TITLE']} ({os.environ['FTASK_PROJECT']})"
    # with a name of its own: Discord refuses the one Python sends by itself
    req = urllib.request.Request(url, json.dumps(body(url, text)).encode("utf-8"),
                                 {"Content-Type": "application/json", "User-Agent": "ftask-chat-hook/1"})
    try:
        urllib.request.urlopen(req, timeout=10).close()
    except urllib.error.HTTPError as e:                          # never print the address: it is a secret
        print(f"the chat app refused the message: HTTP {e.code}")
        return 1
    except Exception as e:                                       # only its kind: the text of some errors holds the address
        print(f"the chat app could not be reached: {type(e).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
