"""Read-only queries against the trading database of the tb system.

All functions only read. The connection is opened read-only on top of the
read-only database user (two independent locks), and every statement has a
time limit.

Attribution of executions to a position side follows the same rules as
proxy_server/cashflow_mng.py in the tb repository:
  short (Sell): open = Sell with closed_size = 0, close = Buy with closed_size > 0,
                funding with side = Sell;
  long  (Buy):  open = Buy  with closed_size = 0, close = Sell with closed_size > 0,
                funding with side = Buy.
"""
import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import psycopg2
import psycopg2.extras

EXECUTIONS = "bybit_executions"
SYNC = "bybit_executions_sync"
BOT_ORDERS = "bot_orders"

TRADE_TYPES = ("Trade", "AdlTrade", "BustTrade")
SIDES = {
    "Sell": {"open": "Sell", "close": "Buy", "funding": "Sell"},
    "Buy": {"open": "Buy", "close": "Sell", "funding": "Buy"},
}
MAX_LIMIT = 200
MAX_DAYS = 366
STATEMENT_TIMEOUT_MS = 10_000

_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,30}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")


# --- validation --------------------------------------------------------------

def check_symbol(symbol: str) -> str:
    if not isinstance(symbol, str) or not _SYMBOL_RE.match(symbol):
        raise ValueError(f"invalid symbol {symbol!r}, expected e.g. BATUSDT")
    return symbol


def check_side(side: str) -> str:
    if side not in SIDES:
        raise ValueError(f"invalid side {side!r}, expected 'Sell' (short) or 'Buy' (long)")
    return side


def check_name(value: str, what: str) -> str:
    if not isinstance(value, str) or not _NAME_RE.match(value):
        raise ValueError(f"invalid {what} {value!r}")
    return value


def check_limit(limit: int) -> int:
    if not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")
    return limit


