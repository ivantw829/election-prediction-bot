"""SQLite 儲存層：預測投票、訊息 ID、截止狀態。"""

import sqlite3
import threading
import time
from pathlib import Path


class Storage:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(
            str(self.path), timeout=30, check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=30000")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS votes (
                    race TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL,
                    candidate INTEGER NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (race, user_id)
                );
                CREATE TABLE IF NOT EXISTS messages (
                    race TEXT PRIMARY KEY,
                    channel_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

    def close(self):
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    # ---------- 投票 ----------
    def vote(self, race, user_id, user_name, candidate):
        """記錄預測。回傳 (先前選擇或 None, 是否有變更)。"""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    "SELECT candidate FROM votes WHERE race=? AND user_id=?",
                    (race, user_id),
                ).fetchone()
                prev = row["candidate"] if row else None
                if prev == candidate:
                    # 名稱可能改過，順便更新
                    self._conn.execute(
                        "UPDATE votes SET user_name=? WHERE race=? AND user_id=?",
                        (user_name, race, user_id),
                    )
                    self._conn.execute("COMMIT")
                    return prev, False
                self._conn.execute(
                    """INSERT INTO votes (race, user_id, user_name, candidate, updated_at)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(race, user_id) DO UPDATE SET
                         user_name=excluded.user_name,
                         candidate=excluded.candidate,
                         updated_at=excluded.updated_at""",
                    (race, user_id, user_name, candidate, time.time()),
                )
                self._conn.execute("COMMIT")
                return prev, True
            except BaseException:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    def count(self, race):
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM votes WHERE race=?", (race,)
            ).fetchone()
            return int(row["n"])

    def votes_for(self, race):
        """回傳 [(user_id, user_name, candidate, updated_at), ...]，依時間排序。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT user_id, user_name, candidate, updated_at FROM votes "
                "WHERE race=? ORDER BY updated_at",
                (race,),
            ).fetchall()
            return [tuple(r) for r in rows]

    def all_votes(self):
        with self._lock:
            rows = self._conn.execute(
                "SELECT race, user_id, user_name, candidate, updated_at FROM votes "
                "ORDER BY race, updated_at"
            ).fetchall()
            return [tuple(r) for r in rows]

    # ---------- 訊息 ----------
    def get_message(self, race):
        with self._lock:
            row = self._conn.execute(
                "SELECT channel_id, message_id FROM messages WHERE race=?", (race,)
            ).fetchone()
            return (row["channel_id"], row["message_id"]) if row else None

    def set_message(self, race, channel_id, message_id):
        with self._lock:
            self._conn.execute(
                """INSERT INTO messages (race, channel_id, message_id) VALUES (?, ?, ?)
                   ON CONFLICT(race) DO UPDATE SET
                     channel_id=excluded.channel_id, message_id=excluded.message_id""",
                (race, channel_id, message_id),
            )

    def delete_message(self, race):
        with self._lock:
            self._conn.execute("DELETE FROM messages WHERE race=?", (race,))

    # ---------- 截止狀態 ----------
    def is_closed(self):
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key='closed'"
            ).fetchone()
            return bool(row and row["value"] == "1")

    def set_closed(self, closed):
        with self._lock:
            self._conn.execute(
                """INSERT INTO settings (key, value) VALUES ('closed', ?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                ("1" if closed else "0",),
            )

    # ---------- 管理員控制台 ----------
    def counts_by_race(self):
        """回傳 {race: 人數}。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT race, COUNT(*) AS n FROM votes GROUP BY race"
            ).fetchall()
            return {r["race"]: int(r["n"]) for r in rows}

    def vote_totals(self):
        """回傳 (參與人數, 預測總筆數)。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(DISTINCT user_id) AS p, COUNT(*) AS n FROM votes"
            ).fetchone()
            return int(row["p"]), int(row["n"])

    def votes_by_user(self, user_id):
        """回傳 [(race, candidate, updated_at), ...]。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT race, candidate, updated_at FROM votes WHERE user_id=? ORDER BY race",
                (user_id,),
            ).fetchall()
            return [tuple(r) for r in rows]

    def delete_user_votes(self, user_id):
        """刪除某位成員的所有預測，回傳受影響的 race 清單。"""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                races = [
                    r["race"]
                    for r in self._conn.execute(
                        "SELECT race FROM votes WHERE user_id=?", (user_id,)
                    ).fetchall()
                ]
                self._conn.execute("DELETE FROM votes WHERE user_id=?", (user_id,))
                self._conn.execute("COMMIT")
                return races
            except BaseException:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    def clear_votes(self):
        """清除所有預測，回傳刪除筆數。"""
        with self._lock:
            cur = self._conn.execute("DELETE FROM votes")
            return cur.rowcount
