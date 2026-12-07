"""Audit log: one JSON line per tool call (time, tool, arguments, outcome)."""
import json
import threading
import time
from datetime import datetime, timezone


class AuditLog:
    def __init__(self, path: str):
        if not path:
            raise ValueError("audit log path is empty")
        self.path = path
        self._lock = threading.Lock()
        # Fail at start-up, not at the first call, if the file is not writable.
        with open(self.path, "a", encoding="utf-8"):
            pass

    def write(self, tool: str, args: dict, ok: bool, started: float,
              rows: int | None = None, error: str | None = None) -> None:
        entry = {
            "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "tool": tool,
            "args": args,
            "ok": ok,
            "duration_ms": round((time.monotonic() - started) * 1000),
        }
        if rows is not None:
            entry["rows"] = rows
        if error is not None:
            entry["error"] = error
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock, open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
