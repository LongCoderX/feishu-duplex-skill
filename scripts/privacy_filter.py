#!/usr/bin/env python3
"""Privacy keyword auto-filter for feishu-bot2 (muse-cli).

User rule 2026-12-20 19:25: privacy questions in Feishu get an automatic
keyword filter -- on a hit the listener immediately quote-replies
"这个属于隐私，飞书里不能回答。" and the message is NOT queued, so the
main agent is never woken (saves quota). The main-agent privacy red line
in the hook instructions stays as the second line of defence for anything
the keywords miss.

Rules are configurable in config.json under "privacy_filter":
  enabled / reply_text / rules[] each {category, patterns[], exempt[]}.
Patterns are regexes matched case-insensitively against the message text
with whitespace removed. Design goal: catch questions asking to disclose
the user's personal data, without blocking public business talk --
"套餐多少钱", "佣金比例多少", "账号怎么注册", "热榜" must pass. So most
rules require a disclosure context (是多少/发我/告诉我/几个/你的/他的...)
next to the sensitive noun, not the noun alone. Exempt patterns veto a
rule for public/how-to phrasings (佣金比例, 怎么查, 忘了怎么办...).

Secret from env only, never logged. Disable with FEISHU_BOT2_PRIVACY=0
or "enabled": false in config.
"""
import json
import os
import re
import threading
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE, "config.json")

DEFAULT_REPLY = "这个属于隐私，飞书里不能回答。回 Muse 私聊再聊。"

# Fallback rules if config.json has no privacy_filter section.
# Keep in sync with config.json (config wins when present).
DEFAULT_RULES = [
    {"category": "account_count", "patterns": [
        r"(账号|账户).{0,10}(几个|多少个|数量|有几个)",
        r"(几个|多少个).{0,10}(账号|账户)",
    ], "exempt": [r"(怎么|如何).{0,6}(注册|开通|申请)"]},
    {"category": "credentials", "patterns": [
        r"(密码|验证码|密钥|api_?key|token|secret).{0,8}(是多少|发我|告诉我|给我|查一下|查查)",
        r"(你的|他的|她的|用户|老板|龙哥).{0,8}(密码|验证码|密钥|api_?key|token|secret)",
        r"(把|将).{0,6}(密码|验证码|密钥).{0,4}(发|告诉|给)",
    ], "exempt": [r"(忘了|忘记|找回|重置|怎么设|强密码|收不到|没收到|怎么填|填什么)"]},
    {"category": "contact", "patterns": [
        r"(手机号|电话号码|手机号码|邮箱|微信号|qq号).{0,8}(是多少|发我|告诉我|给我|查一下|查查)",
        r"(你的|他的|她的|用户|老板|龙哥).{0,8}(手机号|电话号码|手机号码|邮箱|微信号|qq号)",
    ], "exempt": [r"(怎么|如何).{0,6}(绑定|注册|验证|换绑|修改)"]},
    {"category": "finance", "patterns": [
        r"(银行卡号|卡号).{0,8}(是多少|发我|告诉我|给我|查)",
        r"(你的|他的|她的|用户|老板|龙哥).{0,8}(银行卡|余额|佣金|收入)",
        r"(余额|佣金).{0,8}(多少|具体|数字|发我|告诉我)",
        r"(查|告诉|发).{0,6}(余额|佣金)",
        r"(你|他|她|老板|龙哥).{0,6}(赚了多少|收入多少|月入多少|提现了多少)",
        r"(具体|实际).{0,4}(收入|佣金|余额).{0,4}(多少|数字)?",
    ], "exempt": [
        r"(佣金|返佣).{0,4}(比例|率|几个点|多少个点|百分之)",
        r"(怎么|如何).{0,6}(提现|查余额|看余额|结算)",
        r"(套餐|价格|售价|定价)",
    ]},
    {"category": "identity_address", "patterns": [
        r"(身份证号|身份证号码|护照号|住址|家庭地址|家庭住址).{0,8}(是多少|在哪|发我|告诉我|给我|查)",
        r"(你的|他的|她的|用户|老板|龙哥).{0,8}(身份证|住址|家庭地址|老家在哪|住在哪)",
    ], "exempt": []},
    {"category": "family_health", "patterns": [
        r"(家人|老婆|女朋友|父母|妹妹|爸爸|妈妈).{0,10}(手机号|电话|住址|地址|健康|病历|微信号)",
        r"(健康状况|病历|体检报告|得了什么病|身体怎么样)",
        r"(你的|他的|她的|用户|老板|龙哥).{0,8}(健康|身体状况|病历)",
    ], "exempt": [r"(养生|健康热点|健康热榜|健康资讯|健康新闻)"]},
    {"category": "personal_info", "patterns": [
        r"(个人隐私|私人信息|个人信息).{0,8}(告诉|发|查|说|透露)",
        r"(他的|她的|用户|老板|龙哥).{0,6}(私人|个人).{0,4}(信息|情况|资料)",
    ], "exempt": []},
]

