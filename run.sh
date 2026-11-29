#!/usr/bin/env bash
# 常駐執行預測機器人：崩潰自動重啟；設定錯誤或重複啟動則停止。
# 可用環境變數 PYTHON 指定直譯器，例如 PYTHON=.venv/bin/python ./run.sh
cd "$(dirname "$0")" || exit 1
PYTHON="${PYTHON:-python3}"
mkdir -p logs data
echo $$ > data/runner.pid
trap 'rm -f data/runner.pid' EXIT
trap 'exit 0' TERM INT
while true; do
  start=$(date +%s)
  "$PYTHON" bot.py
  code=$?
  echo "$(date '+%F %T') bot.py 結束，代碼 $code"
  case $code in
    0) echo "正常關閉，不再重啟"; break ;;
    2) echo "Token 無效，停止"; break ;;
    3) echo "缺少特權 Intent，停止"; break ;;
    4) echo "已有另一個機器人在執行，停止"; break ;;
    5) echo "設定錯誤，停止"; break ;;
  esac
  if [ $(( $(date +%s) - start )) -lt 30 ]; then wait_s=30; else wait_s=5; fi
  echo "${wait_s} 秒後重啟…"
  sleep "$wait_s"
done
