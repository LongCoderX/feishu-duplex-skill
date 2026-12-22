#!/usr/bin/env bash
# 一键恢复本机飞书双工系统 (muse-cli bot2): VM 置换/换机后快速拉起。
# 幂等: 可重复跑; 服务已在跑时不重启、不中断。--dry-run 只检查不改动;
# --check 只做健康检查; --restart 强制重启 listener。
# 前置 (随 ~ 持久化, 换机后应都在): ~/feishu-duplex/ 全部代码与
# config.json、~/.config/feishu-bot2.env (600, App ID/Secret)、
# ~/.config/proxy.env (600, 出站代理)。缺凭据时报错退出, 不猜不造。
set -uo pipefail

HOME_DIR=/home/hatch
BASE="$HOME_DIR/workspace/feishu-bot2"
UNIT_SRC="$HOME_DIR/workspace/system/feishu-bot2-listener.service"
UNIT_DST=/etc/systemd/system/feishu-bot2-listener.service
MODE=apply
case "${1:-}" in
  --dry-run) MODE=dry ;;
  --check)   MODE=check ;;
  --restart) MODE=restart ;;
  "") ;;
  *) echo "usage: $0 [--dry-run|--check|--restart]"; exit 2 ;;
esac

fail=0
say() { echo "[feishu-bot2-setup] $*"; }
bad() { echo "[feishu-bot2-setup] FAIL: $*"; fail=1; }

# ---------- 1. 前置检查 ----------
for f in "$BASE/listener.py" "$BASE/backfill.py" "$BASE/config.json" "$BASE/reply.py" \
         "$BASE/ack.py" "$BASE/privacy_filter.py" "$UNIT_SRC"; do
  [ -f "$f" ] || bad "missing file: $f"
done
for f in "$HOME_DIR/.config/feishu-bot2.env" "$HOME_DIR/.config/proxy.env"; do
  if [ ! -f "$f" ]; then bad "missing credential file: $f (需人工恢复, 见 RECOVERY.md)";
  elif [ "$(stat -c %a "$f")" != "600" ]; then say "warn: $f 权限不是 600"; fi
done
command -v python3 >/dev/null || bad "python3 not found"
[ "$fail" = 1 ] && { say "前置检查未过, 中止"; exit 1; }

health() {
  local ok=1
  if [ "$(systemctl is-active feishu-bot2-listener.service 2>/dev/null)" = active ]; then
    say "health: listener active (since $(systemctl show -p ActiveEnterTimestamp --value feishu-bot2-listener.service 2>/dev/null))"
  else say "health: listener NOT active"; ok=0; fi
  if [ -w "$BASE/queue" ] && [ -w "$BASE/done" ]; then
    say "health: queue/done 可写, 待处理 $(ls "$BASE/queue"/*.json 2>/dev/null | wc -l) 条"
  else say "health: queue/done 不可写"; ok=0; fi
  if [ -f "$BASE/heartbeat.json" ]; then
    hb_age=$(python3 -c "import json,time;print(int(time.time()-json.load(open('$BASE/heartbeat.json'))['ts']))" 2>/dev/null || echo "?")
    say "health: heartbeat age=${hb_age}s $(cat "$BASE/heartbeat.json") (30s 周期刷新, >180s 视为假死由 hook 重启)"
    if [ "$hb_age" != "?" ] && [ "$hb_age" -gt 180 ] && [ "$hb_age" -lt 86400 ]; then ok=0; fi
  fi
  if [ "$(systemctl is-active feishu-memo-remind.timer 2>/dev/null)" = active ]; then
    say "health: memo-remind timer active"
  else say "health: memo-remind timer NOT active"; ok=0; fi
  [ "$ok" = 1 ]
}

if [ "$MODE" = check ]; then health; exit $?; fi

# ---------- 2. 目录与依赖 ----------
if [ "$MODE" = dry ]; then
  say "dry-run: 将确保 queue/done/cache 目录、.venv + lark-oapi、systemd unit、listener 与 memo timer 拉起"
  health || true
  exit 0
