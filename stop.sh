#!/usr/bin/env bash
# 停止機器人與自動重啟。
cd "$(dirname "$0")" || exit 1
if [ -f data/runner.pid ]; then
  rpid=$(cat data/runner.pid)
  kill "$rpid" 2>/dev/null && echo "已停止自動重啟（PID $rpid）"
  rm -f data/runner.pid
fi
if [ -f data/bot.lock ]; then
  bpid=$(cat data/bot.lock)
  if [ -n "$bpid" ] && kill -0 "$bpid" 2>/dev/null; then
    kill -TERM "$bpid" && echo "已送出關閉訊號給機器人（PID $bpid）"
    for i in $(seq 1 20); do kill -0 "$bpid" 2>/dev/null || break; sleep 0.5; done
    kill -0 "$bpid" 2>/dev/null && { kill -9 "$bpid"; echo "強制結束"; }
  fi
fi
echo "完成"
