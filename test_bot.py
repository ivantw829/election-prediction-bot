"""離線測試：不連 Discord，用假互動物件驗證邏輯。執行：python3 test_bot.py"""

import asyncio
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import discord

import bot as B
from candidates import RACES, RACE_BY_KEY, validate
from storage import Storage

FAILS = []


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILS.append(msg)


class FakePerms:
    def __init__(self, admin):
        self.administrator = admin
        self.manage_guild = False


class FakeMember(discord.Member):
    # 繞過 discord.Member 的建構子，只提供測試需要的屬性
    def __init__(self, uid, name, admin=False):
        self._fake_id = uid
        self._fake_name = name
        self._fake_admin = admin

    id = property(lambda s: s._fake_id)
    display_name = property(lambda s: s._fake_name)
    name = property(lambda s: s._fake_name)
    guild_permissions = property(lambda s: FakePerms(s._fake_admin))

    def __str__(self):
        return self._fake_name


class FakeResponse:
    def __init__(self, parent, fail=None):
        self.parent = parent
        self._done = False
        self.fail = fail

    def is_done(self):
        return self._done

    async def send_message(self, **kw):
        if self.fail:
            raise self.fail
        self._done = True
        self.parent.sent.append(kw)

    async def defer(self, **kw):
        self._done = True

    async def edit_message(self, **kw):
        self._done = True
        self.parent.edits.append(kw)


class FakeFollowup:
    def __init__(self, parent):
        self.parent = parent

    async def send(self, **kw):
        self.parent.sent.append(kw)


class FakeInteraction:
    def __init__(self, client, user, fail=None):
        self.client = client
        self.user = user
        self.sent = []
        self.edits = []
        self.response = FakeResponse(self, fail)
        self.followup = FakeFollowup(self)
        self.command = None

    async def edit_original_response(self, **kw):
        self.edits.append(kw)

    @property
    def last(self):
        return self.sent[-1] if self.sent else {}


class FakeResp:
    status = 404
    reason = "Not Found"


