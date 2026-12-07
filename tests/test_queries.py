"""Tests against a real PostgreSQL.

Needs TB_MCP_TEST_DSN: a DSN of an EMPTY scratch database where the test may
create tables (never the trading database). Without it the tests are skipped.
The table definitions below mirror the columns the tb system writes.
"""
import asyncio
import json
import os
from decimal import Decimal

import psycopg2
import pytest

from tb_mcp.audit import AuditLog
from tb_mcp.queries import TradingDb
from tb_mcp.server import build_server

DSN = os.environ.get("TB_MCP_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="TB_MCP_TEST_DSN not set")

SCHEMA = """
DROP TABLE IF EXISTS bybit_executions, bybit_executions_sync, bot_orders;
CREATE TABLE bybit_executions (
    exec_id text, symbol text, exec_time timestamptz, exec_type text, side text,
    exec_price numeric, exec_qty numeric, exec_value numeric, exec_fee numeric,
    fee_rate numeric, fee_currency text, is_maker boolean, order_id text,
    order_link_id text, order_type text, closed_size numeric, raw jsonb,
    PRIMARY KEY (exec_id, side));
CREATE TABLE bybit_executions_sync (
    symbol text PRIMARY KEY, verified_from timestamptz, verified_until timestamptz,
    updated_at timestamptz);
CREATE TABLE bot_orders (
    order_id text PRIMARY KEY, bot text, symbol text, side text, status text,
    filled_qty numeric, avg_price numeric, fee numeric, saved_at timestamptz default now());
"""

# Short side on BATUSDT on 2026-11-10/11:
#   open  Sell 100 @ 0.50  fee 0.03 (paid)
#   open  Sell 100 @ 0.52  fee 0.03
#   close Buy  150 @ 0.48  fee 0.02, closed_size 150
#   funding short: paid 0.01, received 0.004
#   long-side noise: open Buy 10 @ 0.49 (must not count for the short side)
ROWS = [
    ("e1", "BATUSDT", "2026-11-10 08:00+00", "Trade", "Sell", "0.50", "100", "50", "0.03", "0"),
    ("e2", "BATUSDT", "2026-11-10 09:00+00", "Trade", "Sell", "0.52", "100", "52", "0.03", "0"),
    ("e3", "BATUSDT", "2026-11-11 10:00+00", "Trade", "Buy", "0.48", "150", "72", "0.02", "150"),
    ("f1", "BATUSDT", "2026-11-10 16:00+00", "Funding", "Sell", "0.50", "200", "100", "0.01", "0"),
    ("f2", "BATUSDT", "2026-11-11 00:00+00", "Funding", "Sell", "0.50", "200", "100", "-0.004", "0"),
    ("e4", "BATUSDT", "2026-11-11 11:00+00", "Trade", "Buy", "0.49", "10", "4.9", "0.001", "0"),
    ("e5", "HUMAUSDT", "2026-11-12 11:00+00", "Trade", "Sell", "0.03", "1000", "30", "0.01", "0"),
]


@pytest.fixture(scope="module")
def db():
    conn = psycopg2.connect(DSN)
    with conn, conn.cursor() as cur:
        cur.execute(SCHEMA)
        for r in ROWS:
            cur.execute(
                "INSERT INTO bybit_executions (exec_id, symbol, exec_time, exec_type, side,"
                " exec_price, exec_qty, exec_value, exec_fee, closed_size)"
                " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", r)
        cur.execute("INSERT INTO bybit_executions_sync VALUES"
                    " ('BATUSDT', '2026-11-01+00', '2026-11-12 00:00+00', now())")
        cur.execute("INSERT INTO bot_orders (order_id, bot, symbol, side, status, filled_qty,"
                    " avg_price, fee) VALUES ('o1', 'hedge_3', 'BATUSDT', 'Buy', 'Filled',"
                    " '150', '0.48', '0.02')")
    conn.close()
    return TradingDb(DSN)


def test_side_cashflow_short(db):
    r = db.side_cashflow("BATUSDT", "Sell", "2026-11-10", "2026-11-11")
    assert Decimal(r["trades_cash"]) == Decimal("50") + Decimal("52") - Decimal("72")
    assert Decimal(r["fees"]) == Decimal("-0.08")
    assert Decimal(r["funding"]) == Decimal("-0.006")
    assert Decimal(r["cash"]) == Decimal("29.914")
    assert Decimal(r["qty_change"]) == 50
    assert (r["opening_trades"], r["closing_trades"]) == (2, 1)
    assert r["data_check"].startswith("ok")


def test_side_cashflow_long_ignores_short(db):
    r = db.side_cashflow("BATUSDT", "Buy", "2026-11-10", "2026-11-11")
    assert Decimal(r["trades_cash"]) == Decimal("-4.9")
    assert Decimal(r["qty_change"]) == 10


def test_coverage_warning_after_last_reconciliation(db):
    r = db.side_cashflow("BATUSDT", "Sell", "2026-11-10", "2026-11-20")
    assert "after the last reconciliation" in r["data_check"]


def test_daily_summary(db):
    days = db.daily_summary("BATUSDT", "2026-11-10", "2026-11-11")
    assert [d["day_utc"] for d in days] == ["2026-11-10", "2026-11-11"]
    assert days[0]["trades"] == 2 and Decimal(days[0]["funding_short"]) == Decimal("-0.01")
    assert Decimal(days[1]["funding_short"]) == Decimal("0.004")


def test_list_symbols_and_recent(db):
    syms = db.list_symbols()
    assert {s["symbol"] for s in syms} == {"BATUSDT", "HUMAUSDT"}
    recent = db.recent_executions("BATUSDT", 2)
    assert len(recent) == 2 and recent[0]["exec_type"] == "Trade"


def test_bot_orders_filter(db):
    assert len(db.bot_orders(10, bot="hedge_3")) == 1
    assert db.bot_orders(10, bot="pyramid_max") == []


@pytest.mark.parametrize("call", [
    lambda d: d.side_cashflow("bat'; drop", "Sell", "2026-11-10", "2026-11-11"),
    lambda d: d.side_cashflow("BATUSDT", "Short", "2026-11-10", "2026-11-11"),
    lambda d: d.daily_summary("BATUSDT", "2026-11-11", "2026-11-10"),
    lambda d: d.daily_summary("BATUSDT", "2024-01-01", "2026-01-01"),
    lambda d: d.recent_executions("BATUSDT", 500),
])
def test_invalid_input_rejected(db, call):
    with pytest.raises(ValueError):
        call(db)


def test_connection_is_read_only(db):
    with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
        with db._cursor() as cur:
            cur.execute("DELETE FROM bot_orders")


def test_mcp_server_end_to_end(db, tmp_path):
    log = tmp_path / "audit.jsonl"
    server = build_server(db, AuditLog(str(log)))

    async def run():
        tools = {t.name for t in await server.list_tools()}
        assert tools == {"list_symbols", "side_cashflow", "daily_summary",
                         "recent_executions", "bot_orders", "data_freshness"}
        return await server.call_tool("side_cashflow", {
            "symbol": "BATUSDT", "side": "Sell",
            "date_from": "2026-11-10", "date_to": "2026-11-11"})

    result = asyncio.run(run())
    assert "29.914" in str(result)
    entry = json.loads(log.read_text().splitlines()[-1])
    assert entry["tool"] == "side_cashflow" and entry["ok"] is True
