---
name: feishu-duplex
description: 给 AI Agent 搭建飞书全双工机器人系统：群里 @ 触发、长连接收事件、白名单+隐私过滤、ack 三要素确认、落盘消息队列、引用一条交付；含应用统一模板（最小权限、无私聊）、Hermes 轻量部署（可选）、一键恢复与巡检。适用于 Muse / Hermes / 任意能跑 Python 的 agent 宿主。
---

# 飞书全双工机器人系统搭建 Skill

> 本文档脱敏版：所有 app_id / secret / key / 群 ID / 个人信息均为占位符
> （`<YOUR_APP_ID>`、`<YOUR_CHAT_ID>` 等），照着替换成你自己的即可。
> 实测环境：飞书开放平台 + lark-oapi（Python SDK）+ systemd + 一台常驻 Linux。
> 当前版本：2026.12.20.3（2026-12-20 四台扩容后更新）；变更记录见 `CHANGELOG.md`。

## 0. 这套系统解决什么问题

让 AI Agent 在飞书群里像真人同事一样被 @ 派活，并且：

- **秒回确认**：任务类消息先回 ack 卡片（排队数 / 预计时长 / 能不能做），不等模型思考；
- **不丢消息**：落盘队列，一条一文件，重启/换机不丢，message_id 去重防重复回复；
- **隐私隔离**：白名单外的人触发不了；隐私关键词在入队前自动拒答，不唤醒 agent；
- **一条交付**：结果引用原命令、合并成一条消息（多图一条 post），不刷屏、不串人；
- **可恢复**：一键恢复脚本 + 巡检 watchdog，换电脑/VM 置换后一条命令拉起；
- **可扩容**：统一应用模板批量建 bot（最小权限、无私聊），主 bot 忙不过来可派活给子 bot。

## 1. 架构总览

```
飞书群成员 @bot 发消息
        │
        ▼
飞书开放平台（应用：最小权限 + 事件 im.message.receive_v1）
        │  长连接 WebSocket（不暴露公网回调地址）
        ▼
listener.py（常驻进程，systemd 守护）
        ├─ 1. 忽略自己发的、非 @bot 的群消息
        ├─ 2. 白名单过滤（union_id 匹配）── 非白名单 → 记 pending，不入队
        ├─ 3. 隐私关键词过滤 ── 命中 → 立即引用回复拒答，不入队、不唤醒 agent
        ├─ 4. ack 三要素确认（任务类消息）── 引用回复卡片，秒回
        └─ 5. 落盘队列 queue/<message_id>.json（message_id 去重）
        │
        ▼
唤醒层（hook 轮询队列 / worker 串行取任务）
        │
        ▼
Agent 处理（主 agent 或 Hermes 子 bot）
        │
        ▼
reply.py 引用原命令、一条消息交付（文字+图片+链接合并，多图一条 post）
        │
        ▼
队列文件移入 done/ 归档（去重记录，重启不重处理）
```

设计要点：

- **事件只进自己的队列层**。如果宿主框架（如 Hermes）自带飞书网关，务必关掉，
  防止双长连接抢事件、重复回复。
- **listener 只做过滤+入队+ack**，不做业务；业务全在 agent 侧，listener 保持轻、稳。
- **队列是文件不是内存**：进程崩了、机器重启，消息还在；处理完移 `done/`。

## 1.5 前置检测：飞书 CLI（lark-cli）

动手前先检测官方 CLI 是否已装、是否已登录、登录的是哪个租户。
双工系统本体（listener/队列）只靠 lark-oapi SDK + bot 凭据就能跑；
但知识库/文档/多维表格同步、查群成员、日报落表等「用户身份」操作
走 lark-cli，没装或没登录这些功能会静默跳过——先自检，别等出问题再查。

### 1.5.1 检测是否已装

```bash
which lark-cli          # 无输出 = 未装
lark-cli --version      # 例：lark-cli version 1.0.x
```

