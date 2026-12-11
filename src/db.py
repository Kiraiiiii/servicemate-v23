"""Database layer: one SQLite file for business data, memory and saved state."""
import os
import sqlite3
from pathlib import Path

DB_PATH = Path(os.environ.get("SERVICEMATE_DB") or Path(__file__).resolve().parent.parent / "data" / "servicemate.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  account_id TEXT PRIMARY KEY,
  plan       TEXT NOT NULL,              -- shared fact
  address    TEXT NOT NULL               -- shared fact
);
CREATE TABLE IF NOT EXISTS members (
  member_id    TEXT PRIMARY KEY,
  account_id   TEXT NOT NULL REFERENCES accounts(account_id),
  display_name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cars (
  car_id TEXT PRIMARY KEY, model TEXT NOT NULL, car_type TEXT NOT NULL,
  transmission TEXT NOT NULL, city TEXT NOT NULL, daily_rate INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS reservations (
  reservation_id  TEXT PRIMARY KEY,
  car_id          TEXT NOT NULL REFERENCES cars(car_id),
  account_id      TEXT NOT NULL,
  member_id       TEXT NOT NULL,         -- who booked it (private history)
  start_date      TEXT NOT NULL,
  end_date        TEXT NOT NULL,
  total_price     INTEGER NOT NULL,
  status          TEXT NOT NULL,         -- 'booked' | 'cancelled'
  idempotency_key TEXT UNIQUE,           -- blocks duplicate bookings
  created_at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memories (
  memory_id      INTEGER PRIMARY KEY,
  account_id     TEXT NOT NULL,
  scope          TEXT NOT NULL,          -- 'account' or 'member:M1'
  key            TEXT NOT NULL,
  value          TEXT NOT NULL,
  importance     INTEGER NOT NULL DEFAULT 1,
  consent        INTEGER NOT NULL,
  updated_at     TEXT NOT NULL,
  source_session TEXT,
  UNIQUE(account_id, scope, key)         -- a changed fact replaces the old one
);
CREATE TABLE IF NOT EXISTS sessions (
  session_id   TEXT PRIMARY KEY,
  account_id   TEXT NOT NULL,
  member_id    TEXT NOT NULL,
  session_date TEXT NOT NULL,
  state_json   TEXT,                     -- saved conversation state (restart)
  summary      TEXT                      -- what happened (episodic memory)
);
"""


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row          # rows behave like dicts: row["car_id"]
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()