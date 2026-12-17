import asyncio
import os

import asyncpg
import pytest

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL integration-test database"
)

from signal_lifecycle import ensure_signal_lifecycle_schema


def test_lifecycle_migration_is_idempotent_and_supports_statuses():
    async def run():
        conn = await asyncpg.connect(os.environ["TEST_DATABASE_URL"])
        try:
            await conn.execute("CREATE SCHEMA IF NOT EXISTS signal_lifecycle_test")
            await conn.execute("SET search_path TO signal_lifecycle_test")
            await conn.execute("DROP TABLE IF EXISTS signals CASCADE")
            await conn.execute("""
                CREATE TABLE signals (
                    id BIGSERIAL PRIMARY KEY,
                    coin TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'ACTIVE'
                )
            """)
            await ensure_signal_lifecycle_schema(conn)
            await ensure_signal_lifecycle_schema(conn)

            columns = await conn.fetch("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema='signal_lifecycle_test' AND table_name='signals'
            """)
            names = {row["column_name"] for row in columns}
            assert {"signal_candle_time", "expires_at", "activated_at", "telegram_message_id"} <= names

            pending_id = await conn.fetchval("""
                INSERT INTO signals (coin, direction, status)
                VALUES ('BTC', 'LONG', 'PENDING') RETURNING id
            """)
            await conn.execute("UPDATE signals SET status='ACTIVE', activated_at=NOW() WHERE id=$1", pending_id)
            await conn.execute("UPDATE signals SET status='WIN' WHERE id=$1", pending_id)

            cancelled_id = await conn.fetchval("""
                INSERT INTO signals (coin, direction, status)
                VALUES ('ETH', 'SHORT', 'PENDING') RETURNING id
            """)
            await conn.execute("UPDATE signals SET status='CANCELLED' WHERE id=$1", cancelled_id)
            statuses = await conn.fetchval("SELECT string_agg(status, ',' ORDER BY id) FROM signals")
            assert statuses == "WIN,CANCELLED"
        finally:
            await conn.execute("DROP SCHEMA IF EXISTS signal_lifecycle_test CASCADE")
            await conn.close()

    asyncio.run(run())
