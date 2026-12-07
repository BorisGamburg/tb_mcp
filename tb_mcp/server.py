"""MCP server: lets Claude answer questions about the trades of the tb system.

Read-only. Configuration via environment variables, both required:
  TB_MCP_PG_DSN     DSN of the read-only database user
  TB_MCP_AUDIT_LOG  path of the audit log (JSON lines)
"""
import functools
import os
import sys
import time
from typing import Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from tb_mcp.audit import AuditLog
from tb_mcp.queries import TradingDb

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                            idempotentHint=True, openWorldHint=False)

INSTRUCTIONS = """\
Read-only access to the trade history of an automated crypto futures trading
system on Bybit (USDT linear perpetuals, two-position mode: 'Sell' = short side,
'Buy' = long side). All amounts are in USDT; dates are UTC days.
Start with list_symbols if you do not know the symbol. Check data_check /
data_freshness before presenting results as complete.
"""


def build_server(db: TradingDb, audit: AuditLog) -> MCPServer:
    server = MCPServer(name="tb-trading", instructions=INSTRUCTIONS, version="0.1.0")

    def audited(fn):
        @functools.wraps(fn)
        def wrapper(**kwargs):
            started = time.monotonic()
            try:
                result = fn(**kwargs)
            except Exception as e:
                audit.write(fn.__name__, kwargs, ok=False, started=started,
                            error=f"{type(e).__name__}: {e}")
                raise
            rows = len(result) if isinstance(result, list) else None
            audit.write(fn.__name__, kwargs, ok=True, started=started, rows=rows)
            return result
        return wrapper

    @server.tool(annotations=READ_ONLY)
    @audited
    def list_symbols() -> list[dict]:
        """List all symbols with stored executions: number of trades, number of
        funding records, first and last execution time. Most recent first."""
        return db.list_symbols()

    @server.tool(annotations=READ_ONLY)
    @audited
    def side_cashflow(symbol: str, side: Literal["Sell", "Buy"],
                      date_from: str, date_to: str) -> dict:
        """Cash flow of one position side over a period of UTC days (inclusive):
        trades_cash (sells +, buys -), fees, funding, total cash and the change
        of the position size. side: 'Sell' = short, 'Buy' = long.
        Dates as YYYY-MM-DD. Example: symbol='BATUSDT', side='Sell',
        date_from='2026-11-01', date_to='2026-11-30'."""
        return db.side_cashflow(symbol, side, date_from, date_to)

    @server.tool(annotations=READ_ONLY)
    @audited
    def daily_summary(symbol: str, date_from: str, date_to: str) -> list[dict]:
        """Per UTC day: number of trades, traded value, fees and funding for the
        short and the long side. Dates as YYYY-MM-DD, at most 366 days."""
        return db.daily_summary(symbol, date_from, date_to)

    @server.tool(annotations=READ_ONLY)
    @audited
    def recent_executions(symbol: str, limit: int = 20) -> list[dict]:
        """The most recent executions of a symbol (trades and funding), newest
        first. limit: 1..200."""
        return db.recent_executions(symbol, limit)

    @server.tool(annotations=READ_ONLY)
    @audited
    def bot_orders(limit: int = 20, bot: str | None = None, symbol: str | None = None,
                   status: str | None = None) -> list[dict]:
        """Orders placed by the trading bots, newest first, optionally filtered by
        bot name, symbol and status. limit: 1..200."""
        return db.bot_orders(limit, bot=bot, symbol=symbol, status=status)

    @server.tool(annotations=READ_ONLY)
    @audited
    def data_freshness(symbol: str) -> dict:
        """How complete the stored data is for a symbol: the period reconciled
        with Bybit and the time of the last stored execution."""
        return db.data_freshness(symbol)

    return server


def _required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(f"tb-mcp: environment variable {name} is not set")
    return value


def main() -> None:
    db = TradingDb(_required_env("TB_MCP_PG_DSN"))
    audit = AuditLog(_required_env("TB_MCP_AUDIT_LOG"))
    build_server(db, audit).run("stdio")


if __name__ == "__main__":
    main()
