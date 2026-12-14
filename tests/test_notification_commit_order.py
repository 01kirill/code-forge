"""PostgreSQL regression: sequence IDs must not overtake uncommitted inserts.

Run against a disposable database with CODEFORGE_TEST_POSTGRES set.
"""

import asyncio
import os
import runpy
from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest
from codeforge.contest.infrastructure.postgres import PostgresContestData

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations/contest/versions/0005_notification_commit_order.py"
)

pytestmark = pytest.mark.integration


async def test_notification_cursor_respects_commit_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = os.getenv("CODEFORGE_TEST_POSTGRES")
    if not url:
        pytest.skip("Set CODEFORGE_TEST_POSTGRES to a disposable PostgreSQL database")
    schema = "notification_test_" + uuid4().hex
    admin = await asyncpg.connect(url)
    first = await asyncpg.connect(url)
    second = await asyncpg.connect(url)
    try:
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        for conn in (admin, first, second):
            await conn.execute(f'SET search_path TO "{schema}"')
        await admin.execute(
            "CREATE TABLE contest_notifications ("
            "id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, "
            "contest_id uuid NOT NULL, user_id uuid NOT NULL, kind text NOT NULL, "
            "payload jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), "
            "read_at timestamptz)"
        )
        migration = runpy.run_path(str(MIGRATION))
        statements: list[str] = []
        monkeypatch.setattr(migration["op"], "execute", statements.append)
        migration["upgrade"]()
        for statement in statements:
            await admin.execute(statement)

        user, contest = uuid4(), uuid4()
        insert = (
            "INSERT INTO contest_notifications(contest_id,user_id,kind,payload) "
            "VALUES ($1,$2,'test','{}') RETURNING id"
        )
        for _ in range(60):
            await admin.fetchval(insert, contest, user)
        tx = first.transaction()
        await tx.start()
        low = await first.fetchval(insert, contest, user)
        pending = asyncio.create_task(second.fetchval(insert, contest, user))
        try:
            await asyncio.sleep(0.2)
            assert not pending.done(), "concurrent insert overtook an open transaction"
            store = PostgresContestData(admin)  # type: ignore[arg-type]
            page = await store.notifications(user, 0)
            boundary = int(page[-1]["id"])
            await tx.commit()
            high = await asyncio.wait_for(pending, 5)
            assert high > low
            older = await store.notifications(user, 0, boundary)
            newest = await store.notifications(user, 0)
            assert low in {int(row["id"]) for row in newest}
            assert high in {int(row["id"]) for row in newest}
            assert all(int(row["id"]) < boundary for row in older)
        finally:
            if not pending.done():
                await tx.rollback()
                await asyncio.wait_for(pending, 5)
    finally:
        await first.close()
        await second.close()
        await admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await admin.close()