未装则装官方 npm 包（需 Node 环境）：

```bash
npm install -g @larksuite/cli
```

代理注意：部分环境出站必须走代理，npm 与 lark-cli 都要带上
（`HTTPS_PROXY`/`HTTP_PROXY` 环境变量，例：`source ~/.config/proxy.env`）；
装不上/连不上先查代理，别反复重试。换机/VM 置换后全局 npm 包会丢，
把「缺才装」写进一键恢复脚本（见 §5），巡检自动补装。

### 1.5.2 检测登录状态与租户

```bash
lark-cli auth status            # JSON：identities.bot/user 的 status
lark-cli auth list              # 列出已登录用户
lark-cli --profile <name> auth status   # 指定 profile 查
```

判读：`identities.user.status = "ready"` 为已登录可用；
`"needs_refresh"` 表示 access token 过期、下次调用自动用 refresh token 续，
仍可用；无 user 身份或报错 = 未登录/refresh 已过期，需重新登录（§1.5.3）。
输出里含 open_id 等个人信息，不要贴到群里/日志里。

**租户必须与 bot 同租户（大坑）**：飞书知识库/文档/多维表格按租户隔离。
若 lark-cli 登录的是无公司个人账号、bot 在公司租户，用 CLI 建的知识库
bot 和群成员都看不到，链接发群里也打不开。规则：

- 建知识库/文档前，先确认当前 profile 登录的是 **bot 所在租户**的账号；
- 多租户用 `--profile` 区分（例：`--profile bot2` 固定公司账号），
  脚本里写死 profile，别依赖默认 profile；
- 知识库空间创建只接受 user_access_token（用户身份），bot 身份建不了，
  这一步必须有同租户用户登录态；
- 踩坑案例（脱敏）：日报/热榜知识库先建在无公司个人租户，群里链接全打不开，
  全部在公司租户重建、旧空间标注作废保留。预防成本远低于迁移成本。

### 1.5.3 未登录：device OAuth 登录流程

```bash
# 交互式：命令阻塞等待浏览器授权（人扫码/确认）
lark-cli auth login --recommend

# Agent 场景（推荐）：先拿授权链接发给人，确认后再完成
lark-cli auth login --no-wait --json --domain wiki,docs,base,im
# → 把返回的 verification URL（或 lark-cli auth qrcode 生成的二维码）发给人
# → 人用目标租户账号扫码确认后：
lark-cli auth login --device-code <DEVICE_CODE>
```

要点：

- 授权链接有时效（分钟级），过期就重新生成，别让人反复点旧链接；
- 扫码时确认登录的是**目标租户**账号（公司账号 vs 个人账号看清再点）；
- `--domain`/`--scope` 按需收窄权限，别无脑全开；
- refresh token 有有效期（实测约 7 天量级，`auth status` 里
  `refreshExpiresAt` 可查）：到期前设提醒重新登录，
  过期后知识库同步会停（双工收发消息不受影响）；
- 登录态在 `~/.lark-cli/config.json`（含 secret 与 token，权限 600，
  永不打印/外传）；备份恢复同 §5 口径，恢复后仍要验 `auth status`。

### 1.5.4 一键自检脚本片段

包内 `scripts/check-lark-cli.sh`，输出 CLI 在否/版本/登录态/租户提示：

```bash
bash scripts/check-lark-cli.sh            # 默认 profile
bash scripts/check-lark-cli.sh <profile>  # 指定 profile
```

把它接进恢复脚本与巡检：未装自动装、未登录只报警提示人扫码
（登录必须人拍板，脚本不代替），健康时静默。

## 2. 飞书应用创建（统一模板）

### 2.1 权限最小集（tenant 身份）

