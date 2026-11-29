"""Слой SQLite: схема, запросы, события и стартовые записи."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime

from .config import DB_PATH

# Один мьютекс на все обращения к БД: WAL разрешает читать параллельно,
# но соединения создаются на запрос, поэтому доступ сериализуется.
LOCK = threading.Lock()
_lock = LOCK  # совместимость со старыми импортами app.app._lock


def db() -> sqlite3.Connection:
    """Соединение с SQLite (WAL — читатель не блокирует писателя)."""
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    """Создаёт таблицы истории, наблюдения, алертов и событий."""
    with LOCK, db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS ofz_hist(ts TEXT, secid TEXT, price REAL, ytm REAL);
        CREATE TABLE IF NOT EXISTS corp_hist(ts TEXT, secid TEXT, price REAL, ytm REAL);
        CREATE TABLE IF NOT EXISTS cr_hist(ts TEXT, symbol TEXT, net REAL);
        CREATE TABLE IF NOT EXISTS watch(secid TEXT PRIMARY KEY, pos INTEGER, added TEXT);
        CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT,
            target TEXT, op TEXT, value REAL, note TEXT, created TEXT);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT,
            level TEXT, kind TEXT, msg TEXT);
        CREATE INDEX IF NOT EXISTS ix_oh ON ofz_hist(secid, ts);
        CREATE INDEX IF NOT EXISTS ix_corp ON corp_hist(secid, ts);
        CREATE INDEX IF NOT EXISTS ix_ch ON cr_hist(symbol, ts);
        """)


def q(sql: str, args: tuple = ()) -> list[dict]:
    """SELECT в список словарей."""
    with LOCK, db() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def ex(sql: str, args: tuple = ()) -> int:
    """INSERT/UPDATE/DELETE, возвращает lastrowid."""
    with LOCK, db() as c:
        cur = c.execute(sql, args)
        c.commit()
        return cur.lastrowid


def push_event(level: str, kind: str, msg: str) -> None:
    """Записывает событие в ленту."""
    ex("INSERT INTO events(ts,level,kind,msg) VALUES(?,?,?,?)",
       (datetime.now().isoformat(timespec="seconds"), level, kind, msg))


def seed_defaults() -> None:
    """Заполняет избранное и оповещения при первом запуске."""
    if not q("SELECT * FROM watch"):
        for i, s in enumerate(["SU26238RMFS4", "SU26233RMFS4", "SU26240RMFS0"]):
            ex("INSERT OR IGNORE INTO watch VALUES(?,?,?)", (s, i, datetime.now().isoformat()))
    if not q("SELECT * FROM alerts"):
        ex("INSERT INTO alerts(kind,target,op,value,note,created) VALUES(?,?,?,?,?,?)",
           ("spread", "SOL/USDT", "gte", 0.01, "Арбитражное окно", datetime.now().isoformat()))
        ex("INSERT INTO alerts(kind,target,op,value,note,created) VALUES(?,?,?,?,?,?)",
           ("ytm", "SU26238RMFS4", "gte", 17.0, "Доходность выше 17%", datetime.now().isoformat()))
