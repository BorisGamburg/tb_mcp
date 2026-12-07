-- Read-only database user for tb-mcp.
-- Run as the owner of the trading database, e.g.:
--   psql -d <database> -v pw="'<password>'" -f sql/readonly_user.sql
--
-- The user can only read the three tables the MCP server needs.
-- On top of that, every session of this user is read-only by default.

CREATE ROLE tb_mcp_reader LOGIN PASSWORD :pw;

GRANT CONNECT ON DATABASE :"DBNAME" TO tb_mcp_reader;
GRANT USAGE ON SCHEMA public TO tb_mcp_reader;
GRANT SELECT ON bybit_executions, bybit_executions_sync, bot_orders TO tb_mcp_reader;

ALTER ROLE tb_mcp_reader SET default_transaction_read_only = on;
