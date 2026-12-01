-- 纸坊耐折复测管理系统 数据库结构
PRAGMA foreign_keys = ON;

-- 账号：制样员 1 名 + 检测台 A/B 各 1 名
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    display_name  TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('prep', 'bench')),
    bench_no      TEXT CHECK (bench_no IN ('A', 'B')),
    password      TEXT NOT NULL
);

-- 试片：原片与补片同表，parent_id/root_id 串起复测链
CREATE TABLE IF NOT EXISTS pieces (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    code          TEXT NOT NULL UNIQUE,            -- 片号：P0001 / P0001-R1
    batch_no      TEXT NOT NULL,                   -- 纸批编号
    piece_type    TEXT NOT NULL DEFAULT 'orig' CHECK (piece_type IN ('orig', 'recheck')),
    bench_no      TEXT NOT NULL CHECK (bench_no IN ('A', 'B')),
    parent_id     INTEGER REFERENCES pieces(id),   -- 补片指向原片
    root_id       INTEGER NOT NULL,                -- 链根（原片自身 id）
    seq           INTEGER NOT NULL DEFAULT 0,      -- 同链补片序号，0=原片
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'tested', 'void', 'rechecking')),
    reading       INTEGER,                         -- 折断（耐折）次数
    tested_by     INTEGER REFERENCES users(id),
    tested_at     TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 复测请求（一次补片一条），撤回/取代都留痕
CREATE TABLE IF NOT EXISTS recheck_requests (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    root_id         INTEGER NOT NULL,             -- 复测链根
    orig_piece_id   INTEGER NOT NULL REFERENCES pieces(id),
    recheck_piece_id INTEGER NOT NULL REFERENCES pieces(id),
    target_bench    TEXT NOT NULL CHECK (target_bench IN ('A', 'B')),
    status          TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'withdrawn', 'superseded')),
    created_at      TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    resolved_at     TEXT
);

CREATE INDEX IF NOT EXISTS idx_pieces_bench  ON pieces(bench_no);
CREATE INDEX IF NOT EXISTS idx_pieces_root   ON pieces(root_id);
CREATE INDEX IF NOT EXISTS idx_recheck_root  ON recheck_requests(root_id, status);
