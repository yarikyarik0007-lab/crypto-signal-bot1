"""Real PostgreSQL integration tests for transactional outbox.

Run with TEST_DATABASE_URL set to a disposable PostgreSQL database. These tests
use a dedicated temporary schema and never connect to production unless that URL
is explicitly supplied by the caller.
"""
import os
import subprocess
import sys
import uuid
from unittest.mock import AsyncMock, patch

import asyncpg
import pytest
import pytest_asyncio

import bot

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not configured; PostgreSQL integration tests skipped",
)


@pytest_asyncio.fixture
async def pg_env():
    admin = await asyncpg.connect(TEST_DATABASE_URL)
    schema = "outbox_test_" + uuid.uuid4().hex[:12]
    await admin.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(
        TEST_DATABASE_URL,
        min_size=1,
        max_size=4,
        server_settings={"search_path": schema},
    )
    try:
        async with pool.acquire() as conn:
            await conn.execute("""
                CREATE TABLE signals (
                    id BIGSERIAL PRIMARY KEY,
                    coin TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    entry_price DOUBLE PRECISION,
                    stop_loss DOUBLE PRECISION,
                    take_profit DOUBLE PRECISION,
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    result_r DOUBLE PRECISION,
                    entry_reason TEXT,
                    strategy_version TEXT,
                    source TEXT NOT NULL DEFAULT 'live',
                    regime TEXT,
                    score SMALLINT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    closed_at TIMESTAMPTZ
                )
            """)
            await conn.execute("""
                CREATE TABLE outbox (
                    id BIGSERIAL PRIMARY KEY,
                    signal_id BIGINT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'telegram_channel',
                    payload JSONB NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (status IN ('PENDING', 'SENT', 'FAILED')),
                    attempts INT NOT NULL DEFAULT 0,
                    last_error TEXT,
                    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    sent_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
        yield pool, schema
    finally:
        await pool.close()
        await admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await admin.close()


def valid_signal():
    return {
        "coin": "BTC", "direction": "SHORT", "entry_price": 100.0,
        "sl_price": 101.0, "tp_price": 98.0, "rr": 2.0,
        "regime": "TREND_DOWN", "reason": "postgres-integration-test",
    }


@pytest.mark.asyncio
async def test_real_transaction_rolls_back_signal_if_outbox_insert_fails(pg_env):
    pool, schema = pg_env
    async with pool.acquire() as conn:
        await conn.execute(f"""
            CREATE FUNCTION "{schema}".reject_outbox_insert() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'forced outbox failure'; END $$
        """)
        await conn.execute(f"""
            CREATE TRIGGER reject_outbox BEFORE INSERT ON outbox
            FOR EACH ROW EXECUTE FUNCTION "{schema}".reject_outbox_insert()
        """)

    previous_pool = bot._DB_POOL
    previous_outbox_ready = bot._OUTBOX_READY
    bot._DB_POOL = pool
    bot._OUTBOX_READY = True
    try:
        assert await bot.save_live_signal(valid_signal(), source="live") == -1
    finally:
        bot._DB_POOL = previous_pool
        bot._OUTBOX_READY = previous_outbox_ready

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM signals") == 0
        assert await conn.fetchval("SELECT COUNT(*) FROM outbox") == 0


@pytest.mark.asyncio
async def test_two_real_connections_do_not_claim_same_locked_task(pg_env):
    pool, _ = pg_env
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO outbox (signal_id, payload) VALUES (1, $1::jsonb)",
            '{"coin":"BTC"}',
        )

    claim_sql = """
        WITH candidate AS (
            SELECT id FROM outbox
            WHERE status = 'PENDING' AND kind = 'telegram_channel'
              AND next_attempt_at <= NOW()
            ORDER BY next_attempt_at, id
            LIMIT 1 FOR UPDATE SKIP LOCKED
        )
        UPDATE outbox AS o
        SET attempts = o.attempts + 1,
            next_attempt_at = NOW() + ($1::int * INTERVAL '1 second')
        FROM candidate
        WHERE o.id = candidate.id
        RETURNING o.id
    """
    async with pool.acquire() as first, pool.acquire() as second:
        async with first.transaction():
            first_id = await first.fetchval(claim_sql, 300)
            assert first_id is not None
            # Keep the first row lock while a second independent connection claims.
            second_id = await second.fetchval(claim_sql, 300)
            assert second_id is None

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT attempts FROM outbox WHERE id = $1", first_id) == 1


@pytest.mark.asyncio
async def test_pending_task_survives_real_process_restart(pg_env):
    """A fresh OS process can recover a task left pending by the previous process."""
    _, schema = pg_env
    env = {**os.environ, "TEST_DATABASE_URL": TEST_DATABASE_URL, "OUTBOX_TEST_SCHEMA": schema}

    writer_script = r"""
import asyncio, os, asyncpg
async def main():
    pool = await asyncpg.create_pool(
        os.environ["TEST_DATABASE_URL"],
        server_settings={"search_path": os.environ["OUTBOX_TEST_SCHEMA"]},
    )
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO outbox (signal_id, payload) VALUES ($1, $2::jsonb)",
                777, '{"coin":"BTC","reason":"process-restart-check"}',
            )
    finally:
        await pool.close()