| 权限 | 用途 |
|---|---|
| `im:message.group_at_msg:readonly` | 收群里 @ 它的消息（唯一入口） |
| `im:message:send_as_bot` | 以 bot 身份发/回复（ack、交付） |
| `im:message:readonly` | 读消息详情（引用回复/附件） |
| `im:resource` | 上传图片、多图一条交付、下载附件 |
| `im:chat.members:read` | 查群成员做白名单 |
| `cardkit:card:write`（可选） | 卡片按钮/卡片交付 |

**明确不开：**

- `im:message.p2p_msg:readonly` —— **不能私聊**，只允许群里 @ 触发（模板核心）；
- `im:message.group_msg` —— 不收群全部消息（敏感，非必需）；
- wiki / docx / bitable / drive —— bot 不写知识库，需要时单独申请；
- 任何 user 身份权限 —— 不用用户身份调用。

> 主 bot 若需日报/知识库/多维表格等能力，可单独开全权限版；子 bot 一律走本模板。

### 2.2 事件与回调

- 订阅方式：**长连接**（WebSocket），不暴露公网回调地址；
- 事件：`im.message.receive_v1`；
- 回调：`card.action.trigger`（用了交互卡片才需要）。

### 2.3 register_app 一键预填创建

用 lark-oapi 的 `register_app` 程序化创建：预填名称/描述/权限/事件，
生成扫码链接，人扫码确认后 App ID/Secret 自动回调落盘。脚本见
`scripts/register_bot_template.py`：

```bash
pip install "lark-oapi>=1.5.5" qrcode
python3 register_bot_template.py --name "小X Xxx" --desc "职能一句话（免费模型驱动）" --env feishu-xxx
```

脚本行为：生成扫码链接+二维码图（约 1 小时有效）→ 等待回调 →
凭据写入 `~/.config/feishu-xxx.env`（权限 600，secret 永不打印）。

### 2.4 分工：自动 vs 拍板

| 步骤 | 谁 | 说明 |
|---|---|---|
| 备名称/描述/头像 | 自动 | 命名：「小X + 英文名」短名好 @；头像方形图预备 |
| register_app 生成扫码链接 | 自动 | 权限/事件预填 |
| 扫码确认创建 | **人拍板** | 确认登录的是目标租户账号（别用错账号/租户） |
| 凭据落盘 | 自动 | `~/.config/feishu-<name>.env`，600，不回显 |
| 发布版本 + 可用范围 | **人拍板** | 可用范围 = 白名单成员；未发布权限不生效 |
| 拉 bot 进群 | **人拍板** | 群设置 → 群机器人 → 添加 |
| 部署队列层 + 保活 | 自动 | 见 §3、§5 |
| 群 @ 测试 | 自动验 | 入队 → ack → 引用交付全链路 |

常见坑：应用未发布时权限列表为空、事件不来、拉不进群——先查发布状态，别查代码。
头像 API 改不了（需额外权限，不申请），创建页/发布时手动上传。

### 2.5 发布 + 拉群清单（每台 bot 逐项过）

批量扩容时扫码链接有时效，**逐台生成、逐台扫码**，不要一次生成全部链接再排队扫；
每台使用独立应用、独立 env 凭据与独立队列目录，避免事件和回复串台。

- [ ] 扫码创建时确认是目标租户账号，名称/描述/头像正确；
- [ ] 权限只含 §2.1 最小集，确认没有私聊与群全部消息权限；
- [ ] 事件订阅方式为长连接，`im.message.receive_v1` 已添加；
- [ ] 创建版本并发布；未发布前权限不生效，群 @ 无反应属正常；
- [ ] 可用范围只加白名单成员；
- [ ] 群设置 → 群机器人 → 添加该 bot；
- [ ] listener/worker/浏览器服务已启动，长连接日志显示 connected；
- [ ] 白名单成员群 @ 测试：ack 秒回、任务入队、引用原命令一条交付；
- [ ] 主 bot 派活测试：群内通知 + 队列注入 + 子 bot ack/交付全程可见；
- [ ] 保活 timer 已启用且手动触发一次成功（不能只看 timer enabled）。

