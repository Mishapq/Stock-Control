"""Expiry control for goods with a shelf life.

A batch can be sold through its expiry date. For every product the forecast is
laid against the batches in FEFO order (the batch that expires first sells
first), and the units that will not be sold in time are reported as "at risk".
"""
from datetime import date

from . import forecast


def at_risk(batches, mean):
    """batches: [(days_left, qty)] sorted by days_left, only unexpired ones.
    mean: forecast of daily sales starting today. Returns the units that will not sell in time."""
    sold, lost = 0.0, 0.0
    tail = float(mean[-7:].mean())                 # beyond the forecast horizon demand stays at its last level
    for days_left, qty in batches:
        days = days_left + 1
        total = float(mean[:days].sum()) + max(0, days - len(mean)) * tail
        can_sell = max(0.0, total - sold)
        take = min(qty, can_sell)
        sold += take
        lost += qty - take
    return lost


def overview(c):
    """One entry per product that has batches, most urgent first."""
    forecasts = forecast.all_forecasts(c)
    today = date.today()
    rows = c.all(
        "SELECT b.id, b.product_id, b.qty, b.expires_on, l.name AS location, p.name, p.sku, p.cost, "
        "p.shelf_life_days FROM batches b JOIN products p ON p.id = b.product_id "
        "JOIN locations l ON l.id = b.location_id WHERE p.active = 1 ORDER BY b.expires_on, b.id")
    products = {}
    for r in rows:
        r["days_left"] = (date.fromisoformat(r["expires_on"]) - today).days
        r["expired"] = r["days_left"] < 0
        p = products.setdefault(r["product_id"], {
            "product_id": r["product_id"], "name": r["name"], "sku": r["sku"], "cost": r["cost"],
            "shelf_life_days": r["shelf_life_days"], "batches": [], "expired_qty": 0, "units": 0})
        p["batches"].append(r)
        p["units"] += r["qty"]
        if r["expired"]:
            p["expired_qty"] += r["qty"]
    out = []
    for p in products.values():
        f = forecasts.get(p["product_id"])
        alive = sorted((b["days_left"], b["qty"]) for b in p["batches"] if not b["expired"])
        p["risk_qty"] = round(at_risk(alive, f["forecast"]), 1) if f and alive else 0.0
        p["risk_value"] = round((p["risk_qty"] + p["expired_qty"]) * p["cost"], 2)
        p["next_expiry"] = p["batches"][0]["expires_on"]
        p["status"] = "expired" if p["expired_qty"] else "risk" if p["risk_qty"] >= 1 else "ok"
        out.append(p)
    order = {"expired": 0, "risk": 1, "ok": 2}
    return sorted(out, key=lambda p: (order[p["status"]], p["next_expiry"], p["name"]))


def alerts(c):
    """Notifications for the Notifications page: expired batches and units that will not sell in time."""
    found = []
    for p in overview(c):
        if p["expired_qty"]:
            found.append({"kind": "expired", "product_id": p["product_id"], "name": p["name"], "sku": p["sku"],
                          "qty": p["expired_qty"], "expires_on": next(b["expires_on"] for b in p["batches"] if b["expired"])})
        if p["risk_qty"] >= 1:
            found.append({"kind": "expiring", "product_id": p["product_id"], "name": p["name"], "sku": p["sku"],
                          "qty": round(p["risk_qty"]), "expires_on": next(b["expires_on"] for b in p["batches"] if not b["expired"])})
    return found
