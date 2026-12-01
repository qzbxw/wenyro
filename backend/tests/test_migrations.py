"""Alembic migration round-trip against a fresh PostgreSQL 16 (pgserver).

Independent pgserver instance (own data dir) so migrations never touch the
app session fixture's server. Per-test fresh database; alembic runs via
subprocess (`python -m alembic`) with DATABASE_URL passed through env, so
the engine built by app.core.database is never involved.
"""

import os
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import asyncpg
import pgserver
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]

SPEC_TABLES = {
    "users",
    "push_subscriptions",
    "rooms",
    "participants",
    "draw_constraints",
    "assignments",
    "wishlist_items",
    "chat_threads",
    "chat_messages",
    "orders",
    "promo_codes",
}

SPEC_ENUMS = {
    "room_draw_mode",
    "room_status",
    "participant_gift_status",
    "draw_constraint_type",
    "chat_sender_role",
    "order_status",
}

# Exact per-table column sets (name level): catches column-level drift that
# table-name checks cannot (regression C1: assignments.created_at was missing).
EXPECTED_COLUMNS: dict[str, set[str]] = {
    "users": {
        "id", "telegram_id", "telegram_username", "display_name", "avatar_url",
        "email", "birthday", "created_at",
    },
    "push_subscriptions": {
        "id", "user_id", "endpoint", "p256dh", "auth", "created_at",
    },
    "rooms": {
        "id", "code", "title", "description", "organizer_id", "budget_min",
        "budget_max", "currency", "draw_date", "exchange_date", "draw_mode",
        "status", "plan_code", "max_participants", "theme_preset",
        "no_mutual_pairs", "custom_logo_url", "created_at",
    },
    "participants": {
        "id", "room_id", "user_id", "display_name_override", "wishlist_note",
        "gift_status", "joined_at",
    },
    "draw_constraints": {
        "id", "room_id", "giver_participant_id", "receiver_participant_id",
        "constraint_type",
    },
    "assignments": {
        "id", "room_id", "giver_participant_id", "receiver_participant_id",
        "created_at",
    },
    "wishlist_items": {
        "id", "user_id", "room_id", "title", "url", "price_rub", "image_url",
        "comment", "sort_order", "created_at",
    },
    "chat_threads": {
        "id", "room_id", "assignment_id", "created_at",
    },
    "chat_messages": {
        "id", "thread_id", "sender_role", "sender_participant_id", "body",
        "image_url", "tg_message_id", "read_at", "created_at",
    },
    "orders": {
        "id", "room_id", "user_id", "plan_code", "amount_rub", "provider",
        "provider_order_id", "status", "paid_at", "created_at",
    },
    "promo_codes": {
        "code", "discount_percent", "grant_plan", "max_uses", "used_count",
        "expires_at",
    },
}


@pytest.fixture(scope="module")
def migration_server(tmp_path_factory: pytest.TempPathFactory) -> pgserver.PostgresServer:
    return pgserver.get_server(tmp_path_factory.mktemp("wenyro-mig"))


@pytest.fixture
async def migration_db_url(migration_server: pgserver.PostgresServer) -> str:
    """A fresh database per test, dropped (FORCE) afterwards."""
    parsed = urlparse(migration_server.get_uri())
    sockdir = parse_qs(parsed.query)["host"][0]
    user = parsed.username or "postgres"
    dbname = f"wenyro_mig_{uuid.uuid4().hex[:10]}"

    admin = await asyncpg.connect(host=sockdir, user=user, database="postgres")
    try:
        await admin.execute(f'CREATE DATABASE "{dbname}"')
    finally:
        await admin.close()

    yield f"postgresql+asyncpg://{user}@localhost/{dbname}?host={sockdir}"

    admin = await asyncpg.connect(host=sockdir, user=user, database="postgres")
    try:
        await admin.execute(f'DROP DATABASE "{dbname}" WITH (FORCE)')
    finally:
        await admin.close()


def _run_alembic(db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


async def _fetch(db_url: str, query: str, table: str | None = None) -> list[asyncpg.Record]:
    parsed = urlparse(db_url)
    sockdir = parse_qs(parsed.query)["host"][0]
    dbname = parsed.path.lstrip("/")
    conn = await asyncpg.connect(
        host=sockdir, user=parsed.username or "postgres", database=dbname
    )
    try:
        if table is None:
            return await conn.fetch(query)
        return await conn.fetch(query, table)
    finally:
        await conn.close()


async def _public_tables(db_url: str) -> set[str]:
    rows = await _fetch(
        db_url,
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'",
    )
    return {row["table_name"] for row in rows}


async def _enum_types(db_url: str) -> set[str]:
    rows = await _fetch(
        db_url,
        "SELECT DISTINCT t.typname FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid",
    )
    return {row["typname"] for row in rows}


async def _table_columns(db_url: str, table: str) -> set[str]:
    rows = await _fetch(
        db_url,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = $1",
        table,
    )
    return {row["column_name"] for row in rows}


async def _assert_columns(db_url: str) -> None:
    for table, expected in EXPECTED_COLUMNS.items():
        actual = await _table_columns(db_url, table)
        missing, extra = expected - actual, actual - expected
        assert actual == expected, f"{table}: missing={missing}, extra={extra}"
    # Explicit regression assertion (C1): assignments.created_at must exist.
    assert "created_at" in await _table_columns(db_url, "assignments")


async def test_migration_round_trip(migration_db_url: str) -> None:
    up = _run_alembic(migration_db_url, "upgrade", "head")
    assert up.returncode == 0, up.stderr
    assert await _public_tables(migration_db_url) == SPEC_TABLES | {"alembic_version"}
    assert await _enum_types(migration_db_url) == SPEC_ENUMS
    await _assert_columns(migration_db_url)

    down = _run_alembic(migration_db_url, "downgrade", "base")
    assert down.returncode == 0, down.stderr
    # Alembic keeps alembic_version on `downgrade base`; all 11 spec tables
    # and the enum types must be gone.
    assert await _public_tables(migration_db_url) == {"alembic_version"}
    assert await _enum_types(migration_db_url) == set()

    up_again = _run_alembic(migration_db_url, "upgrade", "head")
    assert up_again.returncode == 0, up_again.stderr
    assert await _public_tables(migration_db_url) == SPEC_TABLES | {"alembic_version"}
    assert await _enum_types(migration_db_url) == SPEC_ENUMS
    await _assert_columns(migration_db_url)