## 3. 队列层实现要点

参考实现见 `scripts/`（listener.py / ack.py / privacy_filter.py / reply.py /
chain_cache.py + 单测）。以下为必须守住的规则：

### 3.1 白名单（union_id）

- 按 `union_id` 匹配（跨应用稳定；`open_id` 按应用隔离，换应用就变）；
- 白名单只放真正派活的人（例：群主 + 一位协作者），其余一律忽略；
- 非白名单发送者记入 `pending-senders.json`（只记 ID 不入队），方便确认身份后加入；
- **bot 发送者默认忽略**（防 bot 循环），派活白名单单独开（见 §3.6）。

### 3.2 隐私关键词过滤（入队前）

- listener 入队前跑 `privacy_filter.py`：命中立即引用回复
  「这个属于隐私，飞书里不能回答。回私聊再聊。」，**不入队、不唤醒 agent**（省额度）；
- 类别建议：账号数量、凭据索取（密码/验证码/密钥）、联系方式、财务数字
  （余额/佣金/银行卡）、身份证/住址、家人/健康、个人信息；
- 防误伤：敏感词须带索取上下文（是多少/发我/告诉我/几个/你的等）；
  公开业务（套餐多少钱/价格表/账号怎么注册）和教程问法（密码忘了怎么办）设豁免；
- 日志与 done/ 只记命中类别，不记原文；
- 关键词是第一道防线，agent 侧系统提示再加隐私红线作第二道（见 §6）。

### 3.3 ack 三要素确认

任务类消息（动作词/长消息）入队成功后立即引用回复确认卡片，不等 agent：

1. **当前排队数量**：按入队前队列文件数如实写「N 个」；
2. **预计等待时间**：查信息/做卡片约 3–5 分钟、整理成文约 5–10 分钟、
   复杂任务 10 分钟以上；前面有排队写「约 X 起，前面处理完就轮到」，
   不编造每个排队任务的时长；
3. **是否可做**：能做 / 需要补充信息 / 做不到及原因；涉及隐私、违法、
   需本人登录验证付款的直接说清；拿不准说「能试，先按公开渠道能拿到的处理」。

规则：简单问答/闲聊不发 ack（agent 直接回，避免双发）；卡片按可做程度变色
（能做=绿/能试=青/需补充=橙/做不到=红），卡片失败回退纯文本同三要素；
同一 message_id 只确认一次；确认失败不阻塞入队。最终交付须与 ack 承诺一致，
做不到或延期要在群里引用回复说明，且不重复「收到」。

### 3.4 引用一条交付 + 多图合并

- 最终交付必须**引用回复请求者本人的命令消息**（reply 原 message_id），
  谁的请求引用谁的，不串人；
- 一次请求的结果压缩成**一条消息**：文字+图片+链接合并；
- 多图合成一条 post 富文本（`reply.py images-reply <message_id> <标题> <图1> [图2...]`，
  每图可带小注），禁止逐张发刷屏；单图照常；
- 确需多条（如超长文）第一条引用原命令并说明。

### 3.5 引用链缓存（省额度）

引用可能是长链、多链共享节点。沿 `parent_id` 上溯（封顶 20 跳），
每条消息按 message_id 缓存一次；入队记录只带封顶的链文本
（单条 800 字、全链 4000 字，保留最近节点）+ hash，
全文留本地缓存，避免长链反复喂 agent。隐私过滤仍查全链原文。

### 3.6 bot 间派活（重要坑）

**飞书不投递 bot 间 @ 事件**：主 bot 在群里 @ 子 bot，子 bot 的长连接收不到
（平台防循环）。同理子 bot 交付不 @ 主 bot，主 bot 队列也收不到。

派活注入法（已实测跑通）：

