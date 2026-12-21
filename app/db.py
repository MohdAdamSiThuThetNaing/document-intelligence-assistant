"""PostgreSQL access (psycopg 3 + pgvector)."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings

_pool: ConnectionPool | None = None


def get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            get_settings().database_url,
            min_size=1,
            max_size=5,
            kwargs={"row_factory": dict_row},
            open=True,
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def connection() -> Iterator[psycopg.Connection]:
    with get_pool().connection() as conn:
        yield conn


def init_schema() -> None:
    sql = (Path(__file__).parent / "schema.sql").read_text()
    sql = sql.replace("{dim}", str(get_settings().embedding_dim))
    with connection() as conn:
        conn.execute(sql)


def to_vector(values: list[float]) -> str:
    """pgvector accepts a '[1,2,3]' text literal."""
    return "[" + ",".join(f"{v:.7f}" for v in values) + "]"
