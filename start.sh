#!/usr/bin/env bash
# 在背景啟動，關掉終端機也會繼續跑。macOS 上會用 caffeinate 防止閒置睡眠。
cd "$(dirname "$0")" || exit 1
mkdir -p logs
if [ -f data/runner.pid ] && kill -0 "$(cat data/runner.pid)" 2>/dev/null; then
  echo "機器人已在執行中（runner PID $(cat data/runner.pid)）"; exit 0
fi
if command -v caffeinate >/dev/null 2>&1; then
  nohup caffeinate -ims ./run.sh >> logs/runner.log 2>&1 &
else
  nohup ./run.sh >> logs/runner.log 2>&1 &
fi
echo "已在背景啟動。查看紀錄：tail -f logs/bot.log"
