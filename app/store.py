# -*- coding: utf-8 -*-
"""SQLite 存储层：建库建表、旧库迁移与连接。

数据口径（v2）：
- 一条消息必须归属 group_id（群组ID）与 user_id（用户ID），名称（group_name / sender）仅作展示；
- 分析窗口、线索、人员研判全部按 (group_id, user_id) 隔离，不跨群组、不跨用户混合。
"""
import datetime
import os
import sqlite3

import config
import prompts

TABLES = """
CREATE TABLE IF NOT EXISTS batches(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  source TEXT DEFAULT '',
  sha256 TEXT DEFAULT '',
  imported_at TEXT DEFAULT '',
  msg_count INTEGER DEFAULT 0,
  group_count INTEGER DEFAULT 0,
  note TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id INTEGER NOT NULL,
  group_id TEXT NOT NULL DEFAULT '',
  group_name TEXT NOT NULL DEFAULT '',
  user_id TEXT NOT NULL DEFAULT '',
  sender TEXT DEFAULT '',
  phone TEXT DEFAULT '',
  region TEXT DEFAULT '',
  ts TEXT DEFAULT '',
  content TEXT NOT NULL,
  seq INTEGER DEFAULT 0,
  entities TEXT DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS windows(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id INTEGER NOT NULL,
  group_id TEXT NOT NULL DEFAULT '',
  group_name TEXT NOT NULL DEFAULT '',
  user_id TEXT NOT NULL DEFAULT '',
  sender TEXT DEFAULT '',
  idx INTEGER DEFAULT 0,
  total INTEGER DEFAULT 0,
  start_id INTEGER,
  end_id INTEGER,
  msg_ids TEXT DEFAULT '[]',
  msg_count INTEGER DEFAULT 0,
  chars INTEGER DEFAULT 0,
  text TEXT DEFAULT '',
  status TEXT DEFAULT 'pending',
  model TEXT DEFAULT '',
  err TEXT DEFAULT '',
  analyzed_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS findings(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  window_id INTEGER,
  batch_id INTEGER,
  group_id TEXT DEFAULT '',
  group_name TEXT DEFAULT '',
  user_id TEXT DEFAULT '',
  sender TEXT DEFAULT '',
  label TEXT DEFAULT '',
  sub_label TEXT DEFAULT '',
  severity TEXT DEFAULT '中',
  confidence REAL DEFAULT 0,
  summary TEXT DEFAULT '',
  reason TEXT DEFAULT '',
  elements TEXT DEFAULT '{}',
  evidence TEXT DEFAULT '[]',
  legal_refs TEXT DEFAULT '[]',
  next_steps TEXT DEFAULT '[]',
  roles TEXT DEFAULT '[]',
  model TEXT DEFAULT '',
  created_at TEXT DEFAULT '',
  evidence_ok INTEGER DEFAULT 1,
  review TEXT DEFAULT '',
  review_note TEXT DEFAULT '',
  reviewed_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS user_reports(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id INTEGER,
  group_id TEXT DEFAULT '',
  group_name TEXT DEFAULT '',
  user_id TEXT DEFAULT '',
  sender TEXT DEFAULT '',
  content TEXT DEFAULT '',
  model TEXT DEFAULT '',
  created_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT DEFAULT '',
  batch_id INTEGER,
  status TEXT DEFAULT 'running',
  total INTEGER DEFAULT 0,
  done INTEGER DEFAULT 0,
  message TEXT DEFAULT '',
  created_at TEXT DEFAULT '',
  finished_at TEXT DEFAULT ''
);
"""

INDEXES = """
CREATE INDEX IF NOT EXISTS idx_msg_bgu ON messages(batch_id, group_id, user_id, id);
CREATE INDEX IF NOT EXISTS idx_msg_batch ON messages(batch_id, id);
CREATE INDEX IF NOT EXISTS idx_win_bgu ON windows(batch_id, group_id, user_id);
CREATE INDEX IF NOT EXISTS idx_win_batch ON windows(batch_id, status);
CREATE INDEX IF NOT EXISTS idx_find_bgu ON findings(batch_id, group_id, user_id);
CREATE INDEX IF NOT EXISTS idx_urep_bgu ON user_reports(batch_id, group_id, user_id);
"""

LEGACY_NOTE = "数据结构已升级为按群组ID/用户ID隔离分析，请重新生成分析窗口并研判"
WIN_RULE_NOTE = "窗口划分规则已升级为按群组切分，请重新生成分析窗口并研判"


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


