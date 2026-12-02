"""SQLite 连接与初始化。"""
import os
import sqlite3

from flask import current_app, g

from . import chamber

SCHEMA_PATH = os.path.join(os.path.dirname(__file__), "schema.sql")

# 旧库 pieces 表需要增补的调湿箱列（新库已在 schema.sql 的 CREATE 中包含）
_PIECE_COLUMN_ADDITIONS = [
    ("chamber_state", "TEXT NOT NULL DEFAULT 'none'"),
    ("chamber_since", "REAL"),
    ("chamber_takeout_at", "REAL"),
    ("chamber_takeout_dur", "REAL"),
    ("chamber_takeout_ok", "INTEGER NOT NULL DEFAULT 0"),
]


def get_db():
    if "db" not in g:
        conn = sqlite3.connect(current_app.config["DATABASE"])
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        g.db = conn
    return g.db


def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _migrate(conn):
    """对已存在的旧库做幂等结构升级（新库建表语句已含全部新列/新表）。"""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(pieces)")}
    for name, decl in _PIECE_COLUMN_ADDITIONS:
        if name not in existing_cols:
            try:
                conn.execute(f"ALTER TABLE pieces ADD COLUMN {name} {decl}")
            except sqlite3.OperationalError as exc:
                # 多 worker 同时首启迁移时，另一进程可能已加过该列
                if "duplicate column name" not in str(exc).lower():
                    raise

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS chamber_settings (
            id                  INTEGER PRIMARY KEY CHECK (id = 1),
            condition_seconds   INTEGER NOT NULL DEFAULT 60,
            outside_seconds     INTEGER NOT NULL DEFAULT 300,
            updated_at          TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS chamber_openings (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            kind          TEXT NOT NULL CHECK (kind IN ('enter', 'takeout')),
            occurred_at   REAL NOT NULL,
            occurred_text TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            piece_count   INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS chamber_events (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            opening_id     INTEGER NOT NULL REFERENCES chamber_openings(id),
            piece_id       INTEGER NOT NULL REFERENCES pieces(id),
            action         TEXT NOT NULL CHECK (action IN ('enter', 'takeout', 'reset')),
            interval_start REAL,
            duration       REAL,
            qualified      INTEGER,
            created_at     TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chamber_piece ON chamber_events(piece_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chamber_open ON chamber_events(opening_id)")

    # 调湿参数单行：仅在缺失时写入（保留制样员已保存的配置）
    defaults = chamber.default_settings()
    conn.execute(
        "INSERT OR IGNORE INTO chamber_settings (id, condition_seconds, outside_seconds)"
        " VALUES (1, ?, ?)",
        (defaults["condition_seconds"], defaults["outside_seconds"]),
    )


def init_db(app):
    """建表、迁移并写入初始账号（已存在则跳过；多 worker 并发启动也安全）。"""
    os.makedirs(os.path.dirname(app.config["DATABASE"]), exist_ok=True)
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.execute("PRAGMA busy_timeout = 8000")
    try:
        with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
            conn.executescript(f.read())
        _migrate(conn)
        cur = conn.execute("SELECT COUNT(*) FROM users")
        if cur.fetchone()[0] == 0:
            # INSERT OR IGNORE：gunicorn 多 worker 同时首启时，唯一约束冲突方跳过
            conn.executemany(
                "INSERT OR IGNORE INTO users (username, display_name, role, bench_no, password)"
                " VALUES (?, ?, ?, ?, ?)",
                [
                    ("prep", "制样员", "prep", None, "prep123"),
                    ("benchA", "检测台A", "bench", "A", "a12345"),
                    ("benchB", "检测台B", "bench", "B", "b12345"),
                ],
            )
        conn.commit()
    finally:
        conn.close()


def init_app(app):
    app.teardown_appcontext(close_db)