async def main():
    print("[1] 候選人資料")
    validate()
    check(len(RACES) == 22, "共 22 個縣市")
    check(len(RACE_BY_KEY["hualien"][1]) == 3, "花蓮 3 位候選人")
    check(all(len(c) == 2 for k, _, c in RACES if k != "hualien"), "其他縣市各 2 位")

    tmp = Path(tempfile.mkdtemp())
    st = Storage(tmp / "t.db")
    client = B.ElectionBot(st, 123)
    refreshed = []
    client.schedule_refresh = lambda key: refreshed.append(key)

    print("[2] 按鈕結構")
    for key, name, cands in RACES:
        v = B.RaceView(key)
        ids = [i.custom_id for i in v.children]
        if len(ids) != len(cands) + 1 or len(set(ids)) != len(ids) or any(len(i) > 100 for i in ids):
            check(False, f"{name} 按鈕 custom_id 異常")
        if not v.is_persistent():
            check(False, f"{name} 不是持久化 view")
    check(True, "22 組 view 都是持久化且 custom_id 唯一")
    v = B.RaceView("taipei", closed=True)
    check(all(i.disabled for i in v.children if isinstance(i, B.VoteButton)), "截止時候選人按鈕停用")
    check(not v.children[-1].disabled, "截止時管理按鈕仍可用")
    e = B.build_embed("taipei", 5, False)
    check("沈伯洋" in e.description and "蔣萬安" in e.description, "embed 含候選人")
    check(len(e) < 6000, "embed 長度合法")

    print("[3] 投票流程")
    alice = FakeMember(1, "Alice")
    it = FakeInteraction(client, alice)
    await B.handle_vote(it, "taipei", 5)
    check("已記錄" in it.last.get("content", "") and it.last.get("ephemeral"), "首次投票成功（僅自己可見）")
    check(st.count("taipei") == 1, "人數 = 1")
    check(refreshed == ["taipei"], "觸發訊息人數更新")
    it = FakeInteraction(client, alice)
    await B.handle_vote(it, "taipei", 5)
    check("已經預測" in it.last.get("content", ""), "重複按同一人提示已選過")
    it = FakeInteraction(client, alice)
    await B.handle_vote(it, "taipei", 3)
    check("改選" in it.last.get("content", ""), "改選成功")
    check(st.count("taipei") == 1, "改選後人數仍 = 1")
    check(st.votes_for("taipei")[0][2] == 3, "資料庫記錄為 3 號")
    it = FakeInteraction(client, alice)
    await B.handle_vote(it, "nosuch", 1)
    check("失效" in it.last.get("content", ""), "未知縣市不崩潰")
    it = FakeInteraction(client, alice)
    await B.handle_vote(it, "taipei", 99)
    check("找不到" in it.last.get("content", ""), "未知號次不崩潰")

    print("[4] 管理員按鈕")
    bob = FakeMember(2, "Bob")
    it = FakeInteraction(client, bob)
    await B.handle_admin(it, "taipei")
    check("只有具管理權限" in it.last.get("content", ""), "非管理員被拒絕")
    admin = FakeMember(3, "Admin", admin=True)
    it = FakeInteraction(client, admin)
    await B.handle_admin(it, "taipei")
    emb = it.last.get("embed")
    check(emb is not None and "<@1>" in emb.description and it.last.get("ephemeral"), "管理員看到名單（僅自己可見）")
    check(it.last.get("allowed_mentions") is not None, "名單不會 @ 到人")
    rows = [(10_000_000_000_000_000 + i, f"使用者名稱很長很長{i}", 3 if i % 2 else 5, i) for i in range(500)]
    emb, f = B.build_admin_report("taipei", rows)
    check(f is not None and len(emb.description) <= 4096, "名單過長時改附檔案")
    emb, f = B.build_admin_report("taipei", [])
    check(f is None and "尚無人預測" in emb.description, "空名單正常顯示")

    print("[5] 截止")
    st.set_closed(True)
    it = FakeInteraction(client, bob)
    await B.handle_vote(it, "taipei", 5)
    check("已截止" in it.last.get("content", ""), "截止後不能投票")
    st.set_closed(False)
    check(not st.is_closed(), "重新開放")
    it = FakeInteraction(client, bob)
    await B._set_closed(it, True)
    check("只有具管理權限" in it.last.get("content", "") and not st.is_closed(), "非管理員不能截止")

    print("[6] 例外處理")
    it = FakeInteraction(client, bob, fail=discord.NotFound(FakeResp(), "Unknown interaction"))
    await B.handle_vote(it, "newtaipei", 1)
    check(True, "互動過期（NotFound）不崩潰")
    it = FakeInteraction(client, bob, fail=discord.HTTPException(FakeResp(), "boom"))
    await B.handle_admin(it, "taipei")
    check(True, "HTTPException 不崩潰")
    it = FakeInteraction(client, bob, fail=RuntimeError("x"))
    await B.safe_send(it, "hi")
    check(True, "未預期例外不崩潰")

    class BrokenStorage:
        def is_closed(self):
            raise sqlite3.OperationalError("database is locked")

        def votes_for(self, race):
            raise sqlite3.OperationalError("database is locked")

    client.storage = BrokenStorage()
    it = FakeInteraction(client, bob)
    await B.handle_vote(it, "taipei", 5)
    check("暫時無法記錄" in it.last.get("content", ""), "資料庫錯誤時友善提示")
    it = FakeInteraction(client, admin)
    await B.handle_admin(it, "taipei")
    check("暫時無法讀取" in it.last.get("content", ""), "讀名單資料庫錯誤時友善提示")
    client.storage = st

    print("[7] CSV 匯出與指令")
    data = B.build_csv(st.all_votes())
    check(data.startswith("﻿".encode()) and "沈伯洋".encode() in data, "CSV 含 BOM 與候選人")
    for cmd in B.COMMANDS:
        client.tree.add_command(cmd, override=True)
    payload = [c.to_dict(client.tree) for c in client.tree.get_commands()]
    check(len(payload) == 6, "6 個斜線指令可序列化")

    print("[8] 重啟後資料保留")
    st.set_message("taipei", 123, 456)
    st.close()
    st2 = Storage(tmp / "t.db")
    check(st2.get_message("taipei") == (123, 456) and st2.count("taipei") == 1, "重開資料庫後資料仍在")
    st2_messages_ok = st2.all_messages() == {"taipei": (123, 456)}
    st2.close()

    print("[9] 單一執行鎖與設定檔")
    saved_dir = B.DATA_DIR
    B.DATA_DIR = tmp / "lockdir"
    lock1 = B.acquire_lock()
    check(lock1 is not None, "取得執行鎖")
    if B.fcntl is not None:  # Windows 上被鎖定的位元組無法從其他 handle 讀取
        check((B.DATA_DIR / "bot.lock").read_text() == str(os.getpid()), "鎖定檔寫入 PID")
    check(B.acquire_lock() is None, "已有執行中的機器人時拒絕啟動")
    lock1.close()
    lock2 = B.acquire_lock()
    check(lock2 is not None, "前一個結束後可再次取得")
    lock2.close()
    B.DATA_DIR = saved_dir
    check(st2_messages_ok, "可一次讀取所有訊息 ID")
    envfile = tmp / "test.env"
    envfile.write_text('# 註解\nDISCORD_TOKEN="abc.def"\nCHANNEL_ID=42\n', encoding="utf-8")
    env = B.load_env(envfile)
    check(env.get("DISCORD_TOKEN") == "abc.def" and env.get("CHANNEL_ID") == "42", "讀取 .env（含引號與註解）")
    check(isinstance(B.load_env(tmp / "nosuch.env"), dict), "找不到 .env 不崩潰")

    print("[10] 開票結果模式")
    B.validate_winners()
    check(True, "當選人資料涵蓋 22 縣市且號次正確")
    saved_winners = dict(B.WINNERS)
    B.WINNERS.clear()
    try:
        B.validate_winners()
        check(True, "WINNERS 為空（預測模式）時驗證通過")
    except ValueError:
        check(False, "WINNERS 為空（預測模式）時驗證通過")
    B.WINNERS.update(saved_winners)

    class FakeMsg:
        def __init__(self, mid):
            self.id = mid

    class FakeChannel:
        id = 777

        def __init__(self):
            self.sent = []

        async def send(self, content=None, **kw):
            self.sent.append((content, kw))
            return FakeMsg(9000 + len(self.sent))

    st3 = Storage(tmp / "r.db")
    for uid in range(50):
        st3.vote("taipei", uid, f"u{uid}", 5 if uid % 2 else 3)
    client.storage = st3
    ch = FakeChannel()
    done = await client._results_mode(ch, 1)
    check(done and st3.is_closed(), "結果模式會截止預測")
    check(len(ch.sent) == 1, "結果模式只發 1 則訊息（不逐縣市公布）")
    content, kw = ch.sent[0]
    check(content is None and isinstance(kw.get("view"), B.ScoreView), "唯一訊息是成績按鈕")
    am = kw.get("allowed_mentions")
    check(am is not None and not am.users and not am.everyone and not am.roles, "不會提及任何人")
    check(st3.get_message(B.SCORE_KEY) == (777, 9001), "成績訊息 ID 已記錄")
    client2 = B.ElectionBot(st3, 777)
    ch2 = FakeChannel()
    check(await client2._results_mode(ch2, 1) and not ch2.sent, "重啟後不會重發")
    st3.close()
    client.storage = st

    print("[11] 查看自己的成績")
    allrows = [
        ("taipei", 1, "a", 5, 1),
        ("newtaipei", 1, "a", 1, 2),
        ("hualien", 1, "a", 3, 3),
        ("taipei", 2, "b", 5, 4),
        ("newtaipei", 2, "b", 3, 5),
    ]
    sc = B.compute_scores(allrows)
    check(sc == {1: (2, 3), 2: (2, 2)}, "成績計算正確")
    e = B.build_personal_score(1, allrows)
    check("猜對 2 / 3" in e.description and "第 1 名" in e.description, "個人成績與同分並列排名")
    check("❌ 新北市：你猜 蘇巧慧，當選 李四川" in e.description and "➖ 桃園市" in e.description, "逐縣市對錯與未預測")
    check(len(e.description) <= 4096, "個人成績長度合法")
    e = B.build_personal_score(999, allrows)
    check("沒有參與" in e.description, "未參與者提示")
    st4 = Storage(tmp / "s.db")
    st4.vote("taipei", 1, "Alice", 5)
    client.storage = st4
    v = B.ScoreView()
    check(v.is_persistent() and v.children[0].custom_id == "score:self", "成績按鈕為持久化")
    it = FakeInteraction(client, alice)
    await v.show_score.callback(it)
    check(it.last.get("ephemeral") and it.last.get("embed") is not None, "按鈕回覆只有自己看得到")
    client.storage = BrokenStorage()
    BrokenStorage.all_votes = lambda self: (_ for _ in ()).throw(sqlite3.OperationalError("locked"))
    it = FakeInteraction(client, alice)
    await v.show_score.callback(it)
    check("暫時無法讀取成績" in it.last.get("content", ""), "資料庫錯誤時友善提示")
    client.storage = st4
    e = B.build_score_announcement(allrows)
    check("2 人" in e.fields[0].value, "公告顯示參與人數")

    print("[12] 管理員控制台")
    st5 = Storage(tmp / "p.db")
    for uid in range(1, 6):
        st5.vote("taipei", uid, f"u{uid}", 5)
        st5.vote("newtaipei", uid, f"u{uid}", 1 if uid % 2 else 3)
    client.storage = st5
    check(st5.counts_by_race() == {"taipei": 5, "newtaipei": 5}, "各縣市人數統計")
    check(st5.vote_totals() == (5, 10), "參與人數與總筆數")
    check(
        st5.votes_by_user(1) == [(r, c, t) for r, c, t in st5.votes_by_user(1)] and len(st5.votes_by_user(1)) == 2,
        "可查詢單一成員",
    )
    e = B.build_panel_embed(client)
    check(
        "結果模式" in e.description and "👥 5 人" in e.description and "🗳️ 10 筆" in e.description,
        "控制台顯示模式與統計",
    )
    check(len(e.fields) == 3 and "台北市　5 人" in e.fields[0].value, "控制台顯示各縣市人數")
    check(len(e) < 6000, "控制台 embed 長度合法")
    saved_winners = dict(B.WINNERS)
    B.WINNERS.clear()
    e = B.build_panel_embed(client)
    check("預測模式" in e.description and "成績按鈕" not in e.description, "預測模式的控制台")
    v = B.AdminPanel(client)
    labels = {i.label: i for i in v.children if isinstance(i, discord.ui.Button)}
    check(not labels["補發預測訊息"].disabled and labels["排行榜"].disabled, "預測模式可補發、排行榜停用")
    B.WINNERS.update(saved_winners)
    v = B.AdminPanel(client)
    labels = {i.label: i for i in v.children if isinstance(i, discord.ui.Button)}
    check(labels["補發預測訊息"].disabled and not labels["排行榜"].disabled, "結果模式停用補發、可看排行榜")
    check(len(v.children) == 8 and any(isinstance(i, discord.ui.Select) for i in v.children), "8 個元件含縣市選單")
    check(len(next(i for i in v.children if isinstance(i, discord.ui.Select)).options) == 22, "選單列出 22 縣市")
    it = FakeInteraction(client, bob)
    check(
        await v.interaction_check(it) is False and "只有具管理權限" in it.last.get("content", ""),
        "非管理員不能操作控制台",
    )
    it = FakeInteraction(client, admin)
    check(await v.interaction_check(it) is True, "管理員可以操作控制台")

    it = FakeInteraction(client, admin)
    await v.on_toggle(it)
    check(st5.is_closed() and "已截止" in it.last.get("content", ""), "控制台截止預測")
    check(it.edits and isinstance(it.edits[-1].get("view"), B.AdminPanel), "截止後面板重畫")
    v2 = it.edits[-1]["view"]
    toggle = next(i for i in v2.children if isinstance(i, discord.ui.Button))
    check(toggle.label == "開放預測" and toggle.disabled, "結果模式下不能重新開放")
    it = FakeInteraction(client, admin)
    await B._set_closed(it, False)
    check("無法重新開放" in it.last.get("content", "") and st5.is_closed(), "/開放預測 在結果模式被擋下")

    it = FakeInteraction(client, admin)
    await v.on_leaderboard(it)
    lb = it.last.get("embed")
    check(lb is not None and "第 1 名" in lb.description and it.last.get("ephemeral"), "排行榜只有自己看得到")
    check("新北市　2/5（40%）" in "".join(f.value for f in lb.fields), "各縣市猜對率")
    big = [("taipei", 10**18 + i, "名" * 100, 5, i) for i in range(300)]
    check(len(B.build_leaderboard(big)) < 6000, "大量參與者時排行榜長度合法")
    it = FakeInteraction(client, admin)
    await v.on_export(it)
    check(it.last.get("file") is not None and "10 筆" in it.last.get("content", ""), "控制台匯出 CSV")

    member = FakeMember(1, "u1")
    e = B.build_member_report(member, st5.votes_by_user(1))
    check(
        "預測了 2/22" in e.description and "✅ 台北市：5號 蔣萬安" in e.description and "➖ 桃園市" in e.description,
        "成員預測紀錄",
    )
    e = B.build_member_report(FakeMember(99, "x"), [])
    check("預測了 0/22" in e.description, "沒預測的成員")

    refreshed.clear()
    it = FakeInteraction(client, admin)
    await v.on_clear(it)
    cv = it.last.get("view")
    check(isinstance(cv, B.ConfirmView) and "10 筆" in it.last.get("content", ""), "清除全部前要求確認")
    it = FakeInteraction(client, admin)
    await cv._cancel(it)
    check(st5.vote_totals() == (5, 10) and "已取消" in it.edits[-1].get("content", ""), "取消不會清除")
    msg = await B.do_clear_member(client, 1, "u1", "Admin")
    check(
        "2 筆" in msg and st5.vote_totals() == (4, 8) and sorted(refreshed) == ["newtaipei", "taipei"],
        "清除單一成員並更新人數",
    )
    mv = B.MemberView(client, member, False)
    check(mv.children[0].disabled, "沒有預測時清除按鈕停用")
    it = FakeInteraction(client, admin)
    await v.on_clear(it)
    cv = it.last.get("view")
    it = FakeInteraction(client, admin)
    await cv._confirm(it)
    check(st5.vote_totals() == (0, 0) and "已清除 8 筆" in it.edits[-1].get("content", ""), "確認後清除全部")
    it = FakeInteraction(client, admin)
    await cv._confirm(it)
    check(not it.edits, "重複按確認不會再執行")
    st5.close()

    print()
    if FAILS:
        print(f"❌ {len(FAILS)} 項失敗")
        return 1
    print("✅ 全部通過")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
