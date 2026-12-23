# feishu-duplex-skill

Muse 搭建飞书全双工机器人系统的 Skill（脱敏版）。

架构：飞书应用 → 长连接 listener → 白名单/隐私过滤 → ack 排队数量确认 → 落盘消息队列 → agent 唤醒 → 引用原命令一条交付。

包含：应用统一模板（最小权限、无私聊）、飞书 CLI 前置检测、队列层实现、四台 Hermes 扩容分工、模型延迟实测、Obscura、一键恢复与巡检、安全红线。

当前版本：2026.12.20.3。持续更新机制与变更记录见 [CHANGELOG.md](CHANGELOG.md)；本地源目录为唯一源，zip 只是发布产物。

详见 [SKILL.md](SKILL.md)。所有 app_id / secret / key / 群 ID 均为占位符，使用时替换为自己的。
