#!/usr/bin/env python3
"""Offline-gap backfill for feishu-bot2 listener (2026-12-21).

VM replacement kills the systemd unit; messages sent while the listener
is down never arrive as long-connection events. On startup the listener
scans chat history (group + known p2p chats) since the previous
heartbeat and replays candidates through the normal on_message path,
so whitelist / privacy filter / dedupe / ack / queueing are identical
to live events. Dedupe is by message_id against queue/ and done/.

Standalone dry-run (no queueing):
  .venv/bin/python backfill.py --dry-run [hours]
"""
import json
import os
import sys
import time
from types import SimpleNamespace as NS

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = json.load(open(os.path.join(BASE, "config.json")))
BOT_OPEN_ID = CONFIG.get("bot_open_id", "")
WHITELIST_OPEN = {w["open_id"] for w in CONFIG.get("whitelist", []) if w.get("open_id")}
KNOWN_CHATS = os.path.join(BASE, "known-chats.json")
MAX_PAGES = 10
PAGE_SIZE = 50


def known_chat_ids():
    """Group chat from config + p2p chats recorded by the listener.

    im/v1/chats only lists groups, so DM chat_ids must be remembered
    from live events (listener writes known-chats.json)."""
    chats = []
    gid = CONFIG.get("group_chat_id")
    if gid:
        chats.append((gid, "group"))
    if os.path.exists(KNOWN_CHATS):
        try:
            for cid, meta in json.load(open(KNOWN_CHATS)).items():
                if cid != gid:
                    chats.append((cid, (meta or {}).get("chat_type", "p2p")))
        except Exception:
            pass
    return chats


def _mention_open_id(m):
    mid = m.get("id")
    if isinstance(mid, dict):
        return mid.get("open_id")
    return mid  # history API: id is the open_id string


def fetch_history(tok, chat_id, start_ts, end_ts):
    import reply
    items, page_token = [], None
    for _ in range(MAX_PAGES):
        path = (f"/open-apis/im/v1/messages?container_id_type=chat"
                f"&container_id={chat_id}&start_time={int(start_ts)}"
                f"&end_time={int(end_ts)}&sort_type=ByCreateTimeAsc"
                f"&page_size={PAGE_SIZE}")
        if page_token:
            path += f"&page_token={page_token}"
        r = reply.req("GET", path, token=tok)
        if r.get("code") != 0:
            raise RuntimeError(f"history api code={r.get('code')} msg={r.get('msg')}")
        data = r.get("data") or {}
        items.extend(data.get("items") or [])
        if not data.get("has_more"):
            break
        page_token = data.get("page_token")
    return items


def candidates(items, chat_type):
    """Pre-filter mirroring on_message gates (it re-checks everything)."""
    out = []
    for m in items:
        sender = m.get("sender") or {}
        if sender.get("sender_type") == "app":
            continue
        open_id = sender.get("id") if sender.get("id_type") == "open_id" else None
        if open_id not in WHITELIST_OPEN:
            continue
        if chat_type == "group" and not any(
                _mention_open_id(x) == BOT_OPEN_ID for x in (m.get("mentions") or [])):
            continue
        mid = m.get("message_id")
        if not mid:
            continue
        if os.path.exists(os.path.join(BASE, "queue", f"{mid}.json")) or \
           os.path.exists(os.path.join(BASE, "done", f"{mid}.json")):
            continue
        out.append(m)
    return out


def to_event(m, chat_id, chat_type):
    sender = m.get("sender") or {}
    mentions = [NS(id=NS(open_id=_mention_open_id(x)), key=x.get("key"))
                for x in (m.get("mentions") or [])]
    return NS(event=NS(
        sender=NS(sender_id=NS(open_id=sender.get("id"), union_id=None),
                  sender_type=sender.get("sender_type")),
        message=NS(message_id=m.get("message_id"), chat_id=chat_id,
                   chat_type=chat_type, message_type=m.get("msg_type"),
                   content=(m.get("body") or {}).get("content"),
                   mentions=mentions, parent_id=m.get("parent_id"),
                   root_id=m.get("root_id"))))


def scan(on_message, log, start_ts, end_ts=None):
    """Replay gap candidates through on_message. Returns queued count
    (candidates handed over; on_message may still privacy-refuse)."""
    import reply
    end_ts = end_ts or time.time()
    tok = reply.token()
    total = 0
    for chat_id, chat_type in known_chat_ids():
        try:
            items = fetch_history(tok, chat_id, start_ts, end_ts)
        except Exception as e:
            log(f"backfill {chat_type} {chat_id} error: {type(e).__name__}: {e}")
            continue
        cands = candidates(items, chat_type)
        if cands:
            log(f"backfill {chat_type}: {len(items)} msgs in window, "
                f"{len(cands)} candidate(s) to replay")
        for m in cands:
            create_ms = int(m.get("create_time") or 0) or None
            on_message(to_event(m, chat_id, chat_type),
                       backfilled=True, create_time_ms=create_ms)
            total += 1
    return total


if __name__ == "__main__":
    dry = "--dry-run" in sys.argv
    hours = 2.0
    for a in sys.argv[1:]:
        try:
            hours = float(a)
        except ValueError:
            pass
    if not dry:
        print("standalone mode is dry-run only; live backfill runs in listener")
        sys.exit(2)
    import reply
    tok = reply.token()
    end = time.time()
    for chat_id, chat_type in known_chat_ids():
        items = fetch_history(tok, chat_id, end - hours * 3600, end)
        cands = candidates(items, chat_type)
        print(f"{chat_type} {chat_id}: {len(items)} msgs/{hours}h, "
              f"{len(cands)} candidate(s) not in queue/done")
        for m in cands:
            print("  ", m.get("message_id"), m.get("create_time"))
