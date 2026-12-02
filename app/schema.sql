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
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    -- 调湿箱计时（时间戳均为 epoch 秒，持久化，重启沿用）
    chamber_state        TEXT NOT NULL DEFAULT 'none'
                         CHECK (chamber_state IN ('none', 'in', 'out')),
                         -- none=从未入箱；in=在箱；out=已取出（达标窗口内/提前/超时由下列字段+配置判定）
    chamber_since         REAL,                     -- 当前连续在箱区间起点（最近一次开箱时刻）
    chamber_takeout_at   REAL,                     -- 最近一次取出时刻
    chamber_takeout_dur  REAL,                     -- 最近一次取出前的连续调湿时长（秒）
    chamber_takeout_ok   INTEGER NOT NULL DEFAULT 0 -- 最近一次取出是否已够调湿时长（1=达标取出）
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

-- 调湿箱参数（单行 id=1）：调湿时长与箱外填报时限，均可在制样页配置
CREATE TABLE IF NOT EXISTS chamber_settings (
    id                  INTEGER PRIMARY KEY CHECK (id = 1),
    condition_seconds   INTEGER NOT NULL DEFAULT 60,   -- 取出前须连续调湿的时长（秒）
    outside_seconds     INTEGER NOT NULL DEFAULT 300,  -- 达标取出后允许填报的箱外时限（秒）
    updated_at          TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 开箱记录：一次批量入箱或批量取出 = 一次开箱
CREATE TABLE IF NOT EXISTS chamber_openings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL CHECK (kind IN ('enter', 'takeout')),
    occurred_at   REAL NOT NULL,                   -- 开箱时刻（epoch 秒）
    occurred_text TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    piece_count   INTEGER NOT NULL DEFAULT 0
);

-- 调湿箱逐片流水：入箱 / 取出 / 留箱重置（每次开箱对每片的实际改动）
CREATE TABLE IF NOT EXISTS chamber_events (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    opening_id     INTEGER NOT NULL REFERENCES chamber_openings(id),
    piece_id       INTEGER NOT NULL REFERENCES pieces(id),
    action         TEXT NOT NULL CHECK (action IN ('enter', 'takeout', 'reset')),
    interval_start REAL,                           -- 本片该连续区间起点
    duration       REAL,                           -- 取出时开箱前连续调湿时长（秒）
    qualified      INTEGER,                        -- 取出是否达标（1/0；入箱/重置为空）
    created_at     TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE INDEX IF NOT EXISTS idx_pieces_bench  ON pieces(bench_no);
CREATE INDEX IF NOT EXISTS idx_pieces_root   ON pieces(root_id);
CREATE INDEX IF NOT EXISTS idx_recheck_root  ON recheck_requests(root_id, status);
CREATE INDEX IF NOT EXISTS idx_chamber_piece ON chamber_events(piece_id);
CREATE INDEX IF NOT EXISTS idx_chamber_open  ON chamber_events(opening_id);
