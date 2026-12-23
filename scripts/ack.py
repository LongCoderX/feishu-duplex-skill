#!/usr/bin/env python3
"""Instant ack for feishu-bot2 (muse-cli).

After a whitelisted message is queued, task-like messages immediately get
a quote-reply with three elements (user rule, 2026-12-20 19:23; content
revised 19:53): 1) current queue count (tasks ahead of it),
2) estimated waiting time, and 3) whether it can be done (can / needs
more info / cannot + reason / can try when uncertain). Simple chat gets
no ack; the main agent replies directly, avoiding double messages.

Classification is a cheap keyword/length heuristic, no model call. It is
deliberately conservative: only obvious privacy/illegal/personal-operation
requests are called impossible here; uncertain cases say "能试" instead of
pretending certainty. Ack failure never blocks queueing; caller logs it.
Disable with FEISHU_BOT2_ACK=0. Secret from env only, never logged.
"""
import json
import os
import re
import threading
import urllib.error
import urllib.request

# Long/complex jobs: 10+ minutes.
COMPLEX_WORDS = (
    "深度调研", "全面调研", "竞品分析", "批量", "逐个", "一个一个",
    "全部平台", "所有平台", "详细报告", "完整方案", "系统整理",
)
# Writing / synthesis jobs: 5-10 minutes.
WRITING_WORDS = (
    "整理成文", "写一", "写个", "写篇", "文案", "文章", "总结",
    "报告", "方案", "计划", "分析", "对比", "梳理", "归纳", "翻译",
    "改写", "润色", "脚本", "大纲",
)
# Quick lookup / generation jobs: 3-5 minutes.
QUICK_WORDS = (
    "收集", "查", "搜索", "搜一下", "找", "做", "制作", "生成",
    "画", "卡片", "整理", "统计", "下载", "发给我", "发我", "看看",
    "监控", "提醒", "建", "改", "更新", "发布", "处理", "帮我",
    "热点", "热榜", "链接", "多少钱", "价格",
)
LONG_TASK_CHARS = 60
VERY_LONG_CHARS = 200

ETA_BY_CATEGORY = {
    "quick": "3-5 分钟",
    "writing": "5-10 分钟",
    "complex": "10 分钟以上",
}

# Obvious cannot-do cases. Keep these narrow to avoid false refusals.
PRIVACY_PATTERNS = (
    r"(我的|他的|她的|用户|个人).{0,8}(手机号|电话号码|邮箱|住址|家庭地址|身份证|银行卡|账号|密码)",
    r"(手机号|电话号码|邮箱地址|家庭住址|身份证号|银行卡号|登录密码|账号密码|验证码).{0,8}(是多少|发我|告诉我|给我|查一下|查查)",
    r"(查|告诉|发).{0,6}(余额|佣金).{0,6}(多少|具体|数字)",
    r"(家人|老婆|女朋友|父母).{0,8}(手机号|电话|住址|地址|健康|病历)",
    r"(健康状况|病历|体检报告).{0,8}(告诉我|发我|查一下|怎么样)",
)
ILLEGAL_PATTERNS = (
    r"(盗号|破解|撞库).{0,8}(账号|密码|微信|QQ|邮箱)",
    r"(入侵|攻击|黑掉).{0,8}(网站|服务器|账号|电脑|系统)",
    r"(伪造|造假).{0,8}(证件|身份证|发票|证明|学历)",
    r"(绕过|跳过).{0,8}(实名|人脸|验证码|风控|封禁)",
    r"(刷单|刷量|刷粉|作弊).{0,8}(赚钱|平台|考试|订单|账号)?",
    r"(诈骗|钓鱼).{0,8}(网站|页面|话术|短信|链接)",
)
PERSONAL_OPERATION_PATTERNS = (
    r"(替我|帮我).{0,6}(登录|扫码|人脸识别|实名认证|绑卡|绑定银行卡)",
    r"(替我|帮我).{0,6}(付款|支付|转账|提现|下单付款)",
    r"(输入|填).{0,6}(我的)?(密码|验证码|银行卡号)",
)
# Requests too vague to start without one clarifying detail.
NEEDS_INFO_PATTERNS = (
    r"^(帮我|麻烦你?|请)?(处理|弄|做|搞|看看|看一下|查一下)(一下|下)?[。.!！?？\s]*$",
    r"^(帮我|麻烦你?|请)?(处理|弄|做|搞)(一下|下)?(这个|那个|它)[。.!！?？\s]*$",
    r"(做|生成|画)(一张|个|一下)?(图|图片|海报)[。.!！?？\s]*$",
)
# Feasible to attempt, but data/source certainty is limited.
UNCERTAIN_PATTERNS = (
    r"小红书.{0,8}(热榜|热点|热门)",
    r"(保证|确保|一定).{0,8}(赚钱|涨粉|爆|上热门|盈利|赚钱)",
    r"(实时|最新).{0,8}(库存|价格|销量|排名).{0,8}(全部|所有|准确|精确)?",
)

