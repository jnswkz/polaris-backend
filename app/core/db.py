from __future__ import annotations

from psycopg2 import pool

from app.core.config import DB_CONFIG, logger

db_pool: pool.SimpleConnectionPool | None = None


def init_db_pool(minconn: int = 2, maxconn: int = 10):
    global db_pool
    if db_pool is None:
        db_pool = pool.SimpleConnectionPool(minconn=minconn, maxconn=maxconn, **DB_CONFIG)


def close_db_pool():
    global db_pool
    if db_pool is not None:
        db_pool.closeall()
        db_pool = None


def get_conn():
    if db_pool is None:
        raise RuntimeError("Database pool is not initialized.")
    return db_pool.getconn()


def put_conn(conn):
    if db_pool is not None and conn is not None:
        db_pool.putconn(conn)


def rollback_conn(conn):
    if conn is None:
        return
    try:
        conn.rollback()
    except Exception as exc:
        logger.warning(f"[DB] Rollback failed: {exc}")


def run_autocommit(sql: str):
    conn = get_conn()
    prev_autocommit = conn.autocommit
    try:
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute(sql)
        cur.close()
    finally:
        conn.autocommit = prev_autocommit
        put_conn(conn)

