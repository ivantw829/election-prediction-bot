# 縣市長選舉結果預測機器人

[![test](https://github.com/ivantw829/election-prediction-bot/actions/workflows/test.yml/badge.svg)](https://github.com/ivantw829/election-prediction-bot/actions/workflows/test.yml)

縣市長選舉結果預測機器人是 Discord 機器人，讓伺服器成員在開票前用按鈕預測各縣市長的當選人，開票後由每個人自己按按鈕查看猜對幾個縣市與排名。內建資料是 2026 年九合一選舉 22 個縣市的候選人與當選結果，改成其他選舉只需要編輯兩個 Python 檔案。

## 功能

- 啟動後在指定頻道為每個縣市發一則預測訊息，每位候選人一顆按鈕，選錯可以直接改選，訊息上會顯示目前參與人數。
- 投票結果只有投票者自己看得到，不會在頻道裡洗版。
- 每則訊息附一顆「查看預測名單」按鈕，只有具「管理伺服器」或「管理員」權限的成員能用，名單太長時會改附文字檔。
- 開票後填入當選人並重啟，機器人會截止所有預測、停用候選人按鈕，再發一則「查看自己的成績」按鈕訊息，整個過程不會逐縣市公布，也不會提及任何人。成員按下按鈕後會看到自己猜對幾個縣市、命中率、排名與逐縣市的對錯，這則回覆同樣只有自己看得到。
- 管理員可以用 `/控制台` 在同一個面板裡查看狀態與各縣市人數、截止或開放預測、補發訊息、匯出 CSV、查看排行榜與各縣市猜對率，也能用 `/查詢成員` 查看或清除某位成員的預測。
- 投票紀錄存在 SQLite，重啟後按鈕仍然有效，也不會重複發送訊息。

## 運作流程

1. 預測模式：`results.py` 的 `WINNERS` 為空 `{}` 時，機器人發送各縣市的預測訊息供大家投票。
2. 截止：投票截止時間到了，管理員執行 `/截止預測`，按鈕會停用。
3. 結果模式：開票後在 `results.py` 填入所有縣市的當選人號次並重啟機器人，機器人會確認預測已截止，再發一則成績按鈕訊息，之後重啟也不會重發。

## 安裝

需要 Python 3.10 以上。

```bash
git clone https://github.com/ivantw829/election-prediction-bot.git
```

```bash
cd election-prediction-bot
```

```bash
python3 -m pip install -r requirements.txt
```

## 建立 Discord 機器人

1. 到 [Discord Developer Portal](https://discord.com/developers/applications) 建立應用程式，在 Bot 頁面按 Reset Token 取得 Token。這個機器人不需要開啟任何特權 Intent。
2. 在 OAuth2 → URL Generator 勾選 `bot` 與 `applications.commands` 兩個 scope，權限勾選「檢視頻道」「發送訊息」「嵌入連結」「讀取訊息歷史」，用產生的網址把機器人邀請到伺服器。
3. 在 Discord 的使用者設定 → 進階開啟開發者模式，對要發送預測訊息的頻道按右鍵，選「複製頻道 ID」。

## 設定

複製設定範本並填入 Token 與頻道 ID：

```bash
cp .env.example .env
```

```
DISCORD_TOKEN=你的機器人 Token
CHANNEL_ID=頻道 ID
```

也可以改用同名的環境變數，環境變數會優先於 `.env`。`.env` 已列在 `.gitignore`，請不要把 Token 提交到版本控制。

## 執行

直接在前景執行：

```bash
python3 bot.py
```

在 macOS 或 Linux 上可以用附帶的腳本在背景常駐執行，異常結束時會自動重啟，macOS 上還會用 `caffeinate` 防止電腦閒置睡眠。需要指定虛擬環境的 Python 時，可以設定 `PYTHON=.venv/bin/python`：

```bash
./start.sh
```

```bash
./stop.sh
```

Windows 上請直接執行 `python bot.py`，背景常駐可以改用工作排程器或 NSSM 這類服務管理工具。

也可以用 Docker 執行，`data/` 與 `logs/` 掛載到主機上，重建容器時投票紀錄不會遺失：

```bash
docker build -t election-prediction-bot .
```

```bash
docker run -d --name election-bot --restart on-failure --env-file .env -v "$PWD/data:/app/data" -v "$PWD/logs:/app/logs" election-prediction-bot
```

執行紀錄寫在 `logs/bot.log`。結束代碼的意義如下，`run.sh` 遇到 2 到 5 時不會重啟：

| 代碼 | 意義 |
| --- | --- |
| 0 | 正常關閉 |
| 1 | 執行時發生錯誤 |
| 2 | Token 無效 |
| 3 | 缺少特權 Intent |
| 4 | 已有另一個機器人在執行 |
| 5 | 設定錯誤（缺少 Token、頻道 ID 格式錯誤、候選人或當選人資料有誤） |

## 管理員控制台

輸入 `/控制台` 會開啟一個只有自己看得到的面板，上方顯示目前模式（預測或結果）、是否截止、發送頻道、預測訊息與成績按鈕訊息的發送狀態、參與人數、預測總數與機器人運作時間，下方依縣市列出參與人數。面板上的操作如下：

| 操作 | 說明 |
| --- | --- |
| 截止預測／開放預測 | 切換所有縣市的預測狀態，結果模式下不能重新開放 |
| 補發預測訊息 | 補發被刪除的預測訊息並更新現有訊息，只能在預測模式使用 |
| 重新整理 | 以最新資料重畫面板 |
| 匯出 CSV | 匯出所有人的預測 |
| 排行榜 | 結果模式下顯示前 15 名與各縣市的猜對率 |
| 發送成績按鈕 | 結果模式下更新成績按鈕訊息的人數，訊息被刪除時會重新發送 |
| 查看縣市名單 | 從選單挑一個縣市，查看每位候選人的預測名單 |
| 清除所有預測 | 刪除所有人的預測，按下後需要再確認一次，無法復原 |

面板大約 14 分鐘後失效，需要時重新輸入 `/控制台` 即可。候選人與當選人不在面板上修改，請編輯 `candidates.py` 與 `results.py` 後重啟機器人。

## 斜線指令

以下指令只有具「管理伺服器」權限的成員能使用，回覆只有執行者看得到。

| 指令 | 說明 |
| --- | --- |
| `/控制台` | 開啟管理員控制台 |
| `/查詢成員 成員` | 查看某位成員在各縣市的預測（結果模式下會標示對錯），並可在確認後清除他的所有預測 |
| `/截止預測` | 截止所有縣市的預測，候選人按鈕會停用 |
| `/開放預測` | 重新開放所有縣市的預測（結果模式下不能使用） |
| `/重新發送` | 補發被刪除的預測訊息，並更新現有訊息（結果模式下不會發送） |
| `/匯出預測` | 把所有人的預測匯出成 CSV 檔（UTF-8 含 BOM，可直接用 Excel 開啟） |

## 改成其他選舉

1. 編輯 `candidates.py` 的 `RACES`，每筆資料是 `(race_key, 縣市名稱, [(號次, 姓名, 政黨), ...])`，其中 `race_key` 只能用英文字母與數字且不可重複，每個選區 2 到 4 位候選人，如果選區數量不是 22，請一併修改 `validate()` 裡的檢查。
2. 把 `results.py` 改成 `WINNERS = {}`，機器人就會以預測模式啟動。
3. 開票後在 `WINNERS` 填入每個選區的當選人號次，格式是 `"race_key": (號次, "備註")`，備註可以留空。必須填滿所有選區，否則機器人會以代碼 5 結束。
4. 每次換選舉前，請先把舊的 `data/` 資料夾移走，否則舊的投票紀錄與截止狀態會沿用。

訊息標題與頁尾裡的「2026 九合一選舉」「縣市長」等文字寫在 `bot.py` 的 `build_embed` 與 `build_score_announcement`，需要時一併修改。

## 測試

測試不會連線到 Discord，而是用假的互動物件驗證投票、管理員名單、截止、匯出、結果模式、成績查詢與管理員控制台：

```bash
python3 test_bot.py
```

程式碼風格用 [Ruff](https://docs.astral.sh/ruff/) 檢查，設定寫在 `pyproject.toml`。每次推送到 GitHub 時，GitHub Actions 會在 Python 3.10 到 3.13 與 Windows 上跑測試並執行 Ruff：

```bash
ruff check .
```

## 資料與隱私

`data/predictions.db` 會儲存參與者的 Discord 使用者 ID、顯示名稱與預測內容，`logs/bot.log` 也會記錄投票者的名稱與 ID。這兩個資料夾與匯出的 CSV 都已列在 `.gitignore`，分享或公開專案前請再確認沒有一起上傳。

## 授權

本專案以 [MIT License](LICENSE) 授權。`candidates.py` 與 `results.py` 內的 2026 年選舉資料依公開報導與中央選舉委員會計票資料整理，實際當選名單與得票數以中央選舉委員會正式公告為準。