1. 主 bot 在群里发 @子 bot 的派活通知（群里全程可见）；
2. 主 bot 直接把任务记录注入子 bot 的队列目录（同机写文件 / 跨机经 API exec 写入，
   记录格式与正常入队一致，标注来源为派活、公开信息、隐私红线适用）；
3. 子 bot ack 三要素确认、引用派活通知一条交付。

子 bot 队列层需给主 bot 开派活白名单（delegate_apps：主 bot 的 app_id/open_id），
否则「bot 发送者忽略」规则会把派活挡掉。实测踩坑正是如此：真人 @ 子 bot 约
11 秒正常回复，主 bot @ 派活却无 ack；根因不是发布/权限，而是队列层把 app
发送者一律忽略且派活白名单未在远程节点生效。修复后 ack 约 8 秒、完整交付约
33 秒。排查顺序：先用真人 @ 验证应用链路，再查 delegate_apps 是否已同步到
子 bot 所在机器并重启 listener，最后才查模型速度。

注入记录建议至少包含：唯一 message_id、chat_id、派活通知 message_id、任务文本、
来源 bot 标识、公开信息/隐私红线标记。子 bot 交付引用派活通知；主 bot 若需自动
收取结果，不能依赖群事件（bot 间 @ 不投递），应由派活脚本轮询子 bot 队列
done/ 状态或约定回写文件/API。群内可见交付与机器可读完成状态要分开设计。

### 3.7 群全部消息权限与事件膨胀

子 bot 模板不开群全部消息，只收 @ 自己，事件量很低。历史主 bot 若开了
`im:message.group_msg`，群里每条真人消息都会投递事件，即使没有 @ 它；多 bot
同群测试、聊天变多时日志会迅速膨胀。实测一小时 64 行事件日志中 52 行是
「未 @ 主 bot 被忽略」，真正入队仅 6 条；引用链缓存只触发 2 次，并非膨胀来源。
bot 自己发的 ack/交付应在代码层静默过滤，避免循环放大。

优化口径（参考实现已同步）：

- 未 @ 的群消息不逐条打日志，计数聚合，每 20 条或每小时输出一行汇总；
- heartbeat 30 秒周期写盘（含 pid）：既是假死判据（陈旧 >180 秒由巡检重启），也是离线补扫的窗口起点；事件心跳另有 60 秒节流；
- 排查先按事件类型/忽略原因计数，不要只看日志总行数；
- 根治可关闭主 bot 群全部消息权限、只留群 @，但关闭前先验证日报读群历史、
  引用链等功能是否依赖该权限，并重新发布应用。

### 3.8 配置示例

`config.json`（占位符版，见包内 `config.example.json`）：bot_open_id、群 chat_id、
白名单（union_id）、隐私过滤规则。凭据不进 config，只进 env 文件（600）。

## 4. Hermes 轻量部署（可选：子 bot 用免费模型干杂活）

Hermes 是 Nous Research 开源 agent 框架（MIT），原生支持 OpenRouter 与飞书。
官方全量安装较重（2.5–3GB），轻量裁剪四台实测约 1.29–1.71GB、
常驻约 251–291MB（差异来自运行时 staging 与缓存清理程度）：

### 4.1 四台扩容命名与分工（实测模板）

| 节点 | Bot | 分工 | 入口 |
|---|---|---|---|
| 主节点 | muse-cli（主 bot） | 调度、每日推送、文档/卡片、派活与验收 | 群 @ / 私聊（历史全权限） |
| 子节点 A | 小赫 Hermes | 通用搜集与自动化试点 | 仅群 @ |
| 子节点 B | 小搜 Hermes | 信息搜集与整理 | 仅群 @ |
| 子节点 C | 小哨 Hermes | 监控巡查 | 仅群 @ |
| 子节点 D | 小勤 Hermes | 杂活助手 | 仅群 @ |

