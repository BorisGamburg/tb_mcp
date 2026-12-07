[Deutsch](README.md) · **English**

# tb-mcp – Claude asks my trading system

An MCP server that lets Claude answer questions about the trade history
of my automated trading system [tb](https://github.com/BorisGamburg/tb),
for example:

> "How much funding and how many fees did I pay in November on the short
> side of BATUSDT?"

Claude calls the matching function, gets the numbers from PostgreSQL and
answers in plain language.

## Principles

- **Read-only, secured twice:** a dedicated database user with `SELECT`
  on three tables only, and every connection in read-only mode on top.
  Tested: even with read-only mode switched off, a `DELETE` fails for
  lack of permission.
- **No connection to the outside world:** the server only talks to the
  database, never to the exchange. The running trading system is not
  touched.
- **No free-form SQL from the AI:** only fixed functions with validated
  parameters (symbol, side, date range, limit).
- **Traceable log:** every call is logged as a JSON line: time, function,
  parameters, outcome, duration.
- **Strict configuration:** if an environment variable is missing, the
  server does not start.

## Functions

| Function | Answer |
|---|---|
| `list_symbols` | symbols with executions: count, first and last execution |
| `side_cashflow` | cash flow of one position side over a period: trades, fees, funding, size change |
| `daily_summary` | per day: trades, traded value, fees, funding short/long |
| `recent_executions` | latest executions of a symbol |
| `bot_orders` | orders of the bots, filterable by bot, symbol and status |
| `data_freshness` | up to when the data is reconciled with Bybit |

Executions are assigned to short and long by the same rules as
`proxy_server/cashflow_mng.py` in the trading system. If a period lies
outside the reconciled range, the answer says so, so that Claude does not
present incomplete data as complete.

## Installation

```bash
git clone https://github.com/BorisGamburg/tb_mcp.git
cd tb_mcp
python3 -m venv .venv
.venv/bin/pip install -e .
```

Create the database user (as owner of the trading database):

```bash
psql -d <database> -v pw="'<password>'" -f sql/readonly_user.sql
```

## Connect to Claude Code

```bash
claude mcp add \
  --env TB_MCP_PG_DSN="postgresql://tb_mcp_reader:<password>@localhost:5432/<database>" \
  --env TB_MCP_AUDIT_LOG="$HOME/tb-mcp-audit.jsonl" \
  --transport stdio tb-trading \
  -- "$PWD/.venv/bin/tb-mcp"

claude mcp list
```

## Tests

The tests run against a real, **empty** test database (never the
trading database):

```bash
.venv/bin/pip install -e ".[test]"
TB_MCP_TEST_DSN="postgresql://...@localhost/tbtest" .venv/bin/pytest -q
```

They check the cash flow calculation, the separation of short and long,
the data completeness notes, rejection of invalid parameters, the
read-only protection and a full call through the MCP server including
its log entry.

## Not done yet

- Unrealised PnL of open positions (needs the current price, i.e. a
  connection to the exchange).
- Closed lots and realised PnL as in `tools/calc_closed_lots.py`.
- Access from the Claude app in the browser: the server would have to be
  reachable via HTTPS with authentication. Deliberately not done yet for
  a database with real trading data.
