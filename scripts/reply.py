#!/usr/bin/env python3
"""Reply helper for feishu-bot2 (muse-cli). Used by the main agent.

Usage:
  reply.py reply <message_id> <text>   # reply quoting the original message
  reply.py send  <chat_id>    <text>   # plain message to a chat
  reply.py images-reply <message_id> <title|-> <img> [img...]  # ONE post message with many images
  reply.py images-send  <chat_id>    <title|-> <img> [img...]  # same, to a chat
  reply.py file-reply   <message_id> <path>  # reply quoting original, with one file attachment
  reply.py card-reply   <message_id> <card_json_file>  # reply quoting original, interactive card
  reply.py card-send    <chat_id>    <card_json_file>  # interactive card to a chat
  Each <img> may be "path|caption" to add a caption line under that image.
  Multiple images MUST go as one images-* message, never one message per image.
Prints the API result JSON (code/msg/message_id). Secret from env only.
"""
import json
import os
import sys
import urllib.request
import uuid


def load_env_file(path):
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


HOME = os.path.expanduser("~")
load_env_file(os.path.join(HOME, ".config", "proxy.env"))
load_env_file(os.path.join(HOME, ".config", "feishu-bot2.env"))


def req(method, path, body=None, token=None):
    r = urllib.request.Request(
        "https://open.feishu.cn" + path, method=method,
        data=json.dumps(body).encode() if body else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": "Bearer " + token} if token else {})})
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        return json.load(e)


def token():
    t = req("POST", "/open-apis/auth/v3/tenant_access_token/internal",
            {"app_id": os.environ["FEISHU_BOT2_APP_ID"],
             "app_secret": os.environ["FEISHU_BOT2_APP_SECRET"]})
    return t["tenant_access_token"]


def upload_image(tok, path):
    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        img = f.read()
    ext = path.rsplit(".", 1)[-1].lower()
    ctype = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
             "gif": "image/gif", "webp": "image/webp"}.get(ext, "image/png")
    raw = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image_type\"\r\n\r\nmessage\r\n"
           f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; "
           f"filename=\"{os.path.basename(path)}\"\r\nContent-Type: {ctype}\r\n\r\n").encode() \
        + img + f"\r\n--{boundary}--\r\n".encode()
    r = urllib.request.Request(
        "https://open.feishu.cn/open-apis/im/v1/images", method="POST", data=raw,
        headers={"Authorization": "Bearer " + tok,
                 "Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            up = json.load(resp)
    except urllib.error.HTTPError as e:
        up = json.load(e)
    if up.get("code") != 0:
        raise RuntimeError(f"upload {path} failed: {up.get('code')} {up.get('msg')}")
    return up["data"]["image_key"]


def build_post_content(title, items):
    """items: [(image_key, caption_or_None)] -> post msg content JSON string."""
    rows = []
    for key, caption in items:
        rows.append([{"tag": "img", "image_key": key}])
        if caption:
            rows.append([{"tag": "text", "text": caption}])
    post = {"zh_cn": {"title": "" if title == "-" else title, "content": rows}}
    return json.dumps(post, ensure_ascii=False)


def unescape(s):
    """Turn literal \\n / \\t passed on the command line into real newline/tab.

    Callers often pass 'line1\\nline2' from shell/JSON, which otherwise shows
    up in Feishu as visible '\\n' garble (reported 2026-12-20)."""
    if s is None:
        return s
    # Double-escaped \\n / \\t stay literal (mentioning the escape
    # itself must not turn into a real newline mid-sentence, 2026-12-20).
    s = s.replace("\\\\n", "\x00N\x00").replace("\\\\t", "\x00T\x00")
    s = s.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t")
    return s.replace("\x00N\x00", "\\n").replace("\x00T\x00", "\\t")


def send_images(mode, target, title, specs):
    title = unescape(title)
    tok = token()
    items = []
    for spec in specs:
        path, _, caption = spec.partition("|")
        items.append((upload_image(tok, path), unescape(caption) or None))
    content = build_post_content(title, items)
    if mode == "images-reply":
        r = req("POST", f"/open-apis/im/v1/messages/{target}/reply",
                {"msg_type": "post", "content": content}, token=tok)
    else:
        r = req("POST", "/open-apis/im/v1/messages?receive_id_type=chat_id",
                {"receive_id": target, "msg_type": "post", "content": content}, token=tok)
    print(json.dumps({"code": r.get("code"), "msg": r.get("msg"),
                      "message_id": (r.get("data") or {}).get("message_id"),
                      "images": len(items)}, ensure_ascii=False))
    return 0 if r.get("code") == 0 else 1


def upload_file(tok, path):
    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        data = f.read()
    name = os.path.basename(path)
    raw = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file_type\"\r\n\r\nstream\r\n"
           f"--{boundary}\r\nContent-Disposition: form-data; name=\"file_name\"\r\n\r\n{name}\r\n"
           f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
           f"filename=\"{name}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode() \
        + data + f"\r\n--{boundary}--\r\n".encode()
    r = urllib.request.Request(
        "https://open.feishu.cn/open-apis/im/v1/files", method="POST", data=raw,
        headers={"Authorization": "Bearer " + tok,
                 "Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            up = json.load(resp)
    except urllib.error.HTTPError as e:
        up = json.load(e)
    if up.get("code") != 0:
        raise RuntimeError(f"upload {path} failed: {up.get('code')} {up.get('msg')}")
    return up["data"]["file_key"]


def send_file_reply(target, path):
    tok = token()
    content = json.dumps({"file_key": upload_file(tok, path)}, ensure_ascii=False)
    r = req("POST", f"/open-apis/im/v1/messages/{target}/reply",
            {"msg_type": "file", "content": content}, token=tok)
    print(json.dumps({"code": r.get("code"), "msg": r.get("msg"),
                      "message_id": (r.get("data") or {}).get("message_id"),
                      "file": os.path.basename(path)}, ensure_ascii=False))
    return 0 if r.get("code") == 0 else 1


def send_card(mode, target, card_path):
    card = json.load(open(card_path, encoding="utf-8"))
    tok = token()
    content = json.dumps(card, ensure_ascii=False)
    if mode == "card-reply":
        r = req("POST", f"/open-apis/im/v1/messages/{target}/reply",
                {"msg_type": "interactive", "content": content}, token=tok)
    else:
        r = req("POST", "/open-apis/im/v1/messages?receive_id_type=chat_id",
                {"receive_id": target, "msg_type": "interactive",
                 "content": content}, token=tok)
    print(json.dumps({"code": r.get("code"), "msg": r.get("msg"),
                      "message_id": (r.get("data") or {}).get("message_id")},
                     ensure_ascii=False))
    return 0 if r.get("code") == 0 else 1


def main():
    if len(sys.argv) >= 2 and sys.argv[1] in ("card-reply", "card-send"):
        if len(sys.argv) < 4:
            print(__doc__)
            return 2
        return send_card(sys.argv[1], sys.argv[2], sys.argv[3])
    if len(sys.argv) >= 2 and sys.argv[1] == "file-reply":
        if len(sys.argv) < 4:
            print(__doc__)
            return 2
        return send_file_reply(sys.argv[2], sys.argv[3])
    if len(sys.argv) >= 2 and sys.argv[1] in ("images-reply", "images-send"):
        if len(sys.argv) < 5:
            print(__doc__)
            return 2
        return send_images(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:])
    if len(sys.argv) < 4 or sys.argv[1] not in ("reply", "send"):
        print(__doc__)
        return 2
    mode, target, text = sys.argv[1], sys.argv[2], unescape(" ".join(sys.argv[3:]))
    tok = token()
    content = json.dumps({"text": text}, ensure_ascii=False)
    if mode == "reply":
        r = req("POST", f"/open-apis/im/v1/messages/{target}/reply",
                {"msg_type": "text", "content": content}, token=tok)
    else:
        r = req("POST", "/open-apis/im/v1/messages?receive_id_type=chat_id",
                {"receive_id": target, "msg_type": "text", "content": content}, token=tok)
    print(json.dumps({"code": r.get("code"), "msg": r.get("msg"),
                      "message_id": (r.get("data") or {}).get("message_id")},
                     ensure_ascii=False))
    return 0 if r.get("code") == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
