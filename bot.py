"""2026 九合一縣市長最終結果預測投票機器人。

啟動後在指定頻道分別發送 22 則縣市長預測訊息，每則附候選人按鈕，
以及一個只有管理員能用的「查看預測名單」按鈕。管理員可用 /控制台 管理所有功能。
在 results.py 填入當選人並重啟後，會截止所有預測，並發送一則
「查看自己的成績」按鈕訊息（不會逐縣市公布、不會提及任何人）。
"""

import asyncio
import contextlib
import csv
import io
import logging
import os
import signal
import sqlite3
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

try:  # Unix
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

import discord
from discord import app_commands

from candidates import DPP, KMT, RACE_BY_KEY, RACES, validate
from results import WINNERS
from storage import Storage

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "logs"
DATA_DIR = BASE_DIR / "data"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_BAD_TOKEN = 2
EXIT_INTENTS = 3
EXIT_ALREADY_RUNNING = 4
EXIT_CONFIG = 5

UPDATE_DELAY = 3.0  # 投票後多久合併更新一次訊息上的人數（秒）
RETRY_DELAY = 60  # 頻道或發送失敗時多久重試（秒）
POST_INTERVAL = 1.0  # 每則新訊息之間的間隔（秒）
EMBED_DESC_LIMIT = 4000

NO_MENTIONS = discord.AllowedMentions.none()

log = logging.getLogger("election")