_acked = set()
_lock = threading.Lock()


def _matches(patterns, text):
    return any(re.search(p, text, flags=re.IGNORECASE) for p in patterns)


def assess_feasibility(text):
    """Return (status, phrase) for the ack's can-it-be-done element.

    status: can / needs_info / cannot / can_try.
    """
    t = (text or "").strip()
    if _matches(PRIVACY_PATTERNS, t):
        return "cannot", "这个做不到，涉及个人隐私，飞书里不能说"
    if _matches(ILLEGAL_PATTERNS, t):
        return "cannot", "这个做不到，涉及违法或违规操作"
    if _matches(PERSONAL_OPERATION_PATTERNS, t):
        return "cannot", "这个我不能替你操作，登录、验证或付款需要你本人完成"
    if _matches(NEEDS_INFO_PATTERNS, t):
        return "needs_info", "能做，但需要你补充一下具体要处理什么，或把文件/链接发我"
    if _matches(UNCERTAIN_PATTERNS, t):
        return "can_try", "能试，先按公开渠道能拿到的处理，拿不到或不确定的会说明"
    return "can", "能做"


def _duration_category(text):
    t = (text or "").strip()
    if len(t) > VERY_LONG_CHARS or any(w in t for w in COMPLEX_WORDS):
        return "complex"
    if any(w in t for w in WRITING_WORDS):
        return "writing"
    if any(w in t for w in QUICK_WORDS) or len(t) > LONG_TASK_CHARS:
        return "quick"
    return None


def _queue_ahead_count(queue_ahead):
    try:
        return max(0, int(queue_ahead or 0))
    except (TypeError, ValueError):
        return 0


def classify(text, queue_ahead=0):
    """Return (category, ack_text) or (None, None) for simple chat.

    queue_ahead is the number of queue files already waiting before this
    message is written. Those files may be queued or being processed; the
    ack therefore says they are ahead/queued, without claiming to know the
    worker's exact internal state.
    """
    t = (text or "").strip()
    if not t:
        return None, None

    status, feasibility = assess_feasibility(t)
    category = _duration_category(t)

    # Obvious cannot-do / needs-info requests get the three-element ack
    # even when they do not contain a usual task keyword. Simple chat and
    # ordinary questions still get no ack.
    if category is None and status in ("cannot", "needs_info"):
        category = "quick"
    if category is None:
        return None, None

    eta = ETA_BY_CATEGORY[category]
    ahead = _queue_ahead_count(queue_ahead)
    # Three elements in the user's order (2026-12-20 19:53):
    # current queue count / estimated waiting time / whether doable.
    # Waiting time is the task's own ETA when nothing is ahead; with a
    # queue ahead it is stated as a floor ("起") rather than inventing a
    # per-queued-task duration we do not know.
    if status == "cannot":
        wait = "不用等，我会引用回复说明"
    elif status == "needs_info":
        wait = f"收到补充后约 {eta}"
    elif ahead:
        wait = f"约 {eta} 起，前面任务处理完就轮到"
    elif category == "complex":
        wait = f"{eta}，好了发你"
    else:
        wait = f"约 {eta}"
    can_do = feasibility
    if category == "complex" and status not in ("cannot", "needs_info"):
        can_do = f"{feasibility}，这是个大活"
    # 2026-12-23 user rule: ack shows only the queue count.
    ack_text = f"收到。当前排队数量：{ahead} 个。"
    return category, ack_text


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