命名用「小 + 职能字 + Hermes」，短、好 @、一眼分工；头像同风格不同标识。
每台独立应用/凭据/队列/保活，主 bot 忙不过来时按职能派杂活，效果不满意优先
调整子 bot 的工具集、模型链与提示词。扩容顺序：先一台试点跑通全链路，再逐台
复制模板；每台发布拉群后单独验收，不要四台一起上线再排障。

- **不跑官方 install.sh / setup 向导**：sparse 克隆固定 commit，只取核心代码，
  砍 apps/tests/website/ui-tui/optional-skills 等；
- uv 管理 Python，只装核心依赖子集：砍 ffmpeg、Chromium、Node 依赖、语音、
  Desktop、全部 extras；仅给队列层加 lark-oapi；
- **遥测显式关闭**（`telemetry.shared_metrics.enabled/send = false`）——
  安装前审脚本/配置，默认开的遥测必须关；
- Hermes 自带飞书网关关闭，事件只进 §3 队列层；worker 串行取任务调 Hermes oneshot，
  本体不常驻；
- 注意裁剪别误删无条件 import 的模块（如 browser 模块），报错按缺失补回小模块即可。

模型链（OpenRouter 免费档，实测延迟参考）：

| 模型 | 中位耗时 | 说明 |
|---|---|---|
| liquid/lfm-3-1.7b:free | 3.1s | 1.7B 小模型，简单问答 |
| openrouter/free（免费路由） | 3.3s | 自动挑可用免费模型，避限流 |
| nvidia/nemotron-3.5-super-vl:free | 4.4s | 推荐主力，快且稳 |
| nvidia/nemotron-3.5-lightning:free | 5.0s | 兜底 |
| z-ai/glm-5.3:free | 9.6s | 慢但质量好，放最后保质量 |
| recursive/flint-v1.1:free | 9.8s | 波动大（6.5/13.0s） |

同轮不可用：`prime-intellect/intellect-4:free`、
`google/gemma-4-31b-it:free` 两次均 429 限流；
`nvidia/nemotron-3-ultra-550b:free` 返回 400（工具格式不兼容）；
`scaledown/toolcall-fast:free` 两次 150 秒超时。测试口径：同一简单问题、
Hermes oneshot、每模型 2 次取中位、间隔约 4 秒防限速。推荐链：主力
nemotron-3.5-super-vl，兜底 openrouter/free → lightning → glm-5.3；
lfm-3-1.7b 虽最快但太小，只适合简单问答，不进主力链。

设迭代上限（如 max_turns=25），防免费额度被多工具任务烧穿；
免费模型名单会变，调用前查实时定价，非 $0 不调。延迟表只代表测试时段，
模型下线/限流变化后要重测并更新 CHANGELOG。

浏览器（可选）：Obscura（h4ckf0r0day/obscura，Apache-2.0）Rust 自研无头引擎，
stealth 版指纹匿名化+tracker 拦截，磁盘 158MB、常驻 26–39MB（无头 Chrome 约 200MB）。
只听 127.0.0.1（CDP 无鉴权，绝不对外），经自带 MCP 接入 Hermes
（原生 CDP 指向不兼容）；匿名口径：无登录态、无持久 profile，只访公开页。
安装用官方预编译包并校验 sha256，不跑安装脚本。

**Obscura MCP SDK 共性坑**：配置写了 `mcp_servers.obscura` 不等于 worker
真能调用。实测四台出现 `hermes mcp test obscura` 报缺 mcp Python SDK；
把 SDK 装进普通 venv 后仍报错，原因是 Hermes 的 pm 隔离运行时与外部 venv
不是同一环境。验收必须同时满足：Obscura 本体 fetch 成功、MCP test 成功、
实际 worker 工具清单里能看到 obscura、worker 真打开公开页并提取正文。
修复时把 SDK 装进 Hermes 实际运行时环境并固定版本，逐台复测；修复前可用
terminal 调 Obscura fetch/serve 兜底，但要在交付中标明未走 MCP，不能假装
浏览器工具已接通。另注意 worker 工具集参数也要显式包含 obscura，只改
config.yaml 或提示词不够。