# ---------------------------------------------------------------------------
# 基礎工具
# ---------------------------------------------------------------------------
def setup_logging():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
    fh = RotatingFileHandler(LOG_DIR / "bot.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if sys.stdout.isatty():
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        root.addHandler(sh)

    def excepthook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        log.critical("未捕捉的例外", exc_info=(exc_type, exc, tb))

    sys.excepthook = excepthook


def load_env(path):
    """讀取 .env（KEY=VALUE），環境變數優先。"""
    values = {}
    try:
        with open(path, encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                    value = value[1:-1]
                values[key.strip()] = value
    except FileNotFoundError:
        log.warning("找不到 %s，改用環境變數", path)
    except OSError as e:
        log.error("讀取 %s 失敗：%s", path, e)
    for key in ("DISCORD_TOKEN", "CHANNEL_ID"):
        if os.environ.get(key):
            values[key] = os.environ[key]
    return values


def acquire_lock():
    """避免同時跑兩個機器人。成功回傳檔案物件，失敗回傳 None。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # 鎖定期間檔案必須保持開啟，所以不用 with
    f = open(DATA_DIR / "bot.lock", "a+")  # noqa: SIM115
    try:
        if fcntl is not None:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        return None
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    return f


def display_name(user):
    name = getattr(user, "display_name", None) or getattr(user, "name", None) or str(user.id)
    return str(name)[:100]


def is_admin(interaction):
    user = interaction.user
    if not isinstance(user, discord.Member):
        return False
    perms = user.guild_permissions
    return bool(perms.administrator or perms.manage_guild)


async def safe_send(interaction, content=None, *, embed=None, file=None, view=None, ephemeral=True):
    """回覆互動，處理所有可能的失敗情況，絕不拋例外。"""
    kwargs = {"ephemeral": ephemeral, "allowed_mentions": NO_MENTIONS}
    if view is not None:
        kwargs["view"] = view
    if content is not None:
        kwargs["content"] = content
    if embed is not None:
        kwargs["embed"] = embed
    if file is not None:
        kwargs["file"] = file
    try:
        if interaction.response.is_done():
            await interaction.followup.send(**kwargs)
        else:
            await interaction.response.send_message(**kwargs)
    except discord.InteractionResponded:
        try:
            await interaction.followup.send(**kwargs)
        except Exception as e:
            log.warning("followup 回覆失敗：%r", e)
    except discord.NotFound:
        log.warning("互動已過期或不存在，無法回覆（使用者 %s）", interaction.user)
    except discord.HTTPException as e:
        log.warning("回覆互動失敗：%s", e)
    except Exception:
        log.exception("回覆互動時發生未預期錯誤")


async def safe_defer(interaction):
    try:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True, thinking=True)
        return True
    except discord.InteractionResponded:
        return True
    except discord.NotFound:
        log.warning("互動已過期，無法 defer")
        return False
    except discord.HTTPException as e:
        log.warning("defer 失敗：%s", e)
        return False


# ---------------------------------------------------------------------------
# 訊息內容
# ---------------------------------------------------------------------------
def build_embed(race_key, count, closed):
    name, cands = RACE_BY_KEY[race_key]
    lines = [f"**{num} 號　{cname}**　｜　{party}" for num, cname, party in cands]
    if closed:
        tail = "🔒 預測已截止，感謝參與！"
    else:
        tail = "請按下方按鈕，選出你預測**會當選**的候選人。\n選錯了可以直接按另一位改選。"
    embed = discord.Embed(
        title=f"🗳️ {name}長　最終結果預測",
        description="\n".join(lines) + "\n\n" + tail,
        color=0xE74C3C if closed else 0x2ECC71,
    )
    embed.add_field(name="參與人數", value=f"👥 {count} 人", inline=True)
    embed.add_field(name="狀態", value="🔴 已截止" if closed else "🟢 開放預測中", inline=True)
    embed.set_footer(text="2026 九合一選舉｜縣市長最終結果預測")
    return embed


def build_admin_report(race_key, rows):
    """rows: [(user_id, user_name, candidate, updated_at)]。回傳 (embed, file 或 None)。"""
    name, cands = RACE_BY_KEY[race_key]
    groups = {num: [] for num, _, _ in cands}
    for uid, uname, cnum, _ts in rows:
        groups.setdefault(cnum, []).append((uid, uname))

    known = {num for num, _, _ in cands}
    sections = []
    text_sections = []
    summary = []
    for num, cname, party in cands:
        members = groups.get(num, [])
        header = f"**{num} 號 {cname}**（{party}）— {len(members)} 人"
        summary.append(header)
        body = (
            "\n".join(f"• <@{uid}>（{discord.utils.escape_markdown(uname)}）" for uid, uname in members)
            or "（尚無人預測）"
        )
        sections.append(header + "\n" + body)
        text_sections.append(
            f"{num} 號 {cname}（{party}）— {len(members)} 人\n"
            + ("\n".join(f"  - {uname} (ID: {uid})" for uid, uname in members) or "  （尚無人預測）")
        )
    for cnum, members in groups.items():
        if cnum not in known and members:
            header = f"**其他（號次 {cnum}）** — {len(members)} 人"
            summary.append(header)
            sections.append(header + "\n" + "\n".join(f"• <@{u}>" for u, _ in members))
            text_sections.append(
                f"其他（號次 {cnum}）— {len(members)} 人\n" + "\n".join(f"  - {n} (ID: {u})" for u, n in members)
            )

    embed = discord.Embed(title=f"📋 {name}長　預測名單", color=0x3498DB)
    embed.set_footer(text=f"共 {len(rows)} 人參與｜此訊息只有你看得到")
    desc = "\n\n".join(sections)
    if len(desc) <= EMBED_DESC_LIMIT:
        embed.description = desc
        return embed, None
    embed.description = "\n".join(summary) + "\n\n名單過長，完整名單請見附件。"
    text = f"{name}長 預測名單（共 {len(rows)} 人）\n\n" + "\n\n".join(text_sections) + "\n"
    file = discord.File(io.BytesIO(text.encode("utf-8")), filename=f"{race_key}_predictions.txt")
    return embed, file


def validate_winners():
    """WINNERS 為空代表尚未開票（預測模式）；有填就必須涵蓋全部縣市。"""
    if not WINNERS:
        return
    if set(WINNERS) != set(RACE_BY_KEY):
        raise ValueError("WINNERS 必須涵蓋全部 22 個縣市")
    for key, (num, _note) in WINNERS.items():
        if num not in {c[0] for c in RACE_BY_KEY[key][1]}:
            raise ValueError(f"{RACE_BY_KEY[key][0]} 當選人號次 {num} 不在候選人名單中")


def build_csv(rows):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["縣市", "號次", "候選人", "政黨", "使用者ID", "使用者名稱", "最後更新時間"])
    for race, uid, uname, cnum, ts in rows:
        race_name, cands = RACE_BY_KEY.get(race, (race, []))
        cand = next((c for c in cands if c[0] == cnum), (cnum, "?", "?"))
        writer.writerow(
            [
                race_name,
                cnum,
                cand[1],
                cand[2],
                str(uid),
                uname,
                datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"),
            ]
        )
    return buf.getvalue().encode("utf-8-sig")


# ---------------------------------------------------------------------------
# 按鈕
# ---------------------------------------------------------------------------
PARTY_STYLE = {KMT: discord.ButtonStyle.primary, DPP: discord.ButtonStyle.success}


class VoteButton(discord.ui.Button):
    def __init__(self, race_key, num, cname, party, disabled):
        super().__init__(
            label=f"{num}號 {cname}",
            style=PARTY_STYLE.get(party, discord.ButtonStyle.secondary),
            custom_id=f"vote:{race_key}:{num}",
            row=0,
            disabled=disabled,
        )
        self.race_key = race_key
        self.num = num

    async def callback(self, interaction):
        await handle_vote(interaction, self.race_key, self.num)


class AdminButton(discord.ui.Button):
    def __init__(self, race_key):
        super().__init__(
            label="查看預測名單（管理員）",
            emoji="📋",
            style=discord.ButtonStyle.secondary,
            custom_id=f"admin:{race_key}",
            row=1,
        )
        self.race_key = race_key

    async def callback(self, interaction):
        await handle_admin(interaction, self.race_key)


class RaceView(discord.ui.View):
    def __init__(self, race_key, closed=False):
        super().__init__(timeout=None)
        _, cands = RACE_BY_KEY[race_key]
        for num, cname, party in cands:
            self.add_item(VoteButton(race_key, num, cname, party, disabled=closed))
        self.add_item(AdminButton(race_key))

    async def on_error(self, interaction, error, item):
        log.error("按鈕 %s 處理失敗", getattr(item, "custom_id", item), exc_info=error)
        await safe_send(interaction, "⚠️ 發生錯誤，請稍後再試一次。")


async def handle_vote(interaction, race_key, num):
    bot = interaction.client
    race = RACE_BY_KEY.get(race_key)
    if race is None:
        await safe_send(interaction, "⚠️ 這個投票已失效。")
        return
    race_name, cands = race
    cand = next((c for c in cands if c[0] == num), None)
    if cand is None:
        await safe_send(interaction, "⚠️ 找不到這位候選人。")
        return
    try:
        if bot.storage.is_closed():
            await safe_send(interaction, "🔒 預測已截止，無法再投票或改選。")
            return
        prev, changed = bot.storage.vote(race_key, interaction.user.id, display_name(interaction.user), num)
    except sqlite3.Error:
        log.exception("寫入預測失敗（%s, %s）", race_key, interaction.user.id)
        await safe_send(interaction, "⚠️ 暫時無法記錄你的預測，請再按一次。")
        return

    cname = cand[1]
    if not changed:
        msg = f"你已經預測 **{num}號 {cname}** 會當選{race_name}長了。"
    elif prev is None:
        msg = f"✅ 已記錄！你預測 **{num}號 {cname}** 會當選{race_name}長。"
    else:
        old = next((c for c in cands if c[0] == prev), (prev, f"{prev}號", ""))
        msg = f"🔄 已改選！{race_name}長預測從 **{old[0]}號 {old[1]}** 改成 **{num}號 {cname}**。"
    log.info(
        "預測 %s | %s(%s) -> %s%s",
        race_name,
        display_name(interaction.user),
        interaction.user.id,
        cname,
        "" if changed else "（未變更）",
    )
    await safe_send(interaction, msg)
    if changed and prev is None:
        bot.schedule_refresh(race_key)


async def handle_admin(interaction, race_key):
    if race_key not in RACE_BY_KEY:
        await safe_send(interaction, "⚠️ 這個投票已失效。")
        return
    if not is_admin(interaction):
        await safe_send(interaction, "⛔ 只有具管理權限的成員可以查看預測名單。")
        return
    try:
        rows = interaction.client.storage.votes_for(race_key)
    except sqlite3.Error:
        log.exception("讀取預測名單失敗（%s）", race_key)
        await safe_send(interaction, "⚠️ 暫時無法讀取名單，請稍後再試。")
        return
    embed, file = build_admin_report(race_key, rows)
    await safe_send(interaction, embed=embed, file=file)


# ---------------------------------------------------------------------------
# 斜線指令
# ---------------------------------------------------------------------------
class SafeTree(app_commands.CommandTree):
    async def on_error(self, interaction, error):
        if isinstance(error, (app_commands.MissingPermissions, app_commands.CheckFailure)):
            await safe_send(interaction, "⛔ 你沒有權限使用這個指令。")
            return
        log.error("指令 %s 發生錯誤", getattr(interaction.command, "name", "?"), exc_info=error)
        await safe_send(interaction, "⚠️ 指令執行失敗，請稍後再試。")


async def do_set_closed(bot, closed, actor):
    """截止或開放預測並更新所有訊息，回傳要回覆給管理員的文字。"""
    if not closed and WINNERS:
        return "🏁 已進入結果模式（results.py 已填入當選人），無法重新開放預測。"
    try:
        bot.storage.set_closed(closed)
    except sqlite3.Error:
        log.exception("更新截止狀態失敗")
        return "⚠️ 無法更新狀態，請再試一次。"
    log.info("%s 將預測設為%s", actor, "截止" if closed else "開放")
    ok, failed = await bot.refresh_all(with_view=True)
    state = "🔒 已截止所有預測" if closed else "🟢 已重新開放所有預測"
    msg = f"{state}，已更新 {ok}/{len(RACES)} 則訊息。"
    if failed:
        msg += "\n更新失敗：" + "、".join(failed) + "（可用「補發預測訊息」補發）"
    return msg


async def do_repost(bot):
    """補發被刪除的預測訊息，回傳要回覆給管理員的文字。"""
    if WINNERS:
        return "🏁 開票結果已公布，預測已結束，不再發送預測訊息。"
    try:
        channel = await bot.resolve_channel()
    except ChannelError as e:
        return f"⚠️ {e}"
    ok, failed = await bot.ensure_messages(channel)
    msg = f"✅ {ok}/{len(RACES)} 則訊息已就緒。"
    if failed:
        msg += "\n失敗：" + "、".join(failed) + "（詳見 logs/bot.log）"
    return msg


def make_export(storage):
    """回傳 (筆數, discord.File)。"""
    rows = storage.all_votes()
    data = build_csv(rows)
    file = discord.File(io.BytesIO(data), filename=f"predictions_{datetime.now():%Y%m%d_%H%M%S}.csv")
    return len(rows), file


async def _set_closed(interaction, closed):
    if not is_admin(interaction):
        await safe_send(interaction, "⛔ 只有具管理權限的成員可以使用這個指令。")
        return
    if not await safe_defer(interaction):
        return
    msg = await do_set_closed(interaction.client, closed, display_name(interaction.user))
    await safe_send(interaction, msg)


@app_commands.command(name="截止預測", description="截止所有縣市長預測，按鈕將停用（管理員）")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def cmd_close(interaction: discord.Interaction):
    await _set_closed(interaction, True)


@app_commands.command(name="開放預測", description="重新開放所有縣市長預測（管理員）")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def cmd_open(interaction: discord.Interaction):
    await _set_closed(interaction, False)


@app_commands.command(name="重新發送", description="補發被刪除的預測訊息並更新現有訊息（管理員）")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def cmd_repost(interaction: discord.Interaction):
    if not is_admin(interaction):
        await safe_send(interaction, "⛔ 只有具管理權限的成員可以使用這個指令。")
        return
    if WINNERS:
        await safe_send(interaction, await do_repost(interaction.client))
        return
    if not await safe_defer(interaction):
        return
    await safe_send(interaction, await do_repost(interaction.client))


@app_commands.command(name="匯出預測", description="匯出所有人的預測為 CSV 檔（管理員）")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def cmd_export(interaction: discord.Interaction):
    if not is_admin(interaction):
        await safe_send(interaction, "⛔ 只有具管理權限的成員可以使用這個指令。")
        return
    if not await safe_defer(interaction):
        return
    try:
        count, file = make_export(interaction.client.storage)
    except sqlite3.Error:
        log.exception("匯出失敗")
        await safe_send(interaction, "⚠️ 暫時無法讀取資料，請稍後再試。")
        return
    await safe_send(interaction, f"📊 共 {count} 筆預測。", file=file)


# ---------------------------------------------------------------------------
# 查看自己的成績
# ---------------------------------------------------------------------------
SCORE_KEY = "score"  # messages 表中成績按鈕訊息的 key


def compute_scores(all_rows):
    """all_rows: [(race, user_id, user_name, candidate, updated_at)]。回傳 {user_id: (猜對數, 預測數)}。"""
    scores = {}
    for race, uid, _n, cnum, _t in all_rows:
        if race not in WINNERS:
            continue
        right, total = scores.get(uid, (0, 0))
        scores[uid] = (right + (1 if cnum == WINNERS[race][0] else 0), total + 1)
    return scores


def build_score_announcement(all_rows):
    scores = compute_scores(all_rows)
    embed = discord.Embed(
        title="🏁 2026 縣市長預測　成績查詢",
        description=(
            "22 縣市開票結果已全部公布！\n按下方按鈕查看**你自己**猜對了幾個縣市、排名第幾。\n（結果只有你自己看得到）"
        ),
        color=0xF1C40F,
    )
    embed.add_field(name="參與人數", value=f"👥 {len(scores)} 人", inline=True)
    embed.add_field(name="預測總數", value=f"🗳️ {sum(t for _, t in scores.values())} 筆", inline=True)
    embed.set_footer(text="結果以中央選舉委員會正式公告為準")
    return embed


def build_personal_score(user_id, all_rows):
    scores = compute_scores(all_rows)
    mine = {race: cnum for race, uid, _n, cnum, _t in all_rows if uid == user_id}
    if user_id not in scores:
        embed = discord.Embed(
            title="📊 你的預測成績",
            description="你這次沒有參與任何縣市長預測喔！",
            color=0x95A5A6,
        )
        return embed
    right, total = scores[user_id]
    rank = 1 + sum(1 for r, _t in scores.values() if r > right)
    lines = []
    for key, name, cands in RACES:
        win_num = WINNERS[key][0]
        winner = next(c for c in cands if c[0] == win_num)
        if key not in mine:
            lines.append(f"➖ {name}：未預測（當選 {winner[1]}）")
            continue
        guess = next((c for c in cands if c[0] == mine[key]), (mine[key], f"{mine[key]}號", ""))
        if mine[key] == win_num:
            lines.append(f"✅ {name}：{guess[1]}")
        else:
            lines.append(f"❌ {name}：你猜 {guess[1]}，當選 {winner[1]}")
    rate = right / total * 100 if total else 0
    embed = discord.Embed(
        title="📊 你的預測成績",
        description=(
            f"**猜對 {right} / {total} 個縣市**（命中率 {rate:.0f}%）\n"
            f"在 {len(scores)} 位參與者中排名 **第 {rank} 名**（同分並列）\n\n" + "\n".join(lines)
        ),
        color=0x2ECC71 if total and right / total >= 0.5 else 0xE67E22,
    )
    embed.set_footer(text="只有你看得到這則訊息｜結果以中選會正式公告為準")
    return embed


class ScoreView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="查看自己的成績", emoji="📊", style=discord.ButtonStyle.primary, custom_id="score:self")
    async def show_score(self, interaction, _button):
        try:
            rows = interaction.client.storage.all_votes()
        except sqlite3.Error:
            log.exception("讀取成績失敗（%s）", interaction.user.id)
            await safe_send(interaction, "⚠️ 暫時無法讀取成績，請稍後再按一次。")
            return
        embed = build_personal_score(interaction.user.id, rows)
        log.info("查詢成績 | %s(%s)", display_name(interaction.user), interaction.user.id)
        await safe_send(interaction, embed=embed)

    async def on_error(self, interaction, error, item):
        log.error("成績按鈕處理失敗", exc_info=error)
        await safe_send(interaction, "⚠️ 發生錯誤，請稍後再試一次。")


# ---------------------------------------------------------------------------
# 管理員控制台
# ---------------------------------------------------------------------------
PANEL_TIMEOUT = 840  # 互動 token 15 分鐘後失效，面板提早停用


def _columns(lines, n=3):
    size = -(-len(lines) // n)
    return [lines[i : i + size] for i in range(0, len(lines), size)]


def build_panel_embed(bot):
    st = bot.storage
    closed = st.is_closed()
    counts = st.counts_by_race()
    participants, total = st.vote_totals()
    messages = st.all_messages()
    posted = sum(1 for key, _, _ in RACES if key in messages)
    lines = [
        "**模式**：" + ("🏁 結果模式（results.py 已填入當選人）" if WINNERS else "🗳️ 預測模式"),
        "**預測**：" + ("🔴 已截止" if closed else "🟢 開放預測中"),
        f"**頻道**：<#{bot.channel_id}>",
        f"**預測訊息**：{posted}/{len(RACES)} 則已發送",
    ]
    if WINNERS:
        lines.append("**成績按鈕訊息**：" + ("✅ 已發送" if SCORE_KEY in messages else "⚠️ 尚未發送"))
    lines.append(f"**參與人數**：👥 {participants} 人　｜　**預測總數**：🗳️ {total} 筆")
    started = getattr(bot, "started_at", None)
    if started:
        mins = int((datetime.now() - started).total_seconds() // 60)
        lines.append(f"**已運作**：{mins // 1440} 天 {mins // 60 % 24} 小時 {mins % 60} 分")
    embed = discord.Embed(title="🛠️ 管理員控制台", description="\n".join(lines), color=0x9B59B6)
    rows = [f"{name}　{counts.get(key, 0)} 人" for key, name, _ in RACES]
    for i, col in enumerate(_columns(rows)):
        embed.add_field(name="各縣市人數" if i == 0 else "​", value="\n".join(col), inline=True)
    embed.set_footer(text="候選人與當選人請編輯 candidates.py／results.py 後重啟機器人｜面板約 14 分鐘後失效")
    return embed


def build_leaderboard(all_rows, limit=15):
    scores = compute_scores(all_rows)
    embed = discord.Embed(title="🏆 預測排行榜", color=0xF1C40F)
    embed.set_footer(text="只有你看得到這則訊息")
    if not scores:
        embed.description = "目前沒有任何可計分的預測。"
        return embed
    names = {uid: uname for _r, uid, uname, _c, _t in all_rows}
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1][0], kv[1][1], kv[0]))
    lines = []
    for uid, (right, total) in ordered[:limit]:
        rank = 1 + sum(1 for r, _t in scores.values() if r > right)
        lines.append(
            f"**第 {rank} 名**　<@{uid}>（{discord.utils.escape_markdown(names.get(uid, '?'))}）　猜對 {right}/{total}"
        )
    avg = sum(r for r, _t in scores.values()) / len(scores)
    embed.description = (
        f"共 {len(scores)} 人參與，平均猜對 {avg:.1f} 個縣市。顯示前 {min(limit, len(scores))} 名（同分並列）。\n\n"
        + "\n".join(lines)
    )[:EMBED_DESC_LIMIT]
    per = {}
    for race, _u, _n, cnum, _t in all_rows:
        if race in WINNERS:
            r, t = per.get(race, (0, 0))
            per[race] = (r + (1 if cnum == WINNERS[race][0] else 0), t + 1)
    acc = []
    for key, name, _ in RACES:
        r, t = per.get(key, (0, 0))
        acc.append(f"{name}　{r}/{t}（{r / t * 100:.0f}%）" if t else f"{name}　無人預測")
    for i, col in enumerate(_columns(acc, 2)):
        embed.add_field(name="各縣市猜對率" if i == 0 else "​", value="\n".join(col), inline=True)
    return embed


def build_member_report(member, rows):
    """rows: [(race, candidate, updated_at)]。"""
    mine = {race: cnum for race, cnum, _t in rows}
    lines = []
    right = 0
    for key, name, cands in RACES:
        if key not in mine:
            lines.append(f"➖ {name}：未預測")
            continue
        guess = next((c for c in cands if c[0] == mine[key]), (mine[key], "?", ""))
        text = f"{name}：{guess[0]}號 {guess[1]}"
        if key in WINNERS:
            ok = mine[key] == WINNERS[key][0]
            right += ok
            lines.append(("✅ " if ok else "❌ ") + text)
        else:
            lines.append("🗳️ " + text)
    counted = sum(1 for key, _, _ in RACES if key in mine)
    head = (
        f"<@{member.id}>（{discord.utils.escape_markdown(display_name(member))}）預測了 {counted}/{len(RACES)} 個縣市"
    )
    if WINNERS and counted:
        head += f"，猜對 {right} 個"
    embed = discord.Embed(title="🔎 成員預測紀錄", description=head + "\n\n" + "\n".join(lines), color=0x3498DB)
    embed.set_footer(text="只有你看得到這則訊息")
    return embed


async def do_clear_all(bot, actor):
    try:
        n = bot.storage.clear_votes()
    except sqlite3.Error:
        log.exception("清除所有預測失敗")
        return "⚠️ 清除失敗，請稍後再試。"
    log.warning("%s 清除了所有預測（%d 筆）", actor, n)
    ok, _failed = await bot.refresh_all(with_view=False)
    return f"🗑️ 已清除 {n} 筆預測，預測訊息人數已更新 {ok}/{len(RACES)} 則。"


async def do_clear_member(bot, user_id, name, actor):
    try:
        races = bot.storage.delete_user_votes(user_id)
    except sqlite3.Error:
        log.exception("清除成員預測失敗（%s）", user_id)
        return "⚠️ 清除失敗，請稍後再試。"
    log.warning("%s 清除了 %s(%s) 的 %d 筆預測", actor, name, user_id, len(races))
    for key in races:
        if key in RACE_BY_KEY:
            bot.schedule_refresh(key)
    return f"🗑️ 已清除 {discord.utils.escape_markdown(name)} 的 {len(races)} 筆預測。"


async def _defer_update(interaction):
    """按鈕互動先 defer（之後再編輯原本的面板）。"""
    try:
        if not interaction.response.is_done():
            await interaction.response.defer()
        return True
    except discord.InteractionResponded:
        return True
    except discord.HTTPException as e:
        log.warning("defer 失敗：%s", e)
        return False


class PanelButton(discord.ui.Button):
    def __init__(self, handler, **kwargs):
        super().__init__(**kwargs)
        self.handler = handler

    async def callback(self, interaction):
        await self.handler(interaction)


class AdminOnlyView(discord.ui.View):
    async def interaction_check(self, interaction):
        if is_admin(interaction):
            return True
        await safe_send(interaction, "⛔ 只有具管理權限的成員可以使用控制台。")
        return False

    async def on_error(self, interaction, error, item):
        log.error("控制台元件 %s 處理失敗", getattr(item, "custom_id", item), exc_info=error)
        await safe_send(interaction, "⚠️ 發生錯誤，請稍後再試一次。")


class ConfirmView(AdminOnlyView):
    """危險操作的二次確認。action(interaction) 回傳結果文字。"""

    def __init__(self, action, confirm_label):
        super().__init__(timeout=60)
        self.action = action
        self.done = False
        self.add_item(PanelButton(self._confirm, label=confirm_label, emoji="⚠️", style=discord.ButtonStyle.danger))
        self.add_item(PanelButton(self._cancel, label="取消", style=discord.ButtonStyle.secondary))

    async def _confirm(self, interaction):
        if self.done:
            return
        self.done = True
        self.stop()
        try:
            await interaction.response.edit_message(content="⏳ 處理中…", view=None)
        except discord.HTTPException as e:
            log.warning("確認訊息更新失敗：%s", e)
        msg = await self.action(interaction)
        try:
            await interaction.edit_original_response(content=msg)
        except discord.HTTPException as e:
            log.warning("確認結果更新失敗：%s", e)
            await safe_send(interaction, msg)

    async def _cancel(self, interaction):
        self.done = True
        self.stop()
        try:
            await interaction.response.edit_message(content="已取消。", view=None)
        except discord.HTTPException:
            pass


class AdminPanel(AdminOnlyView):
    def __init__(self, bot):
        super().__init__(timeout=PANEL_TIMEOUT)
        self.bot = bot
        self.origin = None  # 最近一次可以編輯這個面板的互動
        closed = bot.storage.is_closed()
        results = bool(WINNERS)
        B = discord.ButtonStyle
        if closed:
            self.add_item(
                PanelButton(self.on_toggle, label="開放預測", emoji="🟢", style=B.success, row=0, disabled=results)
            )
        else:
            self.add_item(PanelButton(self.on_toggle, label="截止預測", emoji="🔒", style=B.danger, row=0))
        self.add_item(
            PanelButton(self.on_repost, label="補發預測訊息", emoji="📨", style=B.secondary, row=0, disabled=results)
        )
        self.add_item(PanelButton(self.on_refresh, label="重新整理", emoji="🔄", style=B.secondary, row=0))
        self.add_item(PanelButton(self.on_export, label="匯出 CSV", emoji="📊", style=B.primary, row=1))
        self.add_item(
            PanelButton(self.on_leaderboard, label="排行榜", emoji="🏆", style=B.primary, row=1, disabled=not results)
        )
        self.add_item(
            PanelButton(self.on_score, label="發送成績按鈕", emoji="📣", style=B.primary, row=1, disabled=not results)
        )
        select = discord.ui.Select(
            placeholder="📋 查看某個縣市的預測名單…",
            options=[discord.SelectOption(label=f"{name}長", value=key) for key, name, _ in RACES],
            row=2,
        )
        select.callback = self._make_select_callback(select)
        self.add_item(select)
        self.add_item(PanelButton(self.on_clear, label="清除所有預測", emoji="🗑️", style=B.danger, row=3))

    def _make_select_callback(self, select):
        async def callback(interaction):
            await handle_admin(interaction, select.values[0])

        return callback

    async def _redraw(self, interaction):
        """在已 defer 的按鈕互動上，以最新狀態重畫面板。"""
        try:
            embed = build_panel_embed(self.bot)
            view = AdminPanel(self.bot)
        except sqlite3.Error:
            log.exception("重畫控制台失敗")
            return
        view.origin = interaction
        self.stop()
        try:
            await interaction.edit_original_response(embed=embed, view=view)
        except discord.HTTPException as e:
            log.warning("更新控制台失敗：%s", e)

    async def on_timeout(self):
        if self.origin is None:
            return
        try:
            await self.origin.edit_original_response(content="⌛ 控制台已逾時，請重新輸入 /控制台。", view=None)
        except discord.HTTPException:
            pass

    async def on_toggle(self, interaction):
        if not await _defer_update(interaction):
            return
        closed = not self.bot.storage.is_closed()
        msg = await do_set_closed(self.bot, closed, display_name(interaction.user))
        await self._redraw(interaction)
        await safe_send(interaction, msg)

    async def on_repost(self, interaction):
        if not await _defer_update(interaction):
            return
        msg = await do_repost(self.bot)
        await self._redraw(interaction)
        await safe_send(interaction, msg)

    async def on_refresh(self, interaction):
        if await _defer_update(interaction):
            await self._redraw(interaction)

    async def on_export(self, interaction):
        if not await safe_defer(interaction):
            return
        try:
            count, file = make_export(self.bot.storage)
        except sqlite3.Error:
            log.exception("匯出失敗")
            await safe_send(interaction, "⚠️ 暫時無法讀取資料，請稍後再試。")
            return
        await safe_send(interaction, f"📊 共 {count} 筆預測。", file=file)

    async def on_leaderboard(self, interaction):
        try:
            rows = self.bot.storage.all_votes()
        except sqlite3.Error:
            log.exception("讀取排行榜失敗")
            await safe_send(interaction, "⚠️ 暫時無法讀取資料，請稍後再試。")
            return
        await safe_send(interaction, embed=build_leaderboard(rows))

    async def on_score(self, interaction):
        if not await _defer_update(interaction):
            return
        try:
            channel = await self.bot.resolve_channel()
            msg = await self.bot.post_score_message(channel)
        except ChannelError as e:
            msg = f"⚠️ {e}"
        await self._redraw(interaction)
        await safe_send(interaction, msg)

    async def on_clear(self, interaction):
        try:
            _p, total = self.bot.storage.vote_totals()
        except sqlite3.Error:
            total = "?"
        actor = display_name(interaction.user)

        async def action(_interaction):
            return await do_clear_all(self.bot, actor)

        await safe_send(
            interaction,
            f"⚠️ 確定要清除**所有人**的 {total} 筆預測嗎？此動作無法復原，建議先匯出 CSV。",
            view=ConfirmView(action, "確定清除全部"),
        )


class MemberView(AdminOnlyView):
    def __init__(self, bot, member, has_votes):
        super().__init__(timeout=PANEL_TIMEOUT)
        self.bot = bot
        self.member = member
        self.add_item(
            PanelButton(
                self.on_clear,
                label="清除此成員的所有預測",
                emoji="🗑️",
                style=discord.ButtonStyle.danger,
                disabled=not has_votes,
            )
        )

    async def on_clear(self, interaction):
        member = self.member
        actor = display_name(interaction.user)

        async def action(_interaction):
            return await do_clear_member(self.bot, member.id, display_name(member), actor)

        await safe_send(
            interaction,
            f"⚠️ 確定要清除 {discord.utils.escape_markdown(display_name(member))} 的所有預測嗎？此動作無法復原。",
            view=ConfirmView(action, "確定清除"),
        )


@app_commands.command(name="控制台", description="開啟管理員控制台：狀態、截止、補發、匯出、排行榜（管理員）")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def cmd_panel(interaction: discord.Interaction):
    if not is_admin(interaction):
        await safe_send(interaction, "⛔ 只有具管理權限的成員可以使用這個指令。")
        return
    bot = interaction.client
    try:
        embed = build_panel_embed(bot)
        view = AdminPanel(bot)
    except sqlite3.Error:
        log.exception("開啟控制台失敗")
        await safe_send(interaction, "⚠️ 暫時無法讀取資料，請稍後再試。")
        return
    view.origin = interaction
    await safe_send(interaction, embed=embed, view=view)


@app_commands.command(name="查詢成員", description="查看某位成員的預測紀錄，必要時可清除（管理員）")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.rename(member="成員")
@app_commands.describe(member="要查詢的成員")
async def cmd_member(interaction: discord.Interaction, member: discord.Member):
    if not is_admin(interaction):
        await safe_send(interaction, "⛔ 只有具管理權限的成員可以使用這個指令。")
        return
    try:
        rows = interaction.client.storage.votes_by_user(member.id)
    except sqlite3.Error:
        log.exception("查詢成員失敗（%s）", member.id)
        await safe_send(interaction, "⚠️ 暫時無法讀取資料，請稍後再試。")
        return
    await safe_send(
        interaction,
        embed=build_member_report(member, rows),
        view=MemberView(interaction.client, member, bool(rows)),
    )


COMMANDS = [cmd_panel, cmd_member, cmd_close, cmd_open, cmd_repost, cmd_export]


# ---------------------------------------------------------------------------
# 機器人本體
# ---------------------------------------------------------------------------
class ChannelError(Exception):
    pass


class ElectionBot(discord.Client):
    def __init__(self, storage, channel_id):
        intents = discord.Intents.default()
        super().__init__(intents=intents, allowed_mentions=NO_MENTIONS)
        self.tree = SafeTree(self)
        self.storage = storage
        self.channel_id = channel_id
        self._pending = {}
        self._startup_task = None
        self._synced = False
        self._results_closed_done = False
        self._post_lock = asyncio.Lock()
        self.started_at = datetime.now()

    async def setup_hook(self):
        for key, _, _ in RACES:
            self.add_view(RaceView(key, closed=False))
        self.add_view(ScoreView())
        for cmd in COMMANDS:
            self.tree.add_command(cmd)
        log.info("已註冊 %d 組持久化按鈕與 %d 個指令", len(RACES), len(COMMANDS))

    async def on_ready(self):
        log.info("已登入：%s（ID %s），伺服器數 %d", self.user, self.user.id, len(self.guilds))
        # on_ready 在重連後可能再次觸發，啟動流程只跑一次
        if self._startup_task is None:
            self._startup_task = asyncio.create_task(self._startup_routine())

    async def on_disconnect(self):
        log.warning("與 Discord 連線中斷，等待自動重連…")

    async def on_resumed(self):
        log.info("已恢復與 Discord 的連線")

    async def on_error(self, event_method, *args, **kwargs):
        log.exception("事件 %s 發生未處理錯誤", event_method)

    async def close(self):
        for task in list(self._pending.values()):
            task.cancel()
        if self._startup_task and not self._startup_task.done():
            self._startup_task.cancel()
        await super().close()

    # ----- 啟動流程 -----
    async def _startup_routine(self):
        attempt = 0
        while not self.is_closed():
            attempt += 1
            try:
                channel = await self.resolve_channel()
                if not self._synced:
                    await self._sync_commands(channel.guild)
                if WINNERS:
                    if await self._results_mode(channel, attempt):
                        return
                    await asyncio.sleep(RETRY_DELAY)
                    continue
                ok, failed = await self.ensure_messages(channel)
                if not failed:
                    log.info("✅ 全部 %d 則預測訊息已就緒（第 %d 次嘗試）", ok, attempt)
                    return
                log.warning("%d 則失敗：%s，%d 秒後重試", len(failed), "、".join(failed), RETRY_DELAY)
            except asyncio.CancelledError:
                raise
            except ChannelError as e:
                log.error("%s；%d 秒後重試", e, RETRY_DELAY)
            except Exception:
                log.exception("啟動流程失敗，%d 秒後重試", RETRY_DELAY)
            await asyncio.sleep(RETRY_DELAY)

    async def _results_mode(self, channel, attempt):
        """開票結果模式：截止預測（只編輯原訊息、停用按鈕），再發一則「查看自己的成績」按鈕訊息。

        不會逐縣市公布結果，也不會提及任何人。完成回傳 True。
        """
        if not self._results_closed_done and self.storage.is_closed() and self.storage.get_message(SCORE_KEY):
            # 先前已截止且成績訊息已發過：不必再編輯舊訊息，也不會重發
            self._results_closed_done = True
            log.info("預測已截止且成績按鈕先前已發送，本次不發送任何訊息")
            return True
        if not self._results_closed_done:
            self.storage.set_closed(True)
            ok, _failed = await self.refresh_all(with_view=True)
            self._results_closed_done = True
            log.info("預測已截止，原預測訊息更新 %d/%d 則（未重新發送）", ok, len(RACES))
        if await self.ensure_score_message(channel):
            log.info("✅ 開票結果模式完成（第 %d 次嘗試）", attempt)
            return True
        return False

    async def ensure_score_message(self, channel):
        """發送「查看自己的成績」按鈕訊息，只發一次。成功或已發過回傳 True。"""
        try:
            if self.storage.get_message(SCORE_KEY):
                log.info("成績按鈕訊息先前已發送，略過")
                return True
            msg = await channel.send(
                embed=build_score_announcement(self.storage.all_votes()),
                view=ScoreView(),
                allowed_mentions=NO_MENTIONS,
            )
            self.storage.set_message(SCORE_KEY, channel.id, msg.id)
            log.info("✅ 已發送成績按鈕訊息 %s", msg.id)
            return True
        except asyncio.CancelledError:
            raise
        except discord.HTTPException as e:
            log.error("發送成績按鈕訊息失敗：%s", e)
        except sqlite3.Error:
            log.exception("發送成績按鈕訊息時資料庫錯誤")
        except Exception:
            log.exception("發送成績按鈕訊息時未預期錯誤")
        return False

    async def post_score_message(self, channel):
        """控制台用：成績按鈕訊息還在就更新人數，被刪除了就重發。回傳結果文字。"""
        stored = self.storage.get_message(SCORE_KEY)
        if stored:
            ch_id, mid = stored
            try:
                ch = self.get_channel(ch_id) or await self.fetch_channel(ch_id)
                await ch.get_partial_message(mid).edit(
                    embed=build_score_announcement(self.storage.all_votes()), view=ScoreView()
                )
                return "✅ 成績按鈕訊息仍在，已更新參與人數。"
            except discord.NotFound:
                log.warning("成績按鈕訊息 %s 已被刪除，重新發送", mid)
                self.storage.delete_message(SCORE_KEY)
            except discord.HTTPException as e:
                return f"⚠️ 更新成績按鈕訊息失敗：{e}"
        if await self.ensure_score_message(channel):
            return "📣 已發送成績按鈕訊息。"
        return "⚠️ 發送成績按鈕訊息失敗，詳見 logs/bot.log。"

    async def _sync_commands(self, guild):
        if guild is None:
            return
        try:
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            self._synced = True
            log.info("已同步 %d 個斜線指令到伺服器 %s", len(synced), guild.name)
        except discord.Forbidden:
            self._synced = True  # 權限問題重試也沒用
            log.warning("無法同步斜線指令（邀請機器人時可能沒勾 applications.commands）。按鈕功能不受影響。")
        except discord.HTTPException as e:
            log.warning("同步斜線指令失敗：%s（下次重試）", e)

    async def resolve_channel(self):
        channel = self.get_channel(self.channel_id)
        if channel is None:
            try:
                channel = await self.fetch_channel(self.channel_id)
            except discord.NotFound:
                raise ChannelError(f"找不到頻道 {self.channel_id}，請確認頻道 ID 正確且機器人已加入該伺服器") from None
            except discord.Forbidden:
                raise ChannelError(f"機器人沒有權限查看頻道 {self.channel_id}") from None
            except discord.HTTPException as e:
                raise ChannelError(f"取得頻道失敗：{e}") from None
        if not isinstance(channel, discord.abc.Messageable) or isinstance(channel, discord.abc.PrivateChannel):
            raise ChannelError(f"頻道 {self.channel_id} 類型為 {type(channel).__name__}，無法發送訊息")
        guild = getattr(channel, "guild", None)
        me = guild.me if guild else None
        if me is not None:
            perms = channel.permissions_for(me)
            send_ok = perms.send_messages_in_threads if isinstance(channel, discord.Thread) else perms.send_messages
            missing = []
            if not perms.view_channel:
                missing.append("檢視頻道")
            if not send_ok:
                missing.append("發送訊息")
            if not perms.embed_links:
                missing.append("嵌入連結")
            if not perms.read_message_history:
                missing.append("讀取訊息歷史")
            if missing:
                raise ChannelError(f"機器人在 #{channel} 缺少權限：" + "、".join(missing))
        return channel

    async def ensure_messages(self, channel):
        """確保 22 則訊息都存在；已存在的更新內容，不存在的補發。回傳 (成功數, 失敗縣市)。"""
        async with self._post_lock:
            try:
                closed = self.storage.is_closed()
            except sqlite3.Error:
                log.exception("讀取截止狀態失敗，預設為開放")
                closed = False
            ok = 0
            failed = []
            for key, name, _ in RACES:
                try:
                    posted = await self._ensure_one(channel, key, name, closed)
                    ok += 1
                    if posted:
                        await asyncio.sleep(POST_INTERVAL)
                except asyncio.CancelledError:
                    raise
                except discord.Forbidden as e:
                    log.error("%s：沒有權限（%s）", name, e)
                    failed.append(name)
                except discord.HTTPException as e:
                    log.error("%s：Discord API 錯誤（%s）", name, e)
                    failed.append(name)
                except sqlite3.Error:
                    log.exception("%s：資料庫錯誤", name)
                    failed.append(name)
                except Exception:
                    log.exception("%s：未預期錯誤", name)
                    failed.append(name)
            return ok, failed

    async def _ensure_one(self, channel, key, name, closed):
        stored = self.storage.get_message(key)
        embed = build_embed(key, self.storage.count(key), closed)
        if stored:
            ch_id, mid = stored
            if ch_id == channel.id:
                try:
                    await channel.get_partial_message(mid).edit(embed=embed, view=RaceView(key, closed))
                    log.info("%s：沿用既有訊息 %s", name, mid)
                    return False
                except discord.NotFound:
                    log.warning("%s：原訊息 %s 已被刪除，重新發送", name, mid)
            else:
                log.info("%s：頻道已變更，於新頻道發送", name)
        msg = await channel.send(embed=embed, view=RaceView(key, closed), allowed_mentions=NO_MENTIONS)
        try:
            self.storage.set_message(key, channel.id, msg.id)
        except sqlite3.Error:
            log.exception("%s：訊息已發送但無法記錄 ID（%s），重啟時可能重複發送", name, msg.id)
        log.info("%s：已發送訊息 %s", name, msg.id)
        return True

    # ----- 更新訊息 -----
    def schedule_refresh(self, key):
        task = self._pending.get(key)
        if task is not None and not task.done():
            return
        self._pending[key] = asyncio.create_task(self._delayed_refresh(key))

    async def _delayed_refresh(self, key):
        try:
            await asyncio.sleep(UPDATE_DELAY)
            self._pending.pop(key, None)
            await self.refresh_one(key, with_view=False)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("延遲更新 %s 失敗", key)

    async def refresh_one(self, key, with_view):
        name = RACE_BY_KEY[key][0]
        try:
            stored = self.storage.get_message(key)
            if not stored:
                log.warning("%s：尚無訊息紀錄，略過更新", name)
                return False
            ch_id, mid = stored
            closed = self.storage.is_closed()
            embed = build_embed(key, self.storage.count(key), closed)
            channel = self.get_channel(ch_id) or await self.fetch_channel(ch_id)
            kwargs = {"embed": embed}
            if with_view:
                kwargs["view"] = RaceView(key, closed)
            await channel.get_partial_message(mid).edit(**kwargs)
            return True
        except asyncio.CancelledError:
            raise
        except discord.NotFound:
            log.warning("%s：訊息或頻道已不存在，可用 /重新發送 補發", name)
        except discord.HTTPException as e:
            log.warning("%s：更新訊息失敗（%s）", name, e)
        except sqlite3.Error:
            log.exception("%s：更新時資料庫錯誤", name)
        except Exception:
            log.exception("%s：更新時未預期錯誤", name)
        return False

    async def refresh_all(self, with_view):
        async with self._post_lock:
            ok = 0
            failed = []
            for key, name, _ in RACES:
                if await self.refresh_one(key, with_view):
                    ok += 1
                else:
                    failed.append(name)
            return ok, failed


# ---------------------------------------------------------------------------
# 進入點
# ---------------------------------------------------------------------------
async def run_bot(storage, token, channel_id):
    loop = asyncio.get_running_loop()

    def loop_exception_handler(_loop, context):
        exc = context.get("exception")
        log.error("事件迴圈錯誤：%s", context.get("message"), exc_info=exc)

    loop.set_exception_handler(loop_exception_handler)

    bot = ElectionBot(storage, channel_id)
    stop = {"requested": False, "task": None}

    def request_stop(signame):
        if stop["requested"]:
            return
        stop["requested"] = True
        log.info("收到 %s，正在關閉機器人…", signame)
        stop["task"] = loop.create_task(bot.close())

    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError, RuntimeError):  # Windows 不支援
            loop.add_signal_handler(sig, request_stop, sig.name)

    try:
        async with bot:
            await bot.start(token, reconnect=True)
    except discord.LoginFailure:
        log.critical("Discord Token 無效，請確認 .env 裡的 DISCORD_TOKEN")
        return EXIT_BAD_TOKEN
    except discord.PrivilegedIntentsRequired:
        log.critical("需要在 Developer Portal 開啟特權 Intent")
        return EXIT_INTENTS
    except asyncio.CancelledError:
        if stop["requested"]:
            return EXIT_OK
        log.error("機器人被意外取消")
        return EXIT_ERROR
    except Exception:
        log.exception("機器人執行失敗")
        return EXIT_ERROR
    if stop["requested"]:
        log.info("機器人已正常關閉")
        return EXIT_OK
    log.error("機器人連線意外結束")
    return EXIT_ERROR


def main():
    setup_logging()
    log.info("===== 啟動預測機器人（PID %d，discord.py %s）=====", os.getpid(), discord.__version__)
    try:
        validate()
        validate_winners()
    except ValueError as e:
        log.critical("候選人資料錯誤：%s", e)
        return EXIT_CONFIG

    env = load_env(BASE_DIR / ".env")
    token = env.get("DISCORD_TOKEN", "").strip()
    if not token:
        log.critical("缺少 DISCORD_TOKEN")
        return EXIT_CONFIG
    try:
        channel_id = int(env.get("CHANNEL_ID", "").strip())
    except ValueError:
        log.critical("CHANNEL_ID 不是有效數字")
        return EXIT_CONFIG

    lock = acquire_lock()
    if lock is None:
        log.critical("已有另一個機器人在執行中（data/bot.lock 被占用），本次不啟動")
        return EXIT_ALREADY_RUNNING

    try:
        storage = Storage(DATA_DIR / "predictions.db")
    except (sqlite3.Error, OSError):
        log.exception("無法開啟資料庫")
        lock.close()
        return EXIT_ERROR

    try:
        return asyncio.run(run_bot(storage, token, channel_id))
    except KeyboardInterrupt:
        return EXIT_OK
    except Exception:
        log.exception("主程式發生未預期錯誤")
        return EXIT_ERROR
    finally:
        storage.close()
        try:
            lock.close()
        except OSError:
            pass
        log.info("===== 程序結束 =====")
        logging.shutdown()


if __name__ == "__main__":
    sys.exit(main())
