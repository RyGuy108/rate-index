"""Read quotes from CSV, and keep them in SQLite for the API."""

import csv
import json
import sqlite3
from datetime import datetime, timezone


def when(text):
    """Unix seconds from a number or an ISO 8601 time (UTC when no offset is given)."""
    text = str(text).strip()
    try:
        return float(text)
    except ValueError:
        pass
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        if "at" in r:
            r["at"] = when(r["at"])
    return rows


class Store:
    KINDS = ("freight", "gpu_price", "gpu_log")

    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS rows (id INTEGER PRIMARY KEY, kind TEXT, row TEXT)")

    def add(self, kind, row):
        if kind not in self.KINDS:
            raise ValueError(f"unknown kind {kind}")
        self.db.execute("INSERT INTO rows (kind, row) VALUES (?, ?)", (kind, json.dumps(row)))
        self.db.commit()

    def rows(self, kind):
        return [json.loads(r[0]) for r in self.db.execute("SELECT row FROM rows WHERE kind=? ORDER BY id",
                                                           (kind,))]