def parse_day(value: str, what: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValueError(f"invalid {what} {value!r}, expected YYYY-MM-DD")


def day_range(date_from: str, date_to: str) -> tuple[datetime, datetime]:
    """Inclusive UTC days -> [start, end) as timestamps."""
    d1, d2 = parse_day(date_from, "date_from"), parse_day(date_to, "date_to")
    if d2 < d1:
        raise ValueError("date_to is before date_from")
    if (d2 - d1).days + 1 > MAX_DAYS:
        raise ValueError(f"period longer than {MAX_DAYS} days")
    start = datetime(d1.year, d1.month, d1.day, tzinfo=timezone.utc)
    end = datetime(d2.year, d2.month, d2.day, tzinfo=timezone.utc) + timedelta(days=1)
    return start, end


# --- output helpers ----------------------------------------------------------

def _out(value):
    """Values that survive JSON exactly: Decimal -> str, datetime -> ISO."""
    if isinstance(value, Decimal):
        return format(value.normalize(), "f") if value != 0 else "0"
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def _rows(cur) -> list[dict]:
    return [{k: _out(v) for k, v in row.items()} for row in cur.fetchall()]


# --- database ----------------------------------------------------------------

class TradingDb:
    def __init__(self, dsn: str):
        if not dsn:
            raise ValueError("database DSN is empty")
        self.dsn = dsn

    @contextmanager
    def _cursor(self):
        conn = psycopg2.connect(
            self.dsn,
            options=f"-c default_transaction_read_only=on -c TimeZone=UTC "
                    f"-c statement_timeout={STATEMENT_TIMEOUT_MS}",
        )
        try:
            conn.set_session(readonly=True, autocommit=False)
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                yield cur
            conn.rollback()
        finally:
            conn.close()

    # 1 ------------------------------------------------------------------------
    def list_symbols(self) -> list[dict]:
        with self._cursor() as cur:
            cur.execute(f"""
                SELECT symbol,
                       COUNT(*) FILTER (WHERE exec_type = ANY(%(trade)s)) AS trades,
                       COUNT(*) FILTER (WHERE exec_type = 'Funding')      AS funding_records,
                       MIN(exec_time) AS first_execution,
                       MAX(exec_time) AS last_execution
                FROM {EXECUTIONS}
                GROUP BY symbol
                ORDER BY MAX(exec_time) DESC
            """, {"trade": list(TRADE_TYPES)})
            return _rows(cur)

    # 2 ------------------------------------------------------------------------
    def side_cashflow(self, symbol: str, side: str, date_from: str, date_to: str) -> dict:
        check_symbol(symbol)
        cfg = SIDES[check_side(side)]
        start, end = day_range(date_from, date_to)
        with self._cursor() as cur:
            cur.execute(f"""
                WITH x AS (
                    SELECT exec_type, side, exec_price, exec_qty,
                           COALESCE(exec_fee, 0) AS fee,
                           COALESCE(closed_size, 0) AS closed
                    FROM {EXECUTIONS}
                    WHERE symbol = %(symbol)s
                      AND exec_time >= %(start)s AND exec_time < %(end)s
                ), t AS (
                    SELECT *, CASE
                        WHEN side = %(open)s  AND closed = 0 THEN 1
                        WHEN side = %(close)s AND closed > 0 THEN -1
                    END AS sign
                    FROM x WHERE exec_type = ANY(%(trade)s)
                )
                SELECT
                  (SELECT COALESCE(SUM(CASE WHEN side = 'Sell' THEN exec_price * exec_qty
                                            ELSE -exec_price * exec_qty END), 0)
                     FROM t WHERE sign IS NOT NULL)                         AS trades_cash,
                  (SELECT COALESCE(SUM(-fee), 0) FROM t WHERE sign IS NOT NULL) AS fees,
                  (SELECT COALESCE(SUM(-fee), 0) FROM x
                     WHERE exec_type = 'Funding' AND side = %(funding)s)    AS funding,
                  (SELECT COALESCE(SUM(sign * exec_qty), 0)
                     FROM t WHERE sign IS NOT NULL)                         AS qty_change,
                  (SELECT COUNT(*) FROM t WHERE sign = 1)                   AS opening_trades,
                  (SELECT COUNT(*) FROM t WHERE sign = -1)                  AS closing_trades
            """, {"symbol": symbol, "start": start, "end": end, "trade": list(TRADE_TYPES),
                  "open": cfg["open"], "close": cfg["close"], "funding": cfg["funding"]})
            row = cur.fetchone()
            freshness = self._freshness(cur, symbol)

        cash = row["trades_cash"] + row["fees"] + row["funding"]
        result = {k: _out(v) for k, v in row.items()}
        result.update(
            symbol=symbol,
            side=side,
            position="short" if side == "Sell" else "long",
            period_utc=f"{date_from} .. {date_to} (inclusive)",
            cash=_out(cash),
            explanation=(
                "cash = trades_cash + fees + funding. trades_cash: sells +, buys -. "
                "fees and funding: + received, - paid. qty_change: change of the "
                "position size in coins over the period. Open position result = "
                "cash - qty * ask (short) or cash + qty * bid (long), if the "
                "position was flat at the start of the period."
            ),
            data_check=self._coverage_warning(freshness, start, end),
        )
        return result

    # 3 ------------------------------------------------------------------------
    def daily_summary(self, symbol: str, date_from: str, date_to: str) -> list[dict]:
        check_symbol(symbol)
        start, end = day_range(date_from, date_to)
        with self._cursor() as cur:
            cur.execute(f"""
                SELECT (exec_time AT TIME ZONE 'UTC')::date AS day_utc,
                       COUNT(*) FILTER (WHERE exec_type = ANY(%(trade)s))  AS trades,
                       COALESCE(SUM(exec_value) FILTER (WHERE exec_type = ANY(%(trade)s)), 0)
                                                                             AS traded_value,
                       COALESCE(SUM(-exec_fee) FILTER (WHERE exec_type = ANY(%(trade)s)), 0)
                                                                             AS fees,
                       COALESCE(SUM(-exec_fee) FILTER (WHERE exec_type = 'Funding'
                                                         AND side = 'Sell'), 0) AS funding_short,
                       COALESCE(SUM(-exec_fee) FILTER (WHERE exec_type = 'Funding'
                                                         AND side = 'Buy'), 0)  AS funding_long
                FROM {EXECUTIONS}
                WHERE symbol = %(symbol)s
                  AND exec_time >= %(start)s AND exec_time < %(end)s
                GROUP BY 1
                ORDER BY 1
            """, {"symbol": symbol, "start": start, "end": end, "trade": list(TRADE_TYPES)})
            return _rows(cur)

    # 4 ------------------------------------------------------------------------
    def recent_executions(self, symbol: str, limit: int) -> list[dict]:
        check_symbol(symbol)
        check_limit(limit)
        with self._cursor() as cur:
            cur.execute(f"""
                SELECT exec_time, exec_type, side, exec_price, exec_qty, exec_value,
                       exec_fee, is_maker, closed_size, order_type, order_link_id
                FROM {EXECUTIONS}
                WHERE symbol = %(symbol)s
                ORDER BY exec_time DESC, exec_id DESC
                LIMIT %(limit)s
            """, {"symbol": symbol, "limit": limit})
            return _rows(cur)

    # 5 ------------------------------------------------------------------------
    def bot_orders(self, limit: int, bot: str | None = None, symbol: str | None = None,
                   status: str | None = None) -> list[dict]:
        check_limit(limit)
        where, params = [], {"limit": limit}
        if bot is not None:
            where.append("bot = %(bot)s"); params["bot"] = check_name(bot, "bot")
        if symbol is not None:
            where.append("symbol = %(symbol)s"); params["symbol"] = check_symbol(symbol)
        if status is not None:
            where.append("status = %(status)s"); params["status"] = check_name(status, "status")
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        with self._cursor() as cur:
            cur.execute(f"""
                SELECT saved_at, bot, symbol, side, status, filled_qty, avg_price, fee, order_id
                FROM {BOT_ORDERS} {clause}
                ORDER BY saved_at DESC
                LIMIT %(limit)s
            """, params)
            return _rows(cur)

    # 6 ------------------------------------------------------------------------
    def data_freshness(self, symbol: str) -> dict:
        check_symbol(symbol)
        with self._cursor() as cur:
            f = self._freshness(cur, symbol)
        return {k: _out(v) for k, v in f.items()} | {
            "explanation": (
                "verified_from..verified_until: period in which the stored executions "
                "were fully reconciled with the Bybit REST API. Executions after "
                "verified_until come from the live WebSocket stream and are usually "
                "complete, but not yet reconciled."
            )
        }

    # helpers --------------------------------------------------------------------
    def _freshness(self, cur, symbol: str) -> dict:
        cur.execute(f"SELECT verified_from, verified_until, updated_at FROM {SYNC} "
                    f"WHERE symbol = %(s)s", {"s": symbol})
        sync = cur.fetchone() or {"verified_from": None, "verified_until": None,
                                  "updated_at": None}
        cur.execute(f"SELECT MAX(exec_time) AS last_execution FROM {EXECUTIONS} "
                    f"WHERE symbol = %(s)s", {"s": symbol})
        return {"symbol": symbol, **sync, **cur.fetchone()}

    @staticmethod
    def _coverage_warning(f: dict, start: datetime, end: datetime) -> str:
        vf, vu = f.get("verified_from"), f.get("verified_until")
        if vf is None:
            return "no reconciliation mark for this symbol: data may be incomplete"
        notes = []
        if start < vf:
            notes.append(f"period starts before the reconciled range ({_out(vf)})")
        if end > vu:
            notes.append(f"period ends after the last reconciliation ({_out(vu)}); "
                         "newer data comes from the live stream")
        return "; ".join(notes) if notes else "ok: period fully reconciled with Bybit"
