"""Stock rules. Every quantity change goes through move(), so the movement
journal and the stock table can never disagree.

Goods with a shelf life (products.shelf_life_days > 0) are also tracked in
batches: one row per expiry date and location. Stock leaves the batch that
expires first (FEFO). Expired batches are never sold, and write-offs and
stocktake losses take them first.
"""
from datetime import date, datetime, timedelta

from fastapi import HTTPException


def now():
    return str(datetime.now())[:19]


def location(c, kind):
    return c.one("SELECT id FROM locations WHERE kind = ?", (kind,))["id"]


def get_product(c, product_id):
    p = c.one("SELECT * FROM products WHERE id = ? AND active = 1", (product_id,))
    if not p:
        raise HTTPException(404, "Product not found or archived.")
    return p


# ---------- batches ----------
def default_expiry(product):
    return (date.today() + timedelta(days=int(product["shelf_life_days"]))).isoformat()


def add_batch(c, product_id, location_id, qty, expires_on):
    row = c.one("SELECT id FROM batches WHERE product_id = ? AND location_id = ? AND expires_on = ?",
                (product_id, location_id, expires_on))
    if row:
        c.run("UPDATE batches SET qty = qty + ? WHERE id = ?", (qty, row["id"]))
    else:
        c.run("INSERT INTO batches (product_id, location_id, qty, expires_on) VALUES (?,?,?,?)",
              (product_id, location_id, qty, expires_on))


def take_batches(c, product_id, location_id, qty, expired_first=False):
    """Remove qty from the batches of one location and return [(expires_on, qty)].
    Normal order: the batch that expires first, expired batches last (they must not be sold).
    expired_first=True is for write-offs and stocktake losses."""
    rows = c.all("SELECT id, qty, expires_on FROM batches WHERE product_id = ? AND location_id = ? "
                 "ORDER BY expires_on, id", (product_id, location_id))
    today = date.today().isoformat()
    stale = [r for r in rows if r["expires_on"] < today]
    fresh = [r for r in rows if r["expires_on"] >= today]
    taken = []
    for r in (stale + fresh if expired_first else fresh + stale):
        if qty <= 0:
            break
        n = min(r["qty"], qty)
        if n == r["qty"]:
            c.run("DELETE FROM batches WHERE id = ?", (r["id"],))
        else:
            c.run("UPDATE batches SET qty = qty - ? WHERE id = ?", (n, r["id"]))
        taken.append((r["expires_on"], n))
        qty -= n
    return taken


def expired_qty(c, product_id, location_id):
    row = c.one("SELECT COALESCE(SUM(qty), 0) AS q FROM batches WHERE product_id = ? AND location_id = ? "
                "AND expires_on < ?", (product_id, location_id, date.today().isoformat()))
    return int(row["q"])


def sync_batches(c, product):
    """Make batches agree with stock after a product gets or loses a shelf life.
    Goods already in stock get the default expiry date, which is the best available guess."""
    pid = product["id"]
    if int(product["shelf_life_days"]) <= 0:
        c.run("DELETE FROM batches WHERE product_id = ?", (pid,))
        return
    for s in c.all("SELECT location_id, qty FROM stock WHERE product_id = ?", (pid,)):
        tracked = c.one("SELECT COALESCE(SUM(qty), 0) AS q FROM batches WHERE product_id = ? AND location_id = ?",
                        (pid, s["location_id"]))["q"]
        if s["qty"] > tracked:
            add_batch(c, pid, s["location_id"], int(s["qty"] - tracked), default_expiry(product))
        elif s["qty"] < tracked:
            take_batches(c, pid, s["location_id"], int(tracked - s["qty"]), expired_first=True)


