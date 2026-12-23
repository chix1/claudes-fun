"""SQLite-lagret. En anslutning som delas bakom ett lås; volymerna är små."""
import json
import os
import sqlite3
import threading
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS space (t INTEGER PRIMARY KEY, free INTEGER NOT NULL, total INTEGER);
CREATE TABLE IF NOT EXISTS snap (
  app TEXT, key TEXT, parent INTEGER, title TEXT, size INTEGER, files INTEGER, PRIMARY KEY (app, key));
CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY, t INTEGER, app TEXT, title TEXT, kind TEXT,
  before INTEGER, after INTEGER, files INTEGER, src TEXT);
CREATE INDEX IF NOT EXISTS posts_t ON posts (t);
CREATE TABLE IF NOT EXISTS events (
  app TEXT, id INTEGER, t REAL, dir TEXT, reason TEXT, hash TEXT, parent INTEGER, item INTEGER,
  season INTEGER, file_id TEXT, size INTEGER, source TEXT, PRIMARY KEY (app, id));
CREATE INDEX IF NOT EXISTS events_hash ON events (hash);
CREATE INDEX IF NOT EXISTS events_item ON events (app, item);
CREATE TABLE IF NOT EXISTS sleep (day TEXT, disk TEXT, asleep INTEGER, samples INTEGER, PRIMARY KEY (day, disk));
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""


class DB:
    def __init__(self, path):
        if os.path.dirname(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
        self.lock = threading.RLock()
        self.con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(SCHEMA)

    def all(self, sql, *args):
        with self.lock:
            return self.con.execute(sql, args).fetchall()

    def one(self, sql, *args):
        with self.lock:
            return self.con.execute(sql, args).fetchone()

    @contextmanager
    def tx(self):
        """Allt eller inget, så att ett avbrott aldrig ger en halv bokföring."""
        with self.lock:
            self.con.execute("BEGIN IMMEDIATE")
            try:
                yield self.con
            except BaseException:
                self.con.execute("ROLLBACK")
                raise
            self.con.execute("COMMIT")

    def get(self, k, default=None):
        row = self.one("SELECT v FROM meta WHERE k=?", k)
        return json.loads(row["v"]) if row else default

    def put(self, k, v):
        with self.lock:
            self.con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, json.dumps(v)))