asyncio.run(main())
"""
    writer = subprocess.run(
        [sys.executable, "-c", writer_script],
        env=env, capture_output=True, text=True, timeout=20,
    )
    assert writer.returncode == 0, writer.stderr

    # This is a second OS process, not a reopened pool in the original process.
    reader_script = r"""
import asyncio, os, asyncpg
async def main():
    pool = await asyncpg.create_pool(
        os.environ["TEST_DATABASE_URL"],
        server_settings={"search_path": os.environ["OUTBOX_TEST_SCHEMA"]},
    )
    try:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT signal_id, status, payload->>'reason' AS reason "
                "FROM outbox WHERE signal_id = 777 ORDER BY id DESC LIMIT 1"
            )
            assert row is not None, "pending task missing after process restart"
            assert row["status"] == "PENDING", row["status"]
            assert row["reason"] == "process-restart-check", row["reason"]
            print("RECOVERED_PENDING_TASK", row["signal_id"], row["status"])
    finally:
        await pool.close()
asyncio.run(main())
"""
    reader = subprocess.run(
        [sys.executable, "-c", reader_script],
        env=env, capture_output=True, text=True, timeout=20,
    )
    assert reader.returncode == 0, reader.stderr
    assert "RECOVERED_PENDING_TASK 777 PENDING" in reader.stdout


@pytest.mark.asyncio
async def test_pending_task_survives_pool_reconnect(pg_env):
    pool, schema = pg_env
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO outbox (signal_id, payload) VALUES (7, $1::jsonb)",
            '{"coin":"ETH","reason":"restart-check"}',
        )
    await pool.close()
    reopened = await asyncpg.create_pool(
        TEST_DATABASE_URL,
        min_size=1,
        max_size=2,
        server_settings={"search_path": schema},
    )
    try:
        async with reopened.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT signal_id, status, payload->>'reason' AS reason FROM outbox"
            )
            assert row["signal_id"] == 7
            assert row["status"] == "PENDING"
            assert row["reason"] == "restart-check"
    finally:
        await reopened.close()



@pytest.mark.asyncio
async def test_personal_risk_and_journal_schema_is_idempotent_and_user_scoped(pg_env):
    pool, _ = pg_env
    async with pool.acquire() as conn:
        await bot.ensure_personal_tables(conn)
        await bot.ensure_personal_tables(conn)
        signal_id = await conn.fetchval(
            "INSERT INTO signals (coin, direction, entry_price, stop_loss) "
            "VALUES ('BTC', 'LONG', 100, 95) RETURNING id"
        )
        await conn.execute(
            "INSERT INTO signal_user_actions (signal_id, user_id, decision) "
            "VALUES ($1, 101, 'ENTERED'), ($1, 202, 'SKIPPED')",
            signal_id,
        )
        await conn.execute(
            "INSERT INTO signal_user_prompts (prompt_message_id, user_id, signal_id, kind) "
            "VALUES (555, 101, $1, 'ENTRY'), (555, 202, $1, 'COSTS')",
            signal_id,
        )
        await conn.execute(
            "INSERT INTO user_risk_settings (user_id, capital, risk_pct, market) "
            "VALUES (101, 2500, 0.5, 'perpetual'), (202, 800, 1, 'spot')"
        )
        await conn.execute("""
            UPDATE signal_user_actions
            SET actual_entry_price = 100, exit_price = 110,
                actual_quantity = 2, capital_at_entry = 1000,
                entry_fee_usd = 0.2, exit_fee_usd = 0.22,
                funding_fee_usd = 0.1, closed_at = NOW()
            WHERE signal_id = $1 AND user_id = 101
        """, signal_id)
        pnl = await bot._recalculate_user_realized_pnl(conn, signal_id, 101)
        stored_pnl = await conn.fetchval(
            "SELECT realized_pnl_usd FROM signal_user_actions WHERE signal_id = $1 AND user_id = 101",
            signal_id,
        )
        action_count = await conn.fetchval(
            "SELECT COUNT(*) FROM signal_user_actions WHERE signal_id = $1",
            signal_id,
        )
        prompt_count = await conn.fetchval(
            "SELECT COUNT(*) FROM signal_user_prompts WHERE prompt_message_id = 555",
        )
        user_101 = await conn.fetchrow(
            "SELECT capital, risk_pct, market FROM user_risk_settings WHERE user_id = 101"
        )
        user_202 = await conn.fetchrow(
            "SELECT capital, risk_pct, market FROM user_risk_settings WHERE user_id = 202"
        )
    assert action_count == 2
    assert prompt_count == 2
    assert tuple(user_101) == (2500, 0.5, "perpetual")
    assert tuple(user_202) == (800, 1, "spot")
    assert pnl.net_pnl_usd == pytest.approx(19.48)
    assert stored_pnl == pytest.approx(19.48)



@pytest.mark.asyncio
async def test_personal_analytics_is_user_scoped_and_calculates_metrics(pg_env):
    pool, _ = pg_env
    async with pool.acquire() as conn:
        await bot.ensure_personal_tables(conn)
        btc_id = await conn.fetchval(
            "INSERT INTO signals (coin, direction, entry_price, stop_loss, take_profit) "
            "VALUES ('BTC', 'LONG', 100, 95, 110) RETURNING id"
        )
        eth_id = await conn.fetchval(
            "INSERT INTO signals (coin, direction, entry_price, stop_loss, take_profit) "
            "VALUES ('ETH', 'SHORT', 100, 105, 90) RETURNING id"
        )
        await conn.execute("""
            INSERT INTO signal_user_actions
                (signal_id, user_id, decision, closed_at, realized_pnl_usd,
                 realized_pnl_pct, realized_r, updated_at)
            VALUES
                ($1, 101, 'ENTERED', NOW(), 19.48, 1.948, 2.0, NOW()),
                ($2, 101, 'ENTERED', NOW(), -5.00, -0.5, -1.0, NOW()),
                ($1, 202, 'ENTERED', NOW(), 100.0, 10.0, 4.0, NOW())
        """, btc_id, eth_id)

    previous_pool = bot._DB_POOL
    bot._DB_POOL = pool
    try:
        report = await bot.render_personal_analytics(101, 30)
    finally:
        bot._DB_POOL = previous_pool

    assert "Закрыто сделок: <b>2</b>" in report
    assert "Победы / убытки: <b>1 / 1</b>" in report
    assert "Win rate: <b>50.0%</b>" in report
    assert "Чистый PnL: <b>+14.48 USDT</b>" in report
    assert "Profit Factor: <b>3.90</b>" in report
    assert "+100.00 USDT" not in report



@pytest.mark.asyncio
async def test_personal_trade_monitor_notifies_once_per_state_and_tracks_stop(pg_env):
    pool, _ = pg_env
    async with pool.acquire() as conn:
        await bot.ensure_personal_tables(conn)
        signal_id = await conn.fetchval(
            "INSERT INTO signals (coin, direction, entry_price, stop_loss, take_profit) "
            "VALUES ('BTC', 'LONG', 100, 95, 110) RETURNING id"
        )
        await conn.execute(
            "INSERT INTO user_risk_settings (user_id, capital, risk_pct, market, monitor_enabled) "
            "VALUES (101, 1000, 1, 'spot', TRUE)"
        )
        await conn.execute("""
            INSERT INTO signal_user_actions
                (signal_id, user_id, decision, actual_entry_price, market_at_entry)
            VALUES ($1, 101, 'ENTERED', 100, 'spot')
        """, signal_id)

    previous_pool, previous_bot = bot._DB_POOL, bot._BOT
    bot._DB_POOL = pool
    bot._BOT = AsyncMock()
    try:
        with patch.object(bot, "fetch_current_market_price", new=AsyncMock(return_value=96)):
            await bot.monitor_user_trades()
            await bot.monitor_user_trades()
        assert bot._BOT.send_message.await_count == 1
        async with pool.acquire() as conn:
            state = await conn.fetchval(
                "SELECT last_monitor_alert FROM signal_user_actions WHERE signal_id = $1 AND user_id = 101",
                signal_id,
            )
        assert state == "NEAR_STOP"

        with patch.object(bot, "fetch_current_market_price", new=AsyncMock(return_value=94)):
            await bot.monitor_user_trades()
        assert bot._BOT.send_message.await_count == 2
        async with pool.acquire() as conn:
            state = await conn.fetchval(
                "SELECT last_monitor_alert FROM signal_user_actions WHERE signal_id = $1 AND user_id = 101",
                signal_id,
            )
        assert state == "STOP_HIT"
    finally:
        bot._DB_POOL, bot._BOT = previous_pool, previous_bot
