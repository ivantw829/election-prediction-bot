#!/bin/bash
# 在背景啟動（防止 Mac 閒置睡眠），關掉終端機也會繼續跑。
cd "$(dirname "$0")" || exit 1
mkdir -p logs
if [ -f data/runner.pid ] && kill -0 "$(cat data/runner.pid)" 2>/dev/null; then
  echo "機器人已在執行中（runner PID $(cat data/runner.pid)）"; exit 0
fi
nohup caffeinate -ims ./run.sh >> logs/runner.log 2>&1 &
echo "已在背景啟動。查看紀錄：tail -f logs/bot.log"
