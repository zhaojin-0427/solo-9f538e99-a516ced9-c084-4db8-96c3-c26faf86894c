"""SQLite 持久化层：行程、四次过段记录、操作事件。

数据库路径由环境变量 TIDAL_DB 指定，默认 <仓库>/data/trips.db。
每次请求开一个短连接（演示规模足够），开启外键与 WAL。
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping

from scheduler import CROSSING_DEFS, PARAM_KEYS

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "trips.db"


def db_path() -> Path:
    return Path(os.environ.get("TIDAL_DB", str(DEFAULT_DB_PATH)))


@contextmanager
def db_conn() -> Iterator[sqlite3.Connection]:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS trips (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    team_name     TEXT NOT NULL DEFAULT '滩涂观测一队',
    shore_ready   INTEGER,
    w1s INTEGER NOT NULL, w1e INTEGER NOT NULL, g1 INTEGER NOT NULL, r1 INTEGER NOT NULL,
    w2s INTEGER NOT NULL, w2e INTEGER NOT NULL, g2 INTEGER NOT NULL, r2 INTEGER NOT NULL,
    stay_c        INTEGER NOT NULL,
    params_rev    INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS crossings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id     INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    key         TEXT NOT NULL,
    seq         INTEGER NOT NULL,
    actual_dep  INTEGER,
    actual_arr  INTEGER,
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending / departed / arrived
    dep_at      TEXT,
    arr_at      TEXT,
    UNIQUE (trip_id, key)
);

CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id   INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    at        TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    kind      TEXT NOT NULL,
    message   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_crossings_trip ON crossings(trip_id);
CREATE INDEX IF NOT EXISTS idx_events_trip ON events(trip_id);
"""


def init_db() -> None:
    with db_conn() as conn:
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA journal_mode = WAL")


# ---- 行 -> 字典 -------------------------------------------------------------

def trip_params(row: sqlite3.Row | dict[str, Any]) -> dict[str, int]:
    # 表单/调度键名 stay 对应数据库列 stay_c
    column = {"stay": "stay_c"}
    return {key: int(row[column.get(key, key)]) for key in PARAM_KEYS}


def fetch_trip(conn: sqlite3.Connection, trip_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()


def list_trips(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM trips ORDER BY id DESC").fetchall()


def fetch_crossings(conn: sqlite3.Connection, trip_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM crossings WHERE trip_id = ? ORDER BY seq, id", (trip_id,)
    ).fetchall()


def fetch_crossing(conn: sqlite3.Connection, trip_id: int, key: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM crossings WHERE trip_id = ? AND key = ?", (trip_id, key)
    ).fetchone()


def add_event(conn: sqlite3.Connection, trip_id: int, kind: str, message: str) -> None:
    conn.execute(
        "INSERT INTO events (trip_id, kind, message) VALUES (?, ?, ?)",
        (trip_id, kind, message),
    )


def list_events(conn: sqlite3.Connection, trip_id: int, limit: int = 100) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM events WHERE trip_id = ? ORDER BY id DESC LIMIT ?",
        (trip_id, limit),
    ).fetchall()


# ---- 写入 -------------------------------------------------------------------

def insert_trip(
    conn: sqlite3.Connection,
    params: dict[str, int],
    team_name: str,
    shore_ready: int | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO trips (team_name, shore_ready,
                           w1s, w1e, g1, r1, w2s, w2e, g2, r2, stay_c)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            team_name or "滩涂观测队",
            shore_ready,
            params["w1s"], params["w1e"], params["g1"], params["r1"],
            params["w2s"], params["w2e"], params["g2"], params["r2"],
            params["stay"],
        ),
    )
    trip_id = int(cur.lastrowid)
    for d in CROSSING_DEFS:
        conn.execute(
            "INSERT INTO crossings (trip_id, key, seq, status) VALUES (?, ?, ?, 'pending')",
            (trip_id, d["key"], d["seq"]),
        )
    add_event(conn, trip_id, "created", f"创建行程「{team_name or '滩涂观测队'}」，参数版本 v1")
    return trip_id


def seed_crossing_reports(
    conn: sqlite3.Connection, trip_id: int, seed: Mapping[str, Mapping[str, int]] | None = None
) -> None:
    """演示情景：直接写入已发生的过段报到（同一次过段各写一笔）。"""
    if not seed:
        return
    for key, rep in seed.items():
        row = fetch_crossing(conn, trip_id, key)
        if row is None:
            continue
        dep = rep.get("dep")
        arr = rep.get("arr")
        status = "arrived" if arr is not None else ("departed" if dep is not None else "pending")
        conn.execute(
            """
            UPDATE crossings
               SET actual_dep = ?, actual_arr = ?, status = ?,
                   dep_at = CASE WHEN ? IS NOT NULL THEN datetime('now','localtime') ELSE dep_at END,
                   arr_at = CASE WHEN ? IS NOT NULL THEN datetime('now','localtime') ELSE arr_at END
             WHERE id = ?
            """,
            (dep, arr, status, dep, arr, row["id"]),
        )
        add_event(
            conn, trip_id, "seed",
            f"演示预置：{next(d['title'] for d in CROSSING_DEFS if d['key'] == key)} "
            f"已出发/到达（出发 {dep}，到达 {arr}）",
        )