LOG_PATH = os.path.join(config.DATA_DIR, "app.log")


def log(msg, *args):
    """执行过程日志：打印到后端控制台，同步以 O_APPEND 原子追加到日志文件。"""
    line = "[%s] %s\n" % (now(), msg % args if args else msg)
    print(line, end="", flush=True)
    try:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        fd = os.open(LOG_PATH, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    except OSError:
        pass


def connect():
    os.makedirs(config.DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def _cols(conn, table):
    return {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()}


def _ensure_cols(conn, table, defs):
    have = _cols(conn, table)
    added = False
    for name, ddl in defs:
        if name not in have:
            conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, ddl))
            added = True
    return added


def _migrate(conn):
    """兼容升级：旧库补列、回填 ID；旧窗口缺成员消息清单、且按群混合了多个用户，只能清空后重跑。"""
    m = _ensure_cols(conn, "messages", [("group_id", "TEXT NOT NULL DEFAULT ''"), ("user_id", "TEXT NOT NULL DEFAULT ''")])
    w = _ensure_cols(conn, "windows", [("group_id", "TEXT NOT NULL DEFAULT ''"), ("user_id", "TEXT NOT NULL DEFAULT ''"), ("sender", "TEXT DEFAULT ''"), ("msg_ids", "TEXT DEFAULT '[]'")])
    f = _ensure_cols(conn, "findings", [("group_id", "TEXT DEFAULT ''"), ("group_name", "TEXT DEFAULT ''"), ("user_id", "TEXT DEFAULT ''"), ("sender", "TEXT DEFAULT ''")])
    u = _ensure_cols(conn, "user_reports", [("group_id", "TEXT DEFAULT ''"), ("group_name", "TEXT DEFAULT ''"), ("user_id", "TEXT DEFAULT ''"), ("sender", "TEXT DEFAULT ''")])
    _ensure_cols(conn, "messages", [("phone", "TEXT DEFAULT ''"), ("region", "TEXT DEFAULT ''")])
    if not (m or w or f or u):
        # 窗口划分改为按群组整体切分：旧版按 (群组, 用户) 生成的窗口（user_id 非空）作废，清空后按新规则重生成
        legacy = [r["batch_id"] for r in conn.execute(
            "SELECT DISTINCT batch_id FROM windows WHERE IFNULL(user_id,'') != ''").fetchall()]
        if legacy:
            conn.execute("DELETE FROM findings")
            conn.execute("DELETE FROM windows")
            for bid in legacy:
                conn.execute("UPDATE batches SET note=? WHERE id=?", (WIN_RULE_NOTE, bid))
        return
    conn.execute("UPDATE messages SET group_id=group_name WHERE IFNULL(group_id,'')=''")
    conn.execute("UPDATE messages SET user_id=sender WHERE IFNULL(user_id,'')=''")
    conn.execute("DELETE FROM findings")
    conn.execute("DELETE FROM windows")
    conn.execute("DROP TABLE IF EXISTS group_reports")
    for b in conn.execute("SELECT id FROM batches").fetchall():
        gc = conn.execute("SELECT COUNT(DISTINCT group_id) c FROM messages WHERE batch_id=?", (b["id"],)).fetchone()["c"]
        conn.execute("UPDATE batches SET group_count=?, note=? WHERE id=?", (gc, LEGACY_NOTE, b["id"]))


def _normalize_labels(conn):
    """历史数据归并：模型可能输出「网络赌博（刑法第303条）」这类带法条后缀的标签，统一归并到规范标签名。"""
    fixed = 0
    for r in conn.execute("SELECT DISTINCT label FROM findings").fetchall():
        raw = r["label"] or ""
        norm = prompts.canonical_label(raw)
        if norm != raw:
            conn.execute("UPDATE findings SET label=? WHERE label=?", (norm, raw))
            fixed += 1
    if fixed:
        log("标签归一：已将 %d 个带法条/说明后缀的历史标签归并到规范标签名", fixed)


def init():
    conn = connect()
    try:
        conn.executescript(TABLES)
        _migrate(conn)
        _normalize_labels(conn)
        conn.executescript(INDEXES)
        # 研判任务都是本进程内的线程：服务重启后不可能还有在跑的，把中断的任务标为失败
        conn.execute("update jobs set status='failed', message=?, finished_at=? where status='running'",
                     ("服务重启导致任务中断，请重新开始研判", now()))
        conn.commit()
    finally:
        conn.close()
