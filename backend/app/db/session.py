"""Database engine, session management, and SQLite PRAGMA setup."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    pass


def _configure_sqlite_connection(dbapi_conn, _connection_record) -> None:
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA foreign_keys=ON;")
    cursor.execute("PRAGMA synchronous=NORMAL;")
    cursor.execute("PRAGMA busy_timeout=30000;")
    cursor.close()


def create_app_engine(database_url: str | None = None) -> Engine:
    url = database_url or settings.resolved_database_url
    is_sqlite = url.startswith("sqlite")
    connect_args = {"check_same_thread": False} if is_sqlite else {}
    engine = create_engine(url, connect_args=connect_args, future=True)
    if is_sqlite:
        event.listen(engine, "connect", _configure_sqlite_connection)
    return engine


engine: Engine = create_app_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def reconfigure_database(database_url: str) -> None:
    """Rebind global engine and sessionmaker in-place (primarily used by tests)."""
    global engine
    engine.dispose()
    engine = create_app_engine(database_url)
    SessionLocal.configure(bind=engine)


def init_db(target_engine: Engine | None = None) -> None:
    """Create tables and SQLite FTS5 virtual table + sync triggers."""
    from app.db import models  # noqa: F401

    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)

    if eng.dialect.name == "sqlite":
        with eng.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                        content,
                        section_heading,
                        content='chunks',
                        content_rowid='id',
                        tokenize='porter unicode61'
                    );
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
                        INSERT INTO chunks_fts(rowid, content, section_heading)
                        VALUES (new.id, new.content, coalesce(new.section_heading, ''));
                    END;
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
                        INSERT INTO chunks_fts(chunks_fts, rowid, content, section_heading)
                        VALUES ('delete', old.id, old.content, coalesce(old.section_heading, ''));
                    END;
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE OF content, section_heading ON chunks BEGIN
                        INSERT INTO chunks_fts(chunks_fts, rowid, content, section_heading)
                        VALUES ('delete', old.id, old.content, coalesce(old.section_heading, ''));
                        INSERT INTO chunks_fts(rowid, content, section_heading)
                        VALUES (new.id, new.content, coalesce(new.section_heading, ''));
                    END;
                    """
                )
            )


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def db_session() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
