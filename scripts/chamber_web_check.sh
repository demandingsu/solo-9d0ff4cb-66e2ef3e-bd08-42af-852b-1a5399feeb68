#!/usr/bin/env bash
# 调湿箱真实网页自测编排（无 Docker 环境时的等效交付验证）：
#   1. 用与 docker/entrypoint.sh 相同的入口 wsgi:app + gunicorn(2 worker) 启动；
#   2. 全新临时 SQLite 库，跑 tests/chamber_http_demo.py（真实 sleep 交错场景）；
#   3. 杀掉进程、用同一数据库重启，跑 chamber_http_demo.py verify 核对重启沿用；
#   4. 清理进程，保留临时目录与 gunicorn 日志供排查。
#
# 用法：
#   ZHIFANG_PYLIB=/tmp/pylibs bash scripts/chamber_web_check.sh
# 可选：PORT=8011 KEEP_WORK=1 bash scripts/chamber_web_check.sh
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYLIBS="${ZHIFANG_PYLIB:-/tmp/pylibs}"
PORT="${PORT:-8011}"
WORK="$(mktemp -d /tmp/zhifang-chamber-web-XXXXXX)"
DB="$WORK/chamber-web.db"
STATE="$WORK/chamber-state.json"
LOG="$WORK/gunicorn.log"

export DATABASE_PATH="$DB"
export CHAMBER_DEMO_DB="$DB"
export CHAMBER_DEMO_STATE="$STATE"
export PYTHONPATH="$PYLIBS:$ROOT"

SERVER_PID=""
cleanup() {
  if [ -n "$SERVER_PID" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill -TERM "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

echo "== 工作目录: $WORK"
echo "== 数据库:   $DB"
echo "== 日志:     $LOG"
echo "== 依赖目录: $PYLIBS"

echo "== 预初始化数据库（与容器首启相同的 create_app 建表/迁移） =="
python3 - <<'PY'
import os
import sys
sys.path.insert(0, os.environ["PYTHONPATH"].split(":")[0])
sys.path.insert(0, os.environ["PYTHONPATH"].split(":")[1])
from app import create_app  # noqa: E402
create_app(database=os.environ["DATABASE_PATH"])
print("init ok")
PY

start_server() {
  python3 -m gunicorn --bind "127.0.0.1:${PORT}" --workers 2 --timeout 30 \
    --chdir "$ROOT" wsgi:app >>"$LOG" 2>&1 &
  SERVER_PID=$!
  echo "== gunicorn 已启动 pid=$SERVER_PID，等待 /healthz ..."
  python3 - "$PORT" <<'PY'
import sys
import time
import urllib.request
port = sys.argv[1]
for i in range(60):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as r:
            if r.status == 200:
                print("healthz ok after", i + 1, "tries")
                sys.exit(0)
    except Exception:
        time.sleep(1)
print("server did not become healthy")
sys.exit(1)
PY
}

stop_server() {
  if [ -n "$SERVER_PID" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill -TERM "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  SERVER_PID=""
}

echo; echo "########## 阶段一：交错取片 + 超时网页自测 ##########"
start_server
python3 -I "$ROOT/tests/chamber_http_demo.py" "http://127.0.0.1:${PORT}"
RC_FULL=$?
echo "阶段一退出码: $RC_FULL"

echo; echo "########## 阶段二：重启进程（同一数据库）后核对计时沿用 ##########"
stop_server
echo "旧进程已停止；以同一 DATABASE_PATH 重新启动 gunicorn ..."
start_server
python3 -I "$ROOT/tests/chamber_http_demo.py" verify "http://127.0.0.1:${PORT}"
RC_VERIFY=$?
echo "阶段二退出码: $RC_VERIFY"

stop_server

echo; echo "== gunicorn 日志末尾 =="
tail -n 15 "$LOG" 2>/dev/null || true

if [ "${KEEP_WORK:-0}" = "1" ]; then
  echo "== 保留工作目录: $WORK"
else
  echo "== 工作目录保留至本脚本结束后可手动查看: $WORK"
fi

if [ "$RC_FULL" -eq 0 ] && [ "$RC_VERIFY" -eq 0 ]; then
  echo; echo "CHAMBER_WEB_CHECK_OK"
  exit 0
fi
echo; echo "CHAMBER_WEB_CHECK_FAILED (full=$RC_FULL verify=$RC_VERIFY)"
exit 1
