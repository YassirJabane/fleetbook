import sqlite3
import time
from collections.abc import Generator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Base dichiarativa per tutti i modelli SQLAlchemy."""


def _configure_sqlite_pragma(dbapi_connection, _connection_record) -> None:
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA busy_timeout=10000;")
        cursor.execute("PRAGMA temp_store=MEMORY;")
        cursor.close()


def create_app_engine(database_url: str | None = None) -> Engine:
    url = database_url or get_settings().database_url
    connect_args = {"check_same_thread": False, "timeout": 15} if url.startswith("sqlite") else {}
    eng = create_engine(
        url,
        connect_args=connect_args,
        pool_pre_ping=True,
        future=True,
    )
    if url.startswith("sqlite"):
        event.listen(eng, "connect", _configure_sqlite_pragma)
    return eng


engine = create_app_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def configure_session_factory(new_engine: Engine) -> None:
    global engine
    engine = new_engine
    SessionLocal.configure(bind=new_engine)


def begin_immediate(db: Session, max_retries: int = 5) -> None:
    """
    Acquisisce immediatamente il lock di scrittura SQLite (BEGIN IMMEDIATE)
    con retry su SQLITE_BUSY/database is locked per prevenire race condition.
    """
    dialect = db.bind.dialect.name if db.bind else ""
    if dialect != "sqlite":
        return

    delay = 0.05
    for attempt in range(max_retries):
        try:
            if db.in_transaction():
                db.rollback()
            db.execute(text("BEGIN IMMEDIATE"))
            return
        except OperationalError as exc:
            msg = str(exc).lower()
            if ("locked" in msg or "busy" in msg) and attempt < max_retries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            raise


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
