#!/usr/bin/env bash
# 前置自检：飞书 CLI 是否已装 / 版本 / 登录态 / 租户提示
# 用法: bash check-lark-cli.sh [profile]
set -uo pipefail
PROFILE="${1:-}"
ARGS=(); [ -n "$PROFILE" ] && ARGS=(--profile "$PROFILE")

if ! command -v lark-cli >/dev/null 2>&1; then
  echo "lark-cli: 未安装。安装: npm install -g @larksuite/cli（出站需代理时先 source 代理 env）"
  exit 1
fi
echo "lark-cli: 已安装 $(lark-cli --version 2>/dev/null)  路径 $(command -v lark-cli)"
[ -n "$PROFILE" ] && echo "profile: $PROFILE"

STATUS="$(lark-cli "${ARGS[@]}" auth status 2>/dev/null || true)"
if [ -z "$STATUS" ]; then
  echo "登录态: 未登录或查询失败。登录: lark-cli ${ARGS[*]} auth login --recommend（人扫码确认目标租户）"
  exit 2
fi
# 只提取状态字段，不打印 open_id / token 等个人信息
echo "$STATUS" | python3 -c '
import json,sys
try: d=json.load(sys.stdin)
except Exception: print("登录态: 解析失败，手动跑 lark-cli auth status 查看"); sys.exit(2)
ids=d.get("identities",{})
for k in ("bot","user"):
    v=ids.get(k,{})
    print(k, "身份:", v.get("status", "unknown"))
u=ids.get("user",{})
if u.get("refreshExpiresAt"): print("refresh token 过期:", u["refreshExpiresAt"], "（到期前重新登录）")
print("提示: 建知识库/文档前确认当前 profile 与 bot 同租户（公司账号），见 SKILL.md §1.5.2")
'