保活：免费云机常有空闲挂起（如 30 分钟）与单次最长运行时长（如 120/480 分钟），
watchdog 定时（如每 25 分钟）resume 机器 + 拉起队列层；挂起窗口内回复延迟属正常。

**保活 HOME 环境坑**：systemd service 默认环境不保证有 `HOME`，脚本里用
`~`、`Path.home()` 或相对用户目录时可能一直失败，而 timer 看起来仍是 active。
unit 必须显式写 `Environment=HOME=<用户家目录>`（并按需写 WorkingDirectory、
代理 env 文件），部署后手动 `systemctl start <watchdog>.service` 触发一次，
看退出码与日志确认 SUCCESS；只 enable timer 不算验收。四台扩容时逐台检查，
试点机漏写 HOME 就曾导致保活持续失败。

## 5. 恢复与巡检

核心一句（脚本见 `scripts/setup-feishu-bot2.sh`，按你的路径改）：

```bash
bash ~/feishu-duplex/setup-feishu-bot2.sh
```

- 幂等可重跑；服务已在跑时不重启、不中断；`--dry-run` 只检查、
  `--check` 只健康检查、`--restart` 强制重启 listener；
- 流程：前置检查（缺凭据报错中止，不猜不造）→ 建目录 → venv/依赖缺才装 →
  脚本语法自检 → systemd unit 仅变化时重装 → 定时器重建 → 拉起 listener → 健康检查；
- 巡检分两层：**快速层**搭在队列唤醒 hook 上（15 秒轮询，平台侧定义
  不随 VM 丢）——unit 不存在/不 active 或心跳陈旧 >180 秒（假死）立即
  跑恢复脚本自愈，尝试限频 45 秒、失败唤醒限频 10 分钟、flock 防并发；
  **兜底层** 15 分钟 service watchdog。VM 置换空窗由此从最长 15 分钟
  压到约 20 秒（2026-12-21 模拟删全部 unit 实测；假死模拟 14 秒重启）；
- **离线补扫**（scripts/backfill.py）：listener 启动时扫群 + 已知私聊
  （known-chats.json 记录 p2p chat_id，im/v1/chats 只列群）历史，窗口
  自上次心跳起（回退 5 分钟重叠、上限 7 天），候选重放同一
  on_message 路径（白名单/隐私/ack/message_id 去重全一致），记录带
  backfilled=true、ack 带「补扫到离线期间」前缀。需要历史消息读取权限；
  `--dry-run [小时]` 只列候选不入队，先验权限与去重再上线；
- 恢复脚本快路径：代码哈希未变跳过 import/语法自检（stamp 文件），
  恢复耗时约 17 秒 → 3.5 秒；启动后等心跳刷新才算真活，不只看 active。

换机四步：

1. 确认凭据 env 在且 600（缺了从安全渠道恢复，不要在聊天里贴 secret）；
2. 跑一键恢复脚本；
3. 验证：脚本输出 OK；群里 @bot 发一句，应秒回 ack 并引用交付，
   队列文件出现又消失即全链路通；
4. 确认唤醒 hook / watchdog 均为 enabled（平台侧定义一般不随机器丢）。

持久化边界：代码/config/凭据/队列放持久目录；不持久的只有
`/etc/systemd/system/` 下的 unit 和 venv 二进制兼容性——恢复脚本正是补这两样。
unit 源文件存持久目录，脚本自动重装。

常见坑：

- 长连接连不上：先查出站代理是否有效（部分环境出口必须走代理，
  lark-oapi ws 需代理补丁），代理失效表现为反复重连；
