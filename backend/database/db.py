"""Thin database layer. SQLite by default, PostgreSQL when DATABASE_URL is set.

SQL in the project uses "?" placeholders and only features both engines share.
"""
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DATABASE_URL = os.environ.get("DATABASE_URL", "")
SQLITE_PATH = os.environ.get("STOCKCONTROL_DB", str(ROOT / "stockcontrol.db"))
IS_PG = DATABASE_URL.startswith("postgres")

if IS_PG:
    import psycopg

    IntegrityError = psycopg.IntegrityError
else:
    IntegrityError = sqlite3.IntegrityError

TABLES = [
    "sessions", "alerts", "batches", "movements", "order_items", "orders", "stock",
    "products", "locations", "suppliers", "categories", "users",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id {PK}, username TEXT NOT NULL UNIQUE, full_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin','manager','salesperson')),
    password_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    expires_at TIMESTAMP NOT NULL);
CREATE TABLE IF NOT EXISTS categories (id {PK}, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS suppliers (
    id {PK}, name TEXT NOT NULL UNIQUE, email TEXT NOT NULL DEFAULT '',
    lead_time_days INTEGER NOT NULL CHECK (lead_time_days BETWEEN 1 AND 30),
    review_days INTEGER NOT NULL DEFAULT 7 CHECK (review_days BETWEEN 1 AND 14),
    lead_time_sd NUMERIC(6,2) NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS locations (
    id {PK}, name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL UNIQUE CHECK (kind IN ('warehouse','floor')));
CREATE TABLE IF NOT EXISTS products (
    id {PK}, sku TEXT NOT NULL UNIQUE, barcode TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    cost NUMERIC(12,2) NOT NULL CHECK (cost >= 0),
    price NUMERIC(12,2) NOT NULL CHECK (price >= 0),
    min_stock INTEGER NOT NULL DEFAULT 0 CHECK (min_stock >= 0),
    pack_size INTEGER NOT NULL DEFAULT 1 CHECK (pack_size >= 1),
    active INTEGER NOT NULL DEFAULT 1,
    shelf_life_days INTEGER NOT NULL DEFAULT 0 CHECK (shelf_life_days >= 0),
    daily_estimate NUMERIC(12,2) NOT NULL DEFAULT 0 CHECK (daily_estimate >= 0));
CREATE TABLE IF NOT EXISTS batches (
    id {PK}, product_id INTEGER NOT NULL REFERENCES products(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    qty INTEGER NOT NULL CHECK (qty > 0), expires_on DATE NOT NULL);
CREATE INDEX IF NOT EXISTS ix_batches_product ON batches(product_id, location_id, expires_on);
CREATE TABLE IF NOT EXISTS stock (
    product_id INTEGER NOT NULL REFERENCES products(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    qty INTEGER NOT NULL DEFAULT 0 CHECK (qty >= 0),
    PRIMARY KEY (product_id, location_id));
CREATE TABLE IF NOT EXISTS orders (
    id {PK}, supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    status TEXT NOT NULL CHECK (status IN ('ordered','received','cancelled')),
    created_at TIMESTAMP NOT NULL, expected_on DATE NOT NULL, closed_at TIMESTAMP,
    user_id INTEGER NOT NULL REFERENCES users(id));
CREATE TABLE IF NOT EXISTS order_items (
    order_id INTEGER NOT NULL REFERENCES orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty INTEGER NOT NULL CHECK (qty > 0), unit_cost NUMERIC(12,2) NOT NULL,
    PRIMARY KEY (order_id, product_id));
CREATE TABLE IF NOT EXISTS movements (
    id {PK}, ts TIMESTAMP NOT NULL, day DATE NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('receipt','sale','transfer','writeoff','count')),
    product_id INTEGER NOT NULL REFERENCES products(id),
    from_id INTEGER REFERENCES locations(id), to_id INTEGER REFERENCES locations(id),
    qty INTEGER NOT NULL CHECK (qty > 0),
    unit_price NUMERIC(12,2) NOT NULL, unit_cost NUMERIC(12,2) NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id),
    doc TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_movements_day ON movements(day, type);
CREATE INDEX IF NOT EXISTS ix_movements_product ON movements(product_id, day);
CREATE TABLE IF NOT EXISTS alerts (
    id {PK}, product_id INTEGER NOT NULL REFERENCES products(id),
    kind TEXT NOT NULL CHECK (kind IN ('out','low','refill')),
    created_at TIMESTAMP NOT NULL, resolved_at TIMESTAMP);
CREATE UNIQUE INDEX IF NOT EXISTS ux_alerts_open
    ON alerts(product_id, kind) WHERE resolved_at IS NULL
"""


def _plain(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    return value


class Conn:
    def __init__(self, raw):
        self.raw = raw

    def _exec(self, sql, params=()):
        cur = self.raw.cursor()
        cur.execute(sql.replace("?", "%s") if IS_PG else sql, tuple(params))
        return cur

    def all(self, sql, params=()):
        cur = self._exec(sql, params)
        names = [c[0] for c in cur.description]
        return [{n: _plain(v) for n, v in zip(names, row)} for row in cur.fetchall()]

    def one(self, sql, params=()):
        rows = self.all(sql, params)
        return rows[0] if rows else None

    def run(self, sql, params=()):
        """Execute a statement and return the number of affected rows."""
        return self._exec(sql, params).rowcount

    def insert(self, sql, params=()):
        return self._exec(sql + " RETURNING id", params).fetchone()[0]

    def many(self, sql, rows):
        cur = self.raw.cursor()
        cur.executemany(sql.replace("?", "%s") if IS_PG else sql, rows)


@contextmanager
def tx():
    """One transaction: commits on success, rolls back on any exception."""
    if IS_PG:
        raw = psycopg.connect(DATABASE_URL)
    else:
        raw = sqlite3.connect(SQLITE_PATH, timeout=15, isolation_level=None)
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute("BEGIN IMMEDIATE")
    try:
        yield Conn(raw)
        raw.commit()
    except BaseException:
        raw.rollback()
        raise
    finally:
        raw.close()


# Columns added after the first release: (table, column, definition)
NEW_COLUMNS = [
    ("products", "shelf_life_days", "INTEGER NOT NULL DEFAULT 0"),
    ("products", "daily_estimate", "NUMERIC(12,2) NOT NULL DEFAULT 0"),
    ("suppliers", "lead_time_sd", "NUMERIC(6,2) NOT NULL DEFAULT 0"),
]


def columns(c, table):
    if IS_PG:
        rows = c.all("SELECT column_name AS name FROM information_schema.columns WHERE table_name = ?", (table,))
    else:
        rows = c.all(f"PRAGMA table_info({table})")
    return {r["name"] for r in rows}


def create_schema(c):
    """Create missing tables and add the columns that older databases do not have yet."""
    pk = "SERIAL PRIMARY KEY" if IS_PG else "INTEGER PRIMARY KEY AUTOINCREMENT"
    for statement in SCHEMA.replace("{PK}", pk).split(";"):
        c.run(statement)
    for table, column, definition in NEW_COLUMNS:
        if column not in columns(c, table):
            c.run(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def drop_all(c):
    for table in TABLES:
        c.run(f"DROP TABLE IF EXISTS {table}")
