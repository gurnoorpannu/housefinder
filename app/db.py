"""Postgres access. Plain SQL, one connection pool, rows come back as dicts."""
from contextlib import contextmanager
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.numeric import FloatLoader
from psycopg.types.json import Jsonb  # noqa: F401  (imported by other modules from here)
from psycopg_pool import ConnectionPool

from app.config import settings

_pool: ConnectionPool | None = None
SCHEMA = Path(__file__).parent.parent / "db" / "schema.sql"


def _setup(conn) -> None:
    conn.adapters.register_loader("numeric", FloatLoader)      # 3.0 BHK as a plain float, easy to compare and print


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(settings.database_url, min_size=1, max_size=10,
                               kwargs={"row_factory": dict_row}, configure=_setup, open=True)
    return _pool


def close() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def tx():
    """One transaction: everything inside is saved together, or not at all."""
    with pool().connection() as conn:
        yield conn


def rows(sql: str, params=()) -> list[dict]:
    with tx() as conn:
        return conn.execute(sql, params).fetchall()


def row(sql: str, params=()) -> dict | None:
    with tx() as conn:
        return conn.execute(sql, params).fetchone()


def run(sql: str, params=()) -> None:
    with tx() as conn:
        conn.execute(sql, params)


def apply_schema() -> None:
    with tx() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(42)")   # web and worker may start together
        conn.execute(SCHEMA.read_text())


if __name__ == "__main__":     # python -m app.db
    pool().wait(timeout=30)
    apply_schema()
    close()
    print("Database is ready.")