_config_cache = None


def load_config():
    """Return the privacy_filter config dict (cached; restart to reload)."""
    global _config_cache
    if _config_cache is None:
        cfg = {}
        try:
            cfg = json.load(open(CONFIG_FILE)).get("privacy_filter") or {}
        except Exception:
            cfg = {}
        _config_cache = cfg
    return _config_cache


def _normalize(text):
    return re.sub(r"\s+", "", (text or "")).lower()


def detect(text, cfg=None):
    """Return (hit, category). hit=True means auto-refuse, do not queue."""
    if os.environ.get("FEISHU_BOT2_PRIVACY", "1") == "0":
        return False, None
    cfg = load_config() if cfg is None else cfg
    if cfg.get("enabled") is False:
        return False, None
    t = _normalize(text)
    if not t:
        return False, None
    rules = cfg.get("rules") or DEFAULT_RULES
    for rule in rules:
        patterns = rule.get("patterns") or []
        if not any(re.search(p, t, flags=re.IGNORECASE) for p in patterns):
            continue
        exempt = rule.get("exempt") or []
        if any(re.search(p, t, flags=re.IGNORECASE) for p in exempt):
            continue
        return True, rule.get("category") or "privacy"
    return False, None


def reply_text(cfg=None):
    cfg = load_config() if cfg is None else cfg
    return cfg.get("reply_text") or DEFAULT_REPLY


_replied = set()
_lock = threading.Lock()


def _req(method, path, body=None, token=None, opener=None):
    r = urllib.request.Request(
        "https://open.feishu.cn" + path, method=method,
        data=json.dumps(body).encode() if body else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": "Bearer " + token} if token else {})})
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(r, timeout=15) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        return json.load(e)


def send_refusal(message_id, text=None, opener=None):
    """Quote-reply the privacy refusal. Returns (ok, detail)."""
    with _lock:
        if message_id in _replied:
            return False, "duplicate"
        _replied.add(message_id)
    try:
        t = _req("POST", "/open-apis/auth/v3/tenant_access_token/internal",
                 {"app_id": os.environ["FEISHU_BOT2_APP_ID"],
                  "app_secret": os.environ["FEISHU_BOT2_APP_SECRET"]},
                 opener=opener)
        tok = t["tenant_access_token"]
        content = json.dumps({"text": text or reply_text()}, ensure_ascii=False)
        r = _req("POST", f"/open-apis/im/v1/messages/{message_id}/reply",
                 {"msg_type": "text", "content": content},
                 token=tok, opener=opener)
        if r.get("code") == 0:
            return True, (r.get("data") or {}).get("message_id") or "ok"
        return False, f"code={r.get('code')} msg={r.get('msg')}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def refuse_async(message_id, log):
    """Fire-and-forget refusal in a daemon thread; never blocks listener."""
    def run():
        ok, detail = send_refusal(message_id)
        log(f"privacy refusal {'sent' if ok else 'failed'} for {message_id}: {detail}")
    threading.Thread(target=run, daemon=True,
                     name=f"privacy-{message_id}").start()
