from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


def _normalize_db_url(raw: str) -> tuple[str, str]:
    url = raw.strip()
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url.removeprefix("postgres://")
    elif url.startswith("postgresql://") and "+psycopg" not in url:
        url = "postgresql+psycopg://" + url.removeprefix("postgresql://")

    if url.startswith("postgresql"):
        return url, "postgres"

    if url.startswith("sqlite:///") and not url.startswith("sqlite:///:memory:"):
        db_path = url.removeprefix("sqlite:///")
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    return url, "sqlite"


DATABASE_URL, DB_DIALECT = _normalize_db_url(
    os.getenv("DATABASE_URL", "sqlite:///./data/replanner.db")
)

connect_args = {"check_same_thread": False} if DB_DIALECT == "sqlite" else {}
engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True,
    future=True,
)

if DB_DIALECT == "sqlite":
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn, _record) -> None:  # type: ignore[no-untyped-def]
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db() -> None:
    from sqlalchemy import inspect, text

    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    # Idempotent v1 -> v2 column upgrades on existing SQLite / PostgreSQL databases.
    insp = inspect(engine)
    with engine.begin() as conn:
        if insp.has_table("vehicles"):
            vcols = {c["name"] for c in insp.get_columns("vehicles")}
            if "reefer" not in vcols:
                default_val = "FALSE" if DB_DIALECT == "postgres" else "0"
                conn.execute(text(f"ALTER TABLE vehicles ADD COLUMN reefer BOOLEAN NOT NULL DEFAULT {default_val}"))
        if insp.has_table("shipment_orders"):
            ocols = {c["name"] for c in insp.get_columns("shipment_orders")}
            if "assigned_vehicle_id" not in ocols:
                conn.execute(text("ALTER TABLE shipment_orders ADD COLUMN assigned_vehicle_id VARCHAR(16) NOT NULL DEFAULT ''"))


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
