"""Demand forecasting and order recommendations.

For every product three models compete on past data:
  average  - mean of the last 28 days (the baseline)
  weekday  - recent level multiplied by a day-of-week profile
  poisson  - scikit-learn PoissonRegressor: weekday, trend, yearly season
The model with the lowest error on three past 14-day windows is used. Its
accuracy is then measured on the latest 14 days, which took no part in the choice.

Days when the product was out of stock, or the store had no sales at all, are
skipped: zero sales on such days do not mean zero demand.
"""
import math
import threading
import warnings
from datetime import date, timedelta

import numpy as np
from sklearn.exceptions import ConvergenceWarning
from sklearn.linear_model import PoissonRegressor

HORIZON = 45        # days ahead
WINDOW = 14         # length of a test window
Z = 1.645           # 95 % cycle service level
MODELS = ("average", "weekday", "poisson")
_cache = {}
_lock = threading.Lock()


# ---------- models: (y, ok, weekday of day 0, horizon) -> daily forecast ----------
def average(y, ok, dow0, horizon):
    recent = y[-28:][ok[-28:]]
    if len(recent) == 0:
        recent = y[ok][-28:]
    return np.full(horizon, recent.mean() if len(recent) else 0.0)


def weekday(y, ok, dow0, horizon):
    base = average(y, ok, dow0, horizon)
    start = max(0, len(y) - 84)
    yy, kk = y[start:], ok[start:]
    dow = (dow0 + start + np.arange(len(yy))) % 7
    mean = yy[kk].mean() if kk.any() else 0
    if mean == 0:
        return base
    # Shrink towards 1 so that slow sellers do not get a random "profile".
    profile = np.array([(yy[kk & (dow == d)].sum() + 4 * mean) / ((kk & (dow == d)).sum() + 4) / mean
                        for d in range(7)])
    return base * profile[(dow0 + len(y) + np.arange(horizon)) % 7]


def poisson(y, ok, dow0, horizon):
    n = len(y)
    if ok.sum() < 56 or y[ok].sum() == 0:
        return weekday(y, ok, dow0, horizon)
    t = np.arange(n + horizon)
    columns = [((dow0 + t) % 7 == d).astype(float) for d in range(7)] + [(t - n) / 365]
    if n >= 380:
        columns += [np.sin(2 * np.pi * t / 365.25), np.cos(2 * np.pi * t / 365.25)]
    x = np.column_stack(columns)
    weight = 0.5 ** ((n - 1 - t[:n]) / 120)     # recent days matter more
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ConvergenceWarning)
        model = PoissonRegressor(alpha=1e-3, max_iter=300).fit(x[:n][ok], y[ok], sample_weight=weight[ok])
    ceiling = 2.5 * max(average(y, ok, dow0, 1)[0], 0.2)
    return np.minimum(model.predict(x[n:]), ceiling)


FUNCS = {"average": average, "weekday": weekday, "poisson": poisson}


def wape(error, actual):
    return float(error / actual) if actual > 0 else None


