#!/usr/bin/env python3
"""Quoted-message chain cache for feishu-bot2 (user request 2026-12-20 19:58).

Why: a quote can be a long chain, and several chains can share most of
their nodes. Re-fetching every node and re-feeding the full text to the
main agent each time burns quota. Messages are immutable, so:

- Each message is cached once by message_id under cache/messages/
  (atomic write, never expires). Later chains reusing the same node
  hit the cache instead of the Feishu API.
- fetch_chain() walks parent_id links (cycle-guarded, depth-capped)
  and returns the chain oldest -> newest.
- build_quoted_fields() caps what goes into the queue record (per
  message + total), so a long chain costs a bounded number of tokens;
  the full text stays in the local cache, addressable by message_id.
  A sha256 chain hash lets downstream dedupe identical chains.

Only whitelisted-sender traffic reaches this code via listener.py.
Cached files contain message text: keep the directory private (0700).
"""
import hashlib
import json
import os
import re
import time

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE, "cache", "messages")
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

MAX_DEPTH = 20            # parent hops per chain
PER_MESSAGE_CHARS = 800   # cap per node in the queue record
TOTAL_CHARS = 4000        # cap for the whole chain in the queue record


def _path(message_id):
    if not message_id or not _SAFE_ID.match(str(message_id)):
        return None
    return os.path.join(CACHE_DIR, f"{message_id}.json")


def load_cached(message_id):
    p = _path(message_id)
    if not p or not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            entry = json.load(f)
        return entry if entry.get("message_id") == message_id else None
    except Exception:
        return None


def store_cached(entry):
    """Persist one normalized message entry; no-op on unsafe id."""
    p = _path(entry.get("message_id"))
    if not p:
        return False
    os.makedirs(CACHE_DIR, exist_ok=True)
    try:
        os.chmod(os.path.dirname(CACHE_DIR), 0o700)
        os.chmod(CACHE_DIR, 0o700)
    except Exception:
        pass
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entry, f, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    return True


def remember(message_id, parent_id, root_id, msg_type, sender_open_id,
             sender_name, text):
    """Cache a message we already have (e.g. the incoming one), so a
    later quote of it needs no API call."""
    if load_cached(message_id):
        return False
    return store_cached({
        "message_id": message_id,
        "parent_id": parent_id,
        "root_id": root_id,
        "msg_type": msg_type,
        "sender_open_id": sender_open_id,
        "sender_name": sender_name,
        "text": text or "",
        "cached_at": int(time.time()),
        "source": "event",
    })


def _normalize(item, extract_text, names):
    content = (item.get("body") or {}).get("content") or ""
    sender_open = (item.get("sender") or {}).get("id")
    return {
        "message_id": item.get("message_id"),
        "parent_id": item.get("parent_id"),
        "root_id": item.get("root_id"),
        "msg_type": item.get("msg_type"),
        "sender_open_id": sender_open,
        "sender_name": (names or {}).get(sender_open),
        "text": extract_text(content, item.get("msg_type")),
        "cached_at": int(time.time()),
        "source": "api",
    }


def fetch_chain(start_parent_id, fetcher, extract_text, names=None,
                max_depth=MAX_DEPTH):
    """Walk parent links from start_parent_id upwards.

    fetcher(message_id) -> raw Feishu API item dict or None.
    Returns (chain_oldest_first, cache_hits, api_fetches).
    Stops on missing message, cycle, or depth cap.
    """
    chain, seen = [], set()
    hits = fetches = 0
    mid = start_parent_id
    while mid and mid not in seen and len(chain) < max_depth:
        seen.add(mid)
        entry = load_cached(mid)
        if entry is not None:
            hits += 1
        else:
            item = fetcher(mid)
            fetches += 1
            if not item:
                break
            entry = _normalize(item, extract_text, names)
            if not entry.get("message_id"):
                entry["message_id"] = mid
            store_cached(entry)
        chain.append(entry)
        mid = entry.get("parent_id")
    chain.reverse()
    return chain, hits, fetches


def build_quoted_fields(chain, cache_hits, api_fetches):
    """Queue-record fields for a chain + full text for privacy checks.

    Returns (fields, full_text). fields keeps back-compat quoted_*
    (immediate parent = last node) and adds quoted_chain_* capped so
    long chains cannot blow up the main agent's context.
    """
    if not chain:
        return {}, ""
    full_text = "\n".join(e.get("text") or "" for e in chain)
    chain_hash = hashlib.sha256(
        "\n".join(f"{e.get('message_id')}:{e.get('text') or ''}"
                  for e in chain).encode("utf-8")).hexdigest()[:16]

    lines, used, truncated = [], 0, False
    # Keep the newest nodes when over budget: they carry the intent.
    kept = []
    for e in reversed(chain):
        text = (e.get("text") or "").strip()
        if len(text) > PER_MESSAGE_CHARS:
            text = text[:PER_MESSAGE_CHARS] + "…[截断,全文在本地缓存]"
            truncated = True
        name = e.get("sender_name") or e.get("sender_open_id") or "?"
        line = f"{name}: {text}"
        if kept and used + len(line) > TOTAL_CHARS:
            truncated = True
            break
        kept.append(line)
        used += len(line)
    kept.reverse()
    if len(kept) < len(chain):
        lines.append(f"[引用链共{len(chain)}条,仅保留最近{len(kept)}条,"
                     f"其余在本地缓存 cache/messages/]")
    lines.extend(f"[{i + 1}] {line}" for i, line in enumerate(kept))

    parent = chain[-1]
    fields = {
        "quoted_message_type": parent.get("msg_type"),
        "quoted_text": (parent.get("text") or "")[:PER_MESSAGE_CHARS],
        "quoted_sender_open_id": parent.get("sender_open_id"),
        "quoted_sender_name": parent.get("sender_name"),
        "quoted_chain_count": len(chain),
        "quoted_chain_ids": [e.get("message_id") for e in chain],
        "quoted_chain_hash": chain_hash,
        "quoted_chain_text": "\n".join(lines),
        "quoted_chain_truncated": truncated or len(kept) < len(chain),
        "quoted_cache_hits": cache_hits,
        "quoted_api_fetches": api_fetches,
    }
    return fields, full_text