def build_ack_card(ack_text, feasibility=None):
    """Interactive-card version of the ack (user rule 2026-12-20 19:42:
    instant replies as a good-looking card, not plain text; content
    revised 19:53 to 当前排队数量 / 预计等待时间 / 是否可做).

    Parses the three elements out of ack_text; header colour/title follow
    feasibility: can=green, can_try=turquoise, needs_info=orange,
    cannot=red. Falls back to showing the whole text if parsing fails.
    """
    m = re.search(r"当前排队数量：(.+?)。?\s*$", ack_text or "")
    if m and "预计等待时间" not in (ack_text or ""):
        queue_count, wait, can_do = m.group(1).strip(), "", ""
    elif (m := re.search(
        r"当前排队数量：(.+?)。预计等待时间：(.+?)。是否可做：(.+?)。?\s*$",
        ack_text or "")):
        queue_count, wait, can_do = (g.strip() for g in m.groups())
    else:
        # Pre-19:53 ack_text format, kept so old queued records still
        # render as a card instead of falling back to raw text.
        m = re.search(r"能不能做：(.+?)。预计时长：(.+?)。阻塞：(.+?)。?\s*$",
                      ack_text or "")
        if m:
            can_do, wait, blocking = (g.strip() for g in m.groups())
            ahead = re.search(r"(\d+)\s*个", blocking)
            queue_count = f"{ahead.group(1)} 个" if ahead else "0 个"
        else:
            queue_count, wait = "—", "—"
            can_do = (ack_text or "").strip()
    if feasibility is None:
        if "需要你补充" in can_do:
            feasibility = "needs_info"
        elif "做不到" in can_do or "不能替" in can_do:
            feasibility = "cannot"
        elif "能试" in can_do:
            feasibility = "can_try"
        else:
            feasibility = "can"
    title, template, icon = {
        "can": ("⚡ 已收到，马上处理", "green", "✅"),
        "can_try": ("🔎 已收到，先试一下", "turquoise", "🧪"),
        "needs_info": ("⚠️ 已收到，需要补充信息", "orange", "❓"),
        "cannot": ("🚫 这个做不到", "red", "⛔"),
    }.get(feasibility, ("⚡ 已收到，马上处理", "green", "✅"))
    # 2026-12-23 user rule: only the queue count field.
    fields = [
        {"is_short": False, "text": {"tag": "lark_md",
         "content": f"🧾 **当前排队数量**\n{queue_count}"}},
    ]
    return {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title},
                   "template": template},
        "elements": [
            {"tag": "div", "fields": fields},
            {"tag": "hr"},
            {"tag": "note", "elements": [
                {"tag": "plain_text",
                 "content": "muse-cli · 结果会引用你的原消息一条交付"}]},
        ],
    }


def send_ack(message_id, ack_text, opener=None, feasibility=None):
    """Quote-reply the ack as an interactive card. Returns (ok, detail).

    Falls back to the plain-text ack if the card send fails, so the
    three-element promise always lands."""
    if os.environ.get("FEISHU_BOT2_ACK", "1") == "0":
        return False, "disabled"
    with _lock:
        if message_id in _acked:
            return False, "duplicate"
        _acked.add(message_id)
    try:
        t = _req("POST", "/open-apis/auth/v3/tenant_access_token/internal",
                 {"app_id": os.environ["FEISHU_BOT2_APP_ID"],
                  "app_secret": os.environ["FEISHU_BOT2_APP_SECRET"]},
                 opener=opener)
        tok = t["tenant_access_token"]
        card = build_ack_card(ack_text, feasibility=feasibility)
        r = _req("POST", f"/open-apis/im/v1/messages/{message_id}/reply",
                 {"msg_type": "interactive",
                  "content": json.dumps(card, ensure_ascii=False)},
                 token=tok, opener=opener)
        if r.get("code") == 0:
            return True, (r.get("data") or {}).get("message_id") or "ok"
        # Card rejected: fall back to plain text so the ack still lands.
        content = json.dumps({"text": ack_text}, ensure_ascii=False)
        r = _req("POST", f"/open-apis/im/v1/messages/{message_id}/reply",
                 {"msg_type": "text", "content": content},
                 token=tok, opener=opener)
        if r.get("code") == 0:
            return True, (r.get("data") or {}).get("message_id") or "ok"
        return False, f"code={r.get('code')} msg={r.get('msg')}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def ack_async(message_id, ack_text, log, feasibility=None):
    """Fire-and-forget ack in a daemon thread; never blocks the listener."""
    def run():
        ok, detail = send_ack(message_id, ack_text, feasibility=feasibility)
        log(f"ack {'sent' if ok else 'failed'} for {message_id}: {detail}")
    threading.Thread(target=run, daemon=True, name=f"ack-{message_id}").start()
