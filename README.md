**Deutsch** · [English](README.en.md)

# tb-mcp – Claude fragt mein Handelssystem

Ein MCP-Server, über den Claude Fragen zur Handelshistorie meines
automatisierten Handelssystems [tb](https://github.com/BorisGamburg/tb)
beantworten kann, zum Beispiel:

> „Wie viel Funding und wie viele Gebühren habe ich im November auf der
> Short-Seite von BATUSDT bezahlt?“

Claude ruft dafür die passende Funktion auf, bekommt die Zahlen aus
PostgreSQL und antwortet in normaler Sprache.

## Grundsätze

- **Nur lesen, doppelt abgesichert:** eigener Datenbanknutzer nur mit
  `SELECT`-Recht auf drei Tabellen, zusätzlich jede Verbindung im
  Read-only-Modus. Geprüft: Selbst wenn der Read-only-Modus abgeschaltet
  wird, scheitert ein `DELETE` am fehlenden Recht.
- **Keine Verbindung zur Außenwelt:** Der Server spricht nur mit der
  Datenbank, nie mit der Börse. Das laufende Handelssystem bleibt unberührt.
- **Kein freies SQL von der KI:** nur fest definierte Funktionen mit
  geprüften Parametern (Symbol, Seite, Datumsbereich, Limit).
- **Nachvollziehbares Protokoll:** Jeder Aufruf wird als JSON-Zeile
  protokolliert: Zeit, Funktion, Parameter, Ergebnis, Dauer.
- **Strenge Konfiguration:** Fehlt eine Umgebungsvariable, startet der
  Server nicht.

## Funktionen

| Funktion | Antwort |
|---|---|
| `list_symbols` | Symbole mit Ausführungen: Anzahl, erste und letzte Ausführung |
| `side_cashflow` | Cashflow einer Positionsseite in einem Zeitraum: Trades, Gebühren, Funding, Mengenänderung |
| `daily_summary` | pro Tag: Trades, Umsatz, Gebühren, Funding Short/Long |
| `recent_executions` | letzte Ausführungen eines Symbols |
| `bot_orders` | Orders der Bots, filterbar nach Bot, Symbol, Status |
| `data_freshness` | bis wann die Daten mit Bybit abgeglichen sind |

Die Zuordnung der Ausführungen zu Short und Long folgt denselben Regeln
wie `proxy_server/cashflow_mng.py` im Handelssystem. Liegt ein Zeitraum
außerhalb des abgeglichenen Bereichs, steht in der Antwort ein Hinweis,
damit Claude unvollständige Daten nicht als vollständig darstellt.

## Installation

```bash
git clone https://github.com/BorisGamburg/tb_mcp.git
cd tb_mcp
python3 -m venv .venv
.venv/bin/pip install -e .
```

Datenbanknutzer anlegen (als Eigentümer der Handelsdatenbank):

```bash
psql -d <datenbank> -v pw="'<passwort>'" -f sql/readonly_user.sql
```

## Mit Claude Code verbinden

```bash
claude mcp add \
  --env TB_MCP_PG_DSN="postgresql://tb_mcp_reader:<passwort>@localhost:5432/<datenbank>" \
  --env TB_MCP_AUDIT_LOG="$HOME/tb-mcp-audit.jsonl" \
  --transport stdio tb-trading \
  -- "$PWD/.venv/bin/tb-mcp"

claude mcp list
```

## Tests

Die Tests laufen gegen eine echte, **leere** Testdatenbank (nie die
Handelsdatenbank):

```bash
.venv/bin/pip install -e ".[test]"
TB_MCP_TEST_DSN="postgresql://...@localhost/tbtest" .venv/bin/pytest -q
```

Geprüft werden die Cashflow-Berechnung, die Trennung von Short und Long,
die Hinweise zur Datenvollständigkeit, die Ablehnung ungültiger
Parameter, der Read-only-Schutz und ein vollständiger Aufruf über den
MCP-Server samt Protokolleintrag.

## Was noch fehlt

- Unrealisierter PnL offener Positionen (dafür wäre der aktuelle Preis
  nötig, also eine Verbindung zur Börse).
- Geschlossene Lots und realisierter PnL wie in `tools/calc_closed_lots.py`.
- Zugriff aus der Claude-App im Browser: dafür müsste der Server per
  HTTPS mit Authentifizierung erreichbar sein. Für eine Datenbank mit
  echten Handelsdaten bewusst noch nicht gemacht.
