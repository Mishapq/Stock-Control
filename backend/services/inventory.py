"""Stock rules. Every quantity change goes through move(), so the movement
journal and the stock table can never disagree."""
from datetime import datetime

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


def move(c, user, kind, product, qty, from_id=None, to_id=None, doc="", note="", unit_cost=None):
    if from_id:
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
