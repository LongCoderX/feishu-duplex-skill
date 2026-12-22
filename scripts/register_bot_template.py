#!/usr/bin/env python3
"""飞书 bot 统一模板注册脚本（见 APP-TEMPLATE.md）。
权限=最小集、无私聊；register_app 一键预填，用户扫码拍板。
用法: python3 register_bot_template.py --name "小X Xxx" --desc "职能（免费模型驱动）" --env feishu-xxx
"""
import argparse, json, os, sys, time

sys.path.insert(0, os.path.expanduser("~/feishu-duplex/pylibs"))
from lark_oapi import register_app
import qrcode

# 统一权限：群@入口，无私聊（不开 im:message.p2p_msg:readonly）
SCOPES = [
    "im:message.group_at_msg:readonly",
    "im:message:send_as_bot",
    "im:message:readonly",
    "im:resource",
    "im:chat.members:read",
    "cardkit:card:write",
]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--desc", required=True)
    ap.add_argument("--env", required=True, help="env 文件名，如 feishu-hermes2")
    args = ap.parse_args()

    base = os.path.expanduser("~/feishu-duplex")
    env_file = os.path.expanduser(f"~/.config/{args.env}.env")
    link_file = os.path.join(base, f"register-link-{args.env}.json")

    def on_qr_code(info):
        url = info.get("url") if isinstance(info, dict) else getattr(info, "url", None)
        expire = info.get("expire_in") if isinstance(info, dict) else getattr(info, "expire_in", None)
        with open(link_file, "w") as f:
            json.dump({"url": url, "expire_in": expire, "ts": int(time.time())}, f, ensure_ascii=False)
        if url:
            qrcode.make(url).save(os.path.join(base, f"register-qr-{args.env}.png"))
        print("QR_READY", url, expire, flush=True)

    def on_status_change(info):
        status = info.get("status") if isinstance(info, dict) else getattr(info, "status", str(info))
        print("STATUS", status, flush=True)

    result = register_app(
        on_qr_code=on_qr_code,
        on_status_change=on_status_change,
        app_preset={"name": args.name, "desc": args.desc},
        addons={
            "preset": False,
            "scopes": {"tenant": SCOPES},
            "events": {"items": {"tenant": ["im.message.receive_v1"]}},
            "callbacks": {"items": ["card.action.trigger"]},
        },
        create_only=True,
    )

    if isinstance(result, dict):
        app_id = result.get("client_id") or result.get("app_id")
        secret = result.get("client_secret") or result.get("app_secret")
    else:
        app_id = getattr(result, "client_id", None) or getattr(result, "app_id", None)
        secret = getattr(result, "client_secret", None) or getattr(result, "app_secret", None)

    if app_id and secret:
        fd = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(f"FEISHU_APP_ID={app_id}\nFEISHU_APP_SECRET={secret}\n")
        os.chmod(env_file, 0o600)
        print("CREATED", app_id, flush=True)  # secret 永不打印
    else:
        print("NO_CREDENTIALS_IN_RESULT", flush=True)
        sys.exit(1)

if __name__ == "__main__":
    main()