fi
mkdir -p "$BASE/queue" "$BASE/done" "$BASE/cache/messages"
if [ ! -x "$BASE/.venv/bin/python" ]; then
  say "创建 .venv"; python3 -m venv "$BASE/.venv" || bad "venv 创建失败"
fi
if ! "$BASE/.venv/bin/python" -c "import lark_oapi" 2>/dev/null; then
  say "安装 lark-oapi (走代理)"
  set -a; . "$HOME_DIR/.config/proxy.env"; set +a
  "$BASE/.venv/bin/pip" install -q "lark-oapi>=1.5.5" || bad "lark-oapi 安装失败"
fi
# 快路径: 代码哈希未变则跳过 import/语法自检 (恢复延迟 17s -> ~3s);
# 哈希变化或首次才全检, 检过写 stamp。
STAMP="$BASE/.setup-stamp"
HASH=$(cat "$BASE"/listener.py "$BASE"/backfill.py "$BASE"/reply.py "$BASE"/ack.py \
  "$BASE"/privacy_filter.py "$BASE"/memo.py "$BASE"/daily_report.py 2>/dev/null | md5sum | cut -d' ' -f1)
if [ "$(cat "$STAMP" 2>/dev/null)" = "$HASH" ]; then
  say "代码未变, 跳过依赖自检 (快路径)"
else
  "$BASE/.venv/bin/python" -c "import lark_oapi, importlib.metadata as m; print('[feishu-bot2-setup] lark-oapi', m.version('lark-oapi'))" 2>/dev/null \
    || bad "lark_oapi 导入失败"
  for py in listener.py backfill.py reply.py ack.py privacy_filter.py memo.py daily_report.py; do
    "$BASE/.venv/bin/python" -m py_compile "$BASE/$py" 2>/dev/null || bad "py_compile 失败: $py"
  done
  [ "$fail" = 0 ] && echo "$HASH" > "$STAMP"
fi
[ "$fail" = 1 ] && { say "依赖阶段失败, 中止 (未动现有服务)"; exit 1; }

# ---------- 3. systemd unit (仅变化时重装) ----------
changed=0
if ! cmp -s "$UNIT_SRC" "$UNIT_DST" 2>/dev/null; then
  cp "$UNIT_SRC" "$UNIT_DST" && changed=1 && say "unit 已更新: $UNIT_DST"
fi
# memo 提醒 timer (unit 不持久, 缺失时由其恢复脚本重建)
if [ ! -f /etc/systemd/system/feishu-memo-remind.timer ]; then
  bash "$HOME_DIR/workspace/system/setup-feishu-memo-remind.sh" >/dev/null 2>&1 \
    && say "memo-remind timer 已重建" || bad "memo-remind 重建失败"
  changed=1
fi
[ "$changed" = 1 ] && systemctl daemon-reload
systemctl enable feishu-bot2-listener.service >/dev/null 2>&1 || true
systemctl enable --now feishu-memo-remind.timer >/dev/null 2>&1 || true

# ---------- 4. 拉起 listener (已在跑不中断) ----------
started_at=$(date +%s)
if [ "$MODE" = restart ]; then
  systemctl restart feishu-bot2-listener.service && say "listener 已重启"
elif [ "$(systemctl is-active feishu-bot2-listener.service 2>/dev/null)" != active ]; then
  systemctl start feishu-bot2-listener.service && say "listener 已启动"
else
  say "listener 已在运行, 不重启"
  started_at=0
fi
# 等心跳刷新证明进程真活了 (不只 systemd active); 已在跑则跳过
if [ "$started_at" != 0 ]; then
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    hb_ts=$(python3 -c "import json;print(int(json.load(open('$BASE/heartbeat.json'))['ts']))" 2>/dev/null || echo 0)
    [ "$hb_ts" -ge "$started_at" ] && break
    sleep 1
  done
  say "listener 心跳已刷新 (等待 $(( $(date +%s) - started_at ))s)"
fi

# ---------- 5. 健康检查 ----------
health || fail=1
[ "$fail" = 0 ] && say "OK: 双工系统就绪" || say "有失败项, 见上"
exit "$fail"