def fit(y, ok, dow0, gap):
    """Choose a model, measure it, forecast HORIZON days from today.
    gap = days between the end of the history and today (normally 0)."""
    n = len(y)
    result = {"model": "average", "abs_error": 0.0, "base_error": 0.0, "actual": 0.0, "tested": False}
    if n >= 4 * WINDOW + 28 and ok.sum() >= 56:
        errors = {m: 0.0 for m in MODELS}
        residuals = {m: [] for m in MODELS}
        for k in (4, 3, 2):
            cut = n - k * WINDOW
            good = ok[cut:cut + WINDOW]
            for m in MODELS:
                diff = (y[cut:cut + WINDOW] - FUNCS[m](y[:cut], ok[:cut], dow0, WINDOW))[good]
                errors[m] += np.abs(diff).sum()
                residuals[m].extend(diff)
        best = min(MODELS, key=lambda m: errors[m])
        cut = n - WINDOW
        good, actual = ok[cut:], y[cut:]
        diff = (actual - FUNCS[best](y[:cut], ok[:cut], dow0, WINDOW))[good]
        base = (actual - average(y[:cut], ok[:cut], dow0, WINDOW))[good]
        all_diff = np.array(residuals[best] + list(diff))
        sigma = math.sqrt((all_diff ** 2).mean()) if len(all_diff) else 0.0
        result.update(model=best, abs_error=float(np.abs(diff).sum()), base_error=float(np.abs(base).sum()),
                      actual=float(actual[good].sum()), tested=bool(good.any()))
    else:
        sigma = float(y[ok].std()) if ok.sum() > 1 else 0.0
    mean = np.maximum(FUNCS[result["model"]](y, ok, dow0, HORIZON + gap)[gap:], 0)
    # Real sales are never steadier than a Poisson process.
    result.update(forecast=mean, sigma=max(sigma, math.sqrt(mean.mean())))
    return result


# ---------- data ----------
def load_history(c, today):
    """Daily sales and a 'usable day' mask for each active product, up to yesterday."""
    rows = c.all("SELECT product_id, day, SUM(CASE WHEN type = 'sale' THEN qty ELSE 0 END) AS sold, "
                 "SUM(CASE WHEN to_id IS NOT NULL THEN qty ELSE 0 END) - "
                 "SUM(CASE WHEN from_id IS NOT NULL THEN qty ELSE 0 END) AS delta "
                 "FROM movements GROUP BY product_id, day ORDER BY day")
    stock = {r["product_id"]: r["qty"] for r in
             c.all("SELECT product_id, SUM(qty) AS qty FROM stock GROUP BY product_id")}
    ids = [r["id"] for r in c.all("SELECT id FROM products WHERE active = 1 ORDER BY id")]
    sale_days = [r["day"] for r in rows if r["sold"] > 0 and r["day"] < today.isoformat()]
    if not sale_days:
        return {pid: None for pid in ids}, 0
    first, last = date.fromisoformat(min(sale_days)), date.fromisoformat(max(sale_days))
    n = (last - first).days + 1
    sold, delta, after = {}, {}, {}
    store = np.zeros(n)
    for r in rows:
        pid, i = r["product_id"], (date.fromisoformat(r["day"]) - first).days
        if pid not in sold:
            sold[pid], delta[pid], after[pid] = np.zeros(n), np.zeros(n), 0
        if i >= n:
            after[pid] += r["delta"]
        elif i >= 0:
            sold[pid][i] = r["sold"]
            delta[pid][i] = r["delta"]
            store[i] += r["sold"]
    out = {}
    for pid in ids:
        if pid not in sold or not sold[pid].any():
            out[pid] = None
            continue
        closing = stock.get(pid, 0) - after[pid] - (delta[pid][::-1].cumsum()[::-1] - delta[pid])
        ok = (closing > 0) & (store > 0)
        begin = int(np.argmax((sold[pid] > 0) | (delta[pid] > 0)))     # first day on sale
        out[pid] = {"y": sold[pid][begin:], "ok": ok[begin:], "start": first + timedelta(days=begin)}
    return out, (today - last).days - 1


def all_forecasts(c):
    """Forecasts use full days only, so they are computed once per day."""
    today = date.today()
    ids = tuple(r["id"] for r in c.all("SELECT id FROM products WHERE active = 1 ORDER BY id"))
    key = (today, ids)
    with _lock:
        if _cache.get("key") != key:
            history, gap = load_history(c, today)
            result = {}
            for pid in ids:
                h = history.get(pid)
                if h is None:
                    result[pid] = None
                else:
                    result[pid] = {**fit(h["y"], h["ok"], h["start"].weekday(), gap), **h}
            _cache.update(key=key, value=result)
        return _cache["value"]


def clear_cache():
    _cache.clear()


