"""Database connection.

We use SQLAlchemy 2 with SQLite. Each new SQLite connection gets two settings (PRAGMAs):
- journal_mode=WAL: readers don't block the writer, so the API can read while the worker thread writes.
- foreign_keys=ON: SQLite ignores foreign keys unless you switch them on per connection.

`get_db()` is a FastAPI dependency that opens a session per request and always closes it.
`init_db()` creates any missing tables. Proper migrations aren't needed for this project.
"""
from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app import config

_is_sqlite = config.DATABASE_URL.startswith("sqlite")

engine = create_engine(
    config.DATABASE_URL,
    # SQLite connections are used from the API threads and the worker thread
    connect_args={"check_same_thread": False, "timeout": 30} if _is_sqlite else {},
)

if _is_sqlite:
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    """Base class for all ORM models."""


def get_db():
    """FastAPI dependency: yield a session and close it after the request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create data folders and all tables that don't exist yet."""
    config.ensure_dirs()
    from app import models  # noqa: F401  (registers the tables on Base.metadata)
    Base.metadata.create_all(bind=engine)
