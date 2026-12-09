# -*- coding: utf-8 -*-
from __future__ import annotations
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(os.environ.get("MALFRAME_DATA") or "/data")
DB_PATH = DATA / "malframe.sqlite3"


def resolve_db_path() -> Path:
    """每次连接按当前 MALFRAME_DATA 解析库路径。

    模块级 DATA/DB_PATH 保留为兼容默认值；测试在 import 之后用
    monkeypatch 切换 MALFRAME_DATA 时，连接仍落到临时目录。
    """
    data_dir = Path(os.environ.get("MALFRAME_DATA") or str(DATA))
    return data_dir / "malframe.sqlite3"

SCHEMA = """

CREATE TABLE IF NOT EXISTS sample_inbound(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sample_tag TEXT NOT NULL,
  blob_kind TEXT NOT NULL,
  size_bytes REAL NOT NULL,
  fixture_path TEXT,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS frame_parse(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  frame_no TEXT NOT NULL,
  sample_tag TEXT NOT NULL,
  magic_hex TEXT NOT NULL,
  payload_len REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS inflate_job(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_no TEXT NOT NULL,
  frame_no TEXT NOT NULL,
  algo TEXT NOT NULL,
  ratio REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS archive_expand(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  arc_no TEXT NOT NULL,
  job_no TEXT NOT NULL,
  inner_count REAL NOT NULL,
  depth REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS checksum_verify(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chk_no TEXT NOT NULL,
  arc_no TEXT NOT NULL,
  algo TEXT NOT NULL,
  expect_hex TEXT NOT NULL,
  got_hex TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS fight_report(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rpt_no TEXT NOT NULL,
  chk_no TEXT NOT NULL,
  score REAL NOT NULL,
  verdict TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS release_sign(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rel_no TEXT NOT NULL,
  rpt_no TEXT NOT NULL,
  signer TEXT NOT NULL,
  seal TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  role TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  table_name TEXT, row_id INTEGER, action TEXT, detail TEXT, actor TEXT, created_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_fight_report_rpt ON fight_report(rpt_no);
CREATE INDEX IF NOT EXISTS idx_fight_report_chk ON fight_report(chk_no);
CREATE INDEX IF NOT EXISTS idx_release_rpt ON release_sign(rpt_no);
CREATE INDEX IF NOT EXISTS idx_checksum_chk ON checksum_verify(chk_no);
CREATE INDEX IF NOT EXISTS idx_checksum_arc ON checksum_verify(arc_no);
CREATE INDEX IF NOT EXISTS idx_archive_arc ON archive_expand(arc_no);
CREATE INDEX IF NOT EXISTS idx_archive_job ON archive_expand(job_no);
"""

# 同一裁定键至多一条正式盖章边（SQLite 部分唯一索引），与 release_gate.FORMAL_EDGE_SQL 同义。
UNIQUE_FORMAL_RELEASE_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS ux_release_formal_rpt
ON release_sign(rpt_no)
WHERE status IN ('已签发','已封','正式')
   OR (COALESCE(seal, '') <> '' AND lower(seal) NOT IN ('未签','无','none','null','-','pending','n/a'))
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    db_path = resolve_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=8000")
    return conn


def ensure_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
        try:
            conn.execute(UNIQUE_FORMAL_RELEASE_INDEX)
        except sqlite3.IntegrityError:
            # 存量库若已有同键重复正式边，唯一索引暂不建立；
            # release_gate 的键锁 + IMMEDIATE 事务仍保证应用层不双写。
            pass
        conn.commit()


def audit(table: str, row_id: int, action: str, detail: str, actor: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_log(table_name, row_id, action, detail, actor, created_at) VALUES (?,?,?,?,?,?)",
            (table, row_id, action, detail, actor, now_iso()),
        )
        conn.commit()