def quality(forecasts):
    tested = [f for f in forecasts.values() if f and f["tested"]]
    actual = sum(f["actual"] for f in tested)
    return {
        "products": len(tested),
        "error": wape(sum(f["abs_error"] for f in tested), actual),
        "baseline_error": wape(sum(f["base_error"] for f in tested), actual),
        "models": {m: sum(f["model"] == m for f in tested) for m in MODELS},
    }


# ---------- ordering ----------
def plan(mean, sigma, on_hand, on_order, lead, review, min_stock, pack):
    """Reorder point with safety stock, an order covers delivery time plus
    the days until the next order (review). Fresh goods have a short review."""
    cover = lead + review
    demand_lead = float(mean[:lead].sum())
    safety = Z * sigma * math.sqrt(lead)
    trigger = max(demand_lead + safety, min_stock)
    target = max(float(mean[:cover].sum()) + Z * sigma * math.sqrt(cover),
                 trigger + float(mean[lead:cover].sum()))
    position = on_hand + on_order
    left = position - np.cumsum(mean)
    due = 0 if position <= trigger else next((i + 1 for i, v in enumerate(left) if v <= trigger), None)
    qty = 0
    if due == 0:
        qty = max(1, math.ceil((target - position) / pack)) * pack
    empty = 0 if on_hand == 0 else next((i + 1 for i, v in enumerate(on_hand - np.cumsum(mean)) if v <= 0), None)
    return {"order_in_days": due, "qty": qty, "days_of_stock": empty, "reorder_point": math.ceil(trigger),
            "safety_stock": math.ceil(safety), "demand_lead": round(demand_lead, 1),
            "demand_cover": round(float(mean[:cover].sum()), 1)}


def recommendations(c):
    forecasts = all_forecasts(c)
    rows = c.all(
        "SELECT p.id, p.sku, p.name, p.cost, p.price, p.min_stock, p.pack_size, p.supplier_id, "
        "s.name AS supplier, s.lead_time_days, s.review_days, "
        "(SELECT COALESCE(SUM(qty), 0) FROM stock WHERE product_id = p.id) AS on_hand, "
        "(SELECT COALESCE(SUM(i.qty), 0) FROM order_items i JOIN orders o ON o.id = i.order_id "
        " WHERE i.product_id = p.id AND o.status = 'ordered') AS on_order "
        "FROM products p JOIN suppliers s ON s.id = p.supplier_id WHERE p.active = 1 ORDER BY p.name")
    for r in rows:
        f = forecasts.get(r["id"])
        mean, sigma = (f["forecast"], f["sigma"]) if f else (np.zeros(HORIZON), 0.0)
        r.update(plan(mean, sigma, int(r["on_hand"]), int(r["on_order"]), r["lead_time_days"],
                      r["review_days"], r["min_stock"], r["pack_size"]))
        r["has_forecast"] = f is not None
        r["model"] = f["model"] if f else None
    rows.sort(key=lambda r: (r["order_in_days"] is None, r["order_in_days"] or 0,
                             999 if r["days_of_stock"] is None else r["days_of_stock"]))
    return rows


def product_forecast(c, pid):
    f = all_forecasts(c).get(pid)
    if not f:
        return None
    y, ok, start = f["y"], f["ok"], f["start"]
    first = max(0, len(y) - 60)
    today = date.today()
    return {
        "model": f["model"],
        "error": wape(f["abs_error"], f["actual"]), "baseline_error": wape(f["base_error"], f["actual"]),
        "history": [{"day": (start + timedelta(days=i)).isoformat(), "qty": int(y[i]), "usable": bool(ok[i])}
                    for i in range(first, len(y))],
        "forecast": [{"day": (today + timedelta(days=i)).isoformat(), "qty": round(float(m), 2),
                      "low": round(max(0.0, float(m) - 1.28 * f["sigma"]), 2),
                      "high": round(float(m) + 1.28 * f["sigma"], 2)}
                     for i, m in enumerate(f["forecast"][:28])],
    }