# ---------- movements ----------
def move(c, user, kind, product, qty, from_id=None, to_id=None, doc="", note="", unit_cost=None, expires_on=None):
    perishable = int(product.get("shelf_life_days") or 0) > 0
    if from_id:
        if kind == "sale" and perishable:
            old = expired_qty(c, product["id"], from_id)
            if old:
                have = c.one("SELECT COALESCE(qty, 0) AS qty FROM stock WHERE product_id = ? AND location_id = ?",
                             (product["id"], from_id))
                if qty > (have["qty"] if have else 0) - old:
                    raise HTTPException(409, f"{product['name']}: {old} expired units must be written off first.")
        # The condition makes overselling impossible even with parallel checkouts.
        done = c.run("UPDATE stock SET qty = qty - ? WHERE product_id = ? AND location_id = ? AND qty >= ?",
                     (qty, product["id"], from_id, qty))
        if not done:
            row = c.one("SELECT l.name, COALESCE(s.qty, 0) AS qty FROM locations l LEFT JOIN stock s "
                        "ON s.location_id = l.id AND s.product_id = ? WHERE l.id = ?", (product["id"], from_id))
            raise HTTPException(409, f"{product['name']}: only {row['qty']} in {row['name']}, {qty} needed.")
    if to_id:
        c.run("INSERT INTO stock (product_id, location_id, qty) VALUES (?,?,?) "
              "ON CONFLICT (product_id, location_id) DO UPDATE SET qty = stock.qty + excluded.qty",
              (product["id"], to_id, qty))
    if perishable:
        taken = []
        if from_id:
            taken = take_batches(c, product["id"], from_id, qty, expired_first=kind in ("writeoff", "count"))
        if to_id:
            for expiry, n in taken:                                  # a transfer keeps the expiry dates
                add_batch(c, product["id"], to_id, n, expiry)
            rest = qty - sum(n for _, n in taken)
            if rest > 0:                                             # receipts, counted surplus
                add_batch(c, product["id"], to_id, rest, expires_on or default_expiry(product))
    ts = now()
    c.run("INSERT INTO movements (ts, day, type, product_id, from_id, to_id, qty, unit_price, unit_cost, "
          "user_id, doc, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
          (ts, ts[:10], kind, product["id"], from_id, to_id, qty, product["price"],
           product["cost"] if unit_cost is None else unit_cost, user["id"], doc, note))
    sync_alerts(c, product["id"])


def count(c, user, product, location_id, counted, note):
    """Stocktake: set the real quantity and journal the difference."""
    row = c.one("SELECT qty FROM stock WHERE product_id = ? AND location_id = ?", (product["id"], location_id))
    diff = counted - (row["qty"] if row else 0)
    if diff > 0:
        move(c, user, "count", product, diff, to_id=location_id, note=note)
    elif diff < 0:
        move(c, user, "count", product, -diff, from_id=location_id, note=note)
    return diff


def sync_alerts(c, product_id):
    """Open alerts that apply now and close those that no longer do."""
    r = c.one("SELECT p.min_stock, p.active, COALESCE(SUM(s.qty), 0) AS total, "
              "COALESCE(SUM(CASE WHEN l.kind = 'floor' THEN s.qty ELSE 0 END), 0) AS shelf "
              "FROM products p LEFT JOIN stock s ON s.product_id = p.id "
              "LEFT JOIN locations l ON l.id = s.location_id "
              "WHERE p.id = ? GROUP BY p.id, p.min_stock, p.active", (product_id,))
    state = {
        "out": r["total"] == 0,
        "low": 0 < r["total"] <= r["min_stock"],
        "refill": r["total"] > 0 and r["shelf"] == 0,
    }
    for kind, on in state.items():
        if on and r["active"]:
            c.run("INSERT INTO alerts (product_id, kind, created_at) VALUES (?,?,?) ON CONFLICT DO NOTHING",
                  (product_id, kind, now()))
        else:
            c.run("UPDATE alerts SET resolved_at = ? WHERE product_id = ? AND kind = ? AND resolved_at IS NULL",
                  (now(), product_id, kind))