- heartbeat 30 秒周期刷新，陈旧 >180 秒即假死/已死，巡检自动重启；判活看服务状态+心跳年龄；
- 队列积压不要手删文件（会丢消息），恢复后自动处理；
- 清理 done/ 前确认无积压，否则旧消息可能被重复处理；
- 权限/发布问题与本机无关，去开放平台查版本与权限。

## 6. 安全红线

- **凭据**：App Secret / API key 只存 env 文件（600），永不进聊天/日志/代码仓库；
  在聊天里出现过的 secret/key 提醒轮换；给远程机器单独建可吊销、设额度上限的 key；
- **隐私不进群**：飞书里禁止回答个人隐私（姓名/联系方式/账号凭据/财务数字/
  住址/家人/健康），群聊私聊同口径，谁问都一样；统一回复
  「这个不方便在飞书里说」并引导回私聊；不确认、不否认细节；
- **公开信息口径**：公开业务信息（热榜/知识库链接/公开价格表）正常回答；
  免费/外部模型只处理公开信息，隐私内容绝不走免费 API；
- **最小权限**：子 bot 无私聊、不收群全部消息、不用用户身份；
  浏览器只访公开页、不带登录态、只听本机端口；
- **安装审计**：装任何框架/工具前审安装脚本与遥测，固定版本，
  预编译包校验哈希，不盲跑 curl|bash。

## 7. 包内文件清单

```
feishu-duplex-skill/
├── SKILL.md                      # 本文档
├── README.md                     # 包说明与当前版本
├── CHANGELOG.md                  # 版本与变更记录
├── config.example.json           # 队列层配置示例（占位符）
└── scripts/
    ├── register_bot_template.py  # register_app 一键创建（最小权限、无私聊）
    ├── listener.py               # 长连接监听：白名单/隐私过滤/ack/落盘队列
    ├── ack.py                    # ack 三要素确认卡片（文本兜底）
    ├── privacy_filter.py         # 隐私关键词过滤
    ├── reply.py                  # 引用交付、多图一条 post、卡片发送
    ├── chain_cache.py            # 引用链缓存
    ├── setup-feishu-bot2.sh      # 一键恢复脚本（幂等）
    ├── check-lark-cli.sh         # 飞书 CLI 前置自检（装否/版本/登录态）
    ├── test_ack.py               # ack 单测
    └── test_privacy_filter.py    # 隐私过滤单测
```

使用前把脚本里的路径（`~/feishu-duplex`）与占位符换成你自己的，
凭据放 `~/.config/feishu-<name>.env`（600）。

## 8. 持续更新机制

- **唯一源**：本地 `feishu-duplex-skill/` 源目录；zip 只是发布产物，禁止直接改 zip，
  也不要在群文件、知识库副本上改完不同步回源目录。
- **触发更新**：每次飞书/Hermes 配置变更、权限/事件调整、模型链或延迟重测、
  浏览器/保活/队列层修复、新 bot 扩容或踩坑修复后，当轮同步更新本 Skill。
- **同步范围**：SKILL.md 正文、相关脚本、config 示例、CHANGELOG.md 四者一起改；
  脚本从生产实现同步时必须脱敏（真实 app_id/secret/key/群 ID/个人 ID/姓名
  全部换占位符），并做敏感信息扫描。
- **验证**：脚本语法检查、相关单测、zip 文件清单核对；涉及运行链路的变更先在
  试点节点实测，再写成「已实测」，未验证内容明确标待验证。
- **发布**：更新版本号（日期 + 当日序号），重新打包 zip，发群一条并附本轮
  变更摘要；旧 zip 不覆盖历史记录，CHANGELOG 保留日期与变更。
- **调度与回复纪律**（2026-12-20 实测教训）：主 bot 忙不过来时，简单活/
  杂活按职能直接派给子 bot，主 bot 只编排、核实、终审；多条待回复按
  原命令到达顺序交付，不跳序；需要用户审核/授权的事项打包成一次说清，
  不逐个弹审核、不刷屏汇报。
