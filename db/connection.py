"""Centralised PostgreSQL configuration, connection pooling, and compatibility helpers."""

from __future__ import annotations

__all__ = [
    "get_pg_config",
    "get_connection",
    "get_dict_cursor",
    "json_param",
    "close_pool",
    "connect_direct",
    "OperationalError",
]

import logging
import os
from contextlib import contextmanager
from threading import Lock
from typing import Any, Generator

from config.settings import get_env_str, load_project_env

load_project_env()

logger = logging.getLogger("scrape_api")

try:  # Prefer psycopg2 per requirements.txt / requirements-api.txt
    import psycopg2
    import psycopg2.extras
    import psycopg2.pool
    from psycopg2 import sql as pg_sql

    OperationalError = psycopg2.OperationalError
    _BACKEND = "psycopg2"
except ImportError:  # Fallback for environments with psycopg (v3)
    import psycopg
    from psycopg import sql as pg_sql
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb

    OperationalError = psycopg.OperationalError
    _BACKEND = "psycopg3"


_POOL_LOCK = Lock()
_POOL: Any = None
_POOL_CFG_KEY: tuple[Any, ...] | None = None


_PG_CONFIG_CACHE: dict | None = None
_PG_CONFIG_LOCK = Lock()


def get_pg_config() -> dict[str, Any]:
    """Read PostgreSQL connection settings, caching after first read."""
    global _PG_CONFIG_CACHE
    if _PG_CONFIG_CACHE is not None:
        return _PG_CONFIG_CACHE
    with _PG_CONFIG_LOCK:
        if _PG_CONFIG_CACHE is not None:
            return _PG_CONFIG_CACHE
        _PG_CONFIG_CACHE = {
            "host": get_env_str("PG_HOST", "localhost"),
            "port": int(get_env_str("PG_PORT", "5432")),
            "dbname": get_env_str("PG_DB", "insurance"),
            "user": get_env_str("PG_USER", "postgres"),
            "password": get_env_str("PG_PASSWORD", ""),
        }
    return _PG_CONFIG_CACHE


def _pool_bounds() -> tuple[int, int]:
    min_conn = max(1, int(os.getenv("PG_POOL_MIN", "1") or "1"))
    max_conn = max(min_conn, int(os.getenv("PG_POOL_MAX", "10") or "10"))
    return min_conn, max_conn


def _get_pool():
    global _POOL, _POOL_CFG_KEY
    if _BACKEND != "psycopg2":
        return None
    cfg = get_pg_config()
    cfg_key = (cfg["host"], cfg["port"], cfg["dbname"], cfg["user"], cfg["password"])
    with _POOL_LOCK:
        if _POOL is None or _POOL_CFG_KEY != cfg_key:
            if _POOL is not None:
                try:
                    _POOL.closeall()
                except Exception:
                    pass
            min_conn, max_conn = _pool_bounds()
            _POOL = psycopg2.pool.ThreadedConnectionPool(min_conn, max_conn, **cfg)
            _POOL_CFG_KEY = cfg_key
        return _POOL


def close_pool() -> None:
    """Close all pooled PostgreSQL connections during shutdown."""
    global _POOL, _POOL_CFG_KEY
    with _POOL_LOCK:
        if _POOL is not None:
            try:
                _POOL.closeall()
            except Exception:
                logger.exception("Failed while closing PostgreSQL connection pool.")
            finally:
                _POOL = None
                _POOL_CFG_KEY = None


def connect_direct(dbname: str | None = None):
    """Open a standalone connection (used by administrative DB creation)."""
    cfg = get_pg_config()
    if dbname:
        cfg["dbname"] = dbname
    if _BACKEND == "psycopg2":
        return psycopg2.connect(**cfg)
    return psycopg.connect(**cfg)


@contextmanager
def get_connection(*, readonly: bool = False) -> Generator[Any, None, None]:
    """Yield a pooled PostgreSQL connection and commit/rollback cleanly."""
    if _BACKEND == "psycopg2":
        pool = _get_pool()
        conn = pool.getconn()
        try:
            yield conn
            if readonly:
                conn.rollback()
            else:
                conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            pool.putconn(conn)
    else:
        conn = connect_direct()
        try:
            yield conn
            if readonly:
                conn.rollback()
            else:
                conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


@contextmanager
def get_dict_cursor(conn: Any) -> Generator[Any, None, None]:
    """Yield a dictionary-returning cursor across psycopg2 and psycopg3."""
    if _BACKEND == "psycopg2":
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            yield cur
    else:
        with conn.cursor(row_factory=dict_row) as cur:
            yield cur


def json_param(value: Any) -> Any:
    """Wrap a Python dict/list for JSON/JSONB parameter binding."""
    data = value if value else {}
    if _BACKEND == "psycopg2":
        return psycopg2.extras.Json(data)
    return Jsonb(data)


__all__ = [
    "OperationalError",
    "close_pool",
    "connect_direct",
    "get_connection",
    "get_dict_cursor",
    "get_pg_config",
    "json_param",
    "pg_sql",
]
