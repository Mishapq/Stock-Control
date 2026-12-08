"""Demand forecasting and order recommendations.

For every product three models compete on past data:
  average  - mean of the last 28 days (the baseline)
  weekday  - recent level multiplied by a day-of-week profile
  poisson  - scikit-learn PoissonRegressor: weekday, trend, yearly season
The model with the lowest error on three past 14-day windows is used. Its
accuracy is then measured on the latest 14 days, which took no part in the choice.

Days when the product was out of stock, or the store had no sales at all, are
skipped: zero sales on such days do not mean zero demand.

A product with little history is "new" (under 14 usable days) or "learning"
(too short for the backtest). If the manager gave an expected daily demand it is
blended with the real sales, like a Bayesian prior worth PRIOR_DAYS days of sales
(posterior mean = (PRIOR_DAYS * estimate + units sold) / (PRIOR_DAYS + days)),
and the safety stock is widened until the backtest can measure the error.

Order sizing: the reorder point and target stock use the demand error AND the
variability of the delivery time, and the service level depends on the ABC class
(A 98 %, B 95 %, C 90 %). Goods with a shelf life are never ordered beyond what
the forecast can sell before they expire.
"""
import math
import threading
import warnings
from datetime import date, timedelta
from statistics import NormalDist

import numpy as np
from sklearn.exceptions import ConvergenceWarning
from sklearn.linear_model import PoissonRegressor

from . import reports

HORIZON = 45        # days ahead
WINDOW = 14         # length of a test window
Z = 1.645           # 95 % cycle service level (default)
SERVICE = {"A": 0.98, "B": 0.95, "C": 0.90}     # target availability by ABC class
NEW_DAYS = 14       # fewer usable days of sales than this: the product is "new"
PRIOR_DAYS = 14     # the manager's estimate counts as this many days of sales
CAUTION = {"new": 1.5, "learning": 1.25, "ready": 1.0}      # widens the error until it can be measured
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


def fit(y, ok, dow0, gap, estimate=0.0):
    """Choose a model, measure it, forecast HORIZON days from today.
    gap = days between the end of the history and today (normally 0).
    estimate = expected sales per day given by the manager (0 = none)."""
    n = len(y)
    result = {"model": "average", "abs_error": 0.0, "base_error": 0.0, "actual": 0.0, "tested": False,
              "holdout": None}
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
        guess = {m: FUNCS[m](y[:cut], ok[:cut], dow0, WINDOW) for m in MODELS}
        diff = (actual - guess[best])[good]
        base = (actual - guess["average"])[good]
        all_diff = np.array(residuals[best] + list(diff))
        sigma = math.sqrt((all_diff ** 2).mean()) if len(all_diff) else 0.0
        result.update(model=best, abs_error=float(np.abs(diff).sum()), base_error=float(np.abs(base).sum()),
                      actual=float(actual[good].sum()), tested=bool(good.any()),
                      holdout={m: float(np.abs(actual - guess[m])[good].sum()) for m in MODELS})
    else:
        sigma = float(y[ok].std()) if ok.sum() > 1 else 0.0
    usable = int(ok.sum())
    status = "ready" if result["tested"] else "new" if usable < NEW_DAYS else "learning"
    mean = np.maximum(FUNCS[result["model"]](y, ok, dow0, HORIZON + gap)[gap:], 0)
    if status != "ready" and estimate > 0:
        # Too little data to trust alone: blend the manager's estimate with the real sales.
        level = (PRIOR_DAYS * estimate + float(y[ok].sum())) / (PRIOR_DAYS + usable)
        mean = np.full(HORIZON, level)
        result["model"] = "estimate"
    # Real sales are never steadier than a Poisson process.
    result.update(forecast=mean, sigma=max(sigma, math.sqrt(mean.mean())) * CAUTION[status],
                  status=status, usable_days=usable)
    return result


# ---------- data ----------
def load_history(c, today):
    """Daily sales and a 'usable day' mask for each active product, up to yesterday."""
    rows = c.all("SELECT product_id, day, SUM(CASE WHEN type = 'sale' THEN qty ELSE 0 END) AS sold, "
                 # Opening stock (from an import) is what the store started with: it was there all along.
                 "SUM(CASE WHEN to_id IS NOT NULL AND note <> 'Opening stock' THEN qty ELSE 0 END) - "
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
    products = c.all("SELECT id, daily_estimate FROM products WHERE active = 1 ORDER BY id")
    key = (today, tuple((p["id"], float(p["daily_estimate"])) for p in products))
    with _lock:
        if _cache.get("key") != key:
            history, gap = load_history(c, today)
            result = {}
            for p in products:
                pid, estimate = p["id"], float(p["daily_estimate"])
                h = history.get(pid)
                if h is not None:
                    result[pid] = {**fit(h["y"], h["ok"], h["start"].weekday(), gap, estimate), **h}
                elif estimate > 0:        # no sales yet: the manager's estimate is all there is
                    nothing = {"y": np.zeros(0), "ok": np.zeros(0, dtype=bool), "start": today}
                    result[pid] = {**fit(nothing["y"], nothing["ok"], today.weekday(), 0, estimate), **nothing}
                else:
                    result[pid] = None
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
def plan(mean, sigma, on_hand, on_order, lead, review, min_stock, pack, z=Z, lead_sd=0.0, shelf_life=0):
    """Reorder point with safety stock, an order covers delivery time plus
    the days until the next order (review). Fresh goods have a short review.

    Safety stock = z * sqrt(T * sigma^2 + (d * sigma_L)^2) for a period of T days:
    the first term is the uncertainty of daily demand, the second one is the
    uncertainty of the delivery time (sigma_L days, d = average daily demand)."""
    cover = lead + review
    demand_lead = float(mean[:lead].sum())
    safety = z * math.sqrt(lead * sigma ** 2 + (demand_lead / lead * lead_sd) ** 2)
    trigger = max(demand_lead + safety, min_stock)
    demand_cover = float(mean[:cover].sum())
    target = max(demand_cover + z * math.sqrt(cover * sigma ** 2 + (demand_cover / cover * lead_sd) ** 2),
                 trigger + float(mean[lead:cover].sum()))
    position = on_hand + on_order
    left = position - np.cumsum(mean)
    due = 0 if position <= trigger else next((i + 1 for i, v in enumerate(left) if v <= trigger), None)
    qty, limited = 0, False
    if due == 0:
        qty = max(1, math.ceil((target - position) / pack)) * pack
        if 0 < shelf_life and lead + shelf_life <= len(mean):
            # Goods arrive after `lead` days and must sell within `shelf_life` days, after what is still in stock.
            room = float(mean[lead:lead + shelf_life].sum()) - max(position - demand_lead, 0)
            allowed = max(0, math.floor(room / pack)) * pack
            if qty > allowed:
                qty, limited = max(allowed, pack), True
    empty = 0 if on_hand == 0 else next((i + 1 for i, v in enumerate(on_hand - np.cumsum(mean)) if v <= 0), None)
    return {"order_in_days": due, "qty": qty, "days_of_stock": empty, "reorder_point": math.ceil(trigger),
            "safety_stock": math.ceil(safety), "demand_lead": round(demand_lead, 1),
            "demand_cover": round(demand_cover, 1), "shelf_limited": limited}


def z_for(level):
    return NormalDist().inv_cdf(level)


def recommendations(c):
    forecasts = all_forecasts(c)
    classes = {r["id"]: r["cls"] for r in reports.abc(c, 90)}
    rows = c.all(
        "SELECT p.id, p.sku, p.name, p.cost, p.price, p.min_stock, p.pack_size, p.supplier_id, "
        "p.shelf_life_days, p.daily_estimate, s.name AS supplier, s.lead_time_days, s.review_days, s.lead_time_sd, "
        "(SELECT COALESCE(SUM(qty), 0) FROM stock WHERE product_id = p.id) AS on_hand, "
        "(SELECT COALESCE(SUM(qty), 0) FROM batches WHERE product_id = p.id AND expires_on < ?) AS expired, "
        "(SELECT COALESCE(SUM(i.qty), 0) FROM order_items i JOIN orders o ON o.id = i.order_id "
        " WHERE i.product_id = p.id AND o.status = 'ordered') AS on_order "
        "FROM products p JOIN suppliers s ON s.id = p.supplier_id WHERE p.active = 1 ORDER BY p.name",
        (date.today().isoformat(),))
    for r in rows:
        r["on_hand"] = max(0, int(r["on_hand"]) - int(r["expired"]))      # expired goods cannot cover demand
        f = forecasts.get(r["id"])
        mean, sigma = (f["forecast"], f["sigma"]) if f else (np.zeros(HORIZON), 0.0)
        status = f["status"] if f else "new"
        # A product that has not been measured yet gets the middle class.
        r["abc"] = classes.get(r["id"], "C") if status == "ready" else "B"
        r["service_level"] = SERVICE[r["abc"]]
        r.update(plan(mean, sigma, int(r["on_hand"]), int(r["on_order"]), r["lead_time_days"],
                      r["review_days"], r["min_stock"], r["pack_size"], z_for(r["service_level"]),
                      float(r["lead_time_sd"]), int(r["shelf_life_days"])))
        r["has_forecast"] = f is not None
        r["model"] = f["model"] if f else None
        r["status"], r["usable_days"] = status, (f["usable_days"] if f else 0)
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
        "model": f["model"], "status": f["status"], "usable_days": f["usable_days"],
        "error": wape(f["abs_error"], f["actual"]), "baseline_error": wape(f["base_error"], f["actual"]),
        "history": [{"day": (start + timedelta(days=i)).isoformat(), "qty": int(y[i]), "usable": bool(ok[i])}
                    for i in range(first, len(y))],
        "forecast": [{"day": (today + timedelta(days=i)).isoformat(), "qty": round(float(m), 2),
                      "low": round(max(0.0, float(m) - 1.28 * f["sigma"]), 2),
                      "high": round(float(m) + 1.28 * f["sigma"], 2)}
                     for i, m in enumerate(f["forecast"][:28])],
    }


def accuracy(c):
    """Forecast quality on the latest 14 days, which no model saw while being chosen:
    every model on its own, the model the system chose, and a plain average, by ABC class."""
    forecasts = all_forecasts(c)
    classes = {r["id"]: r["cls"] for r in reports.abc(c, 90)}
    tested = {pid: f for pid, f in forecasts.items() if f and f["tested"] and f["holdout"]}

    def block(items):
        actual = sum(f["actual"] for f in items)
        return {"products": len(items), "selected": wape(sum(f["abs_error"] for f in items), actual),
                "baseline": wape(sum(f["base_error"] for f in items), actual),
                "models": {m: wape(sum(f["holdout"][m] for f in items), actual) for m in MODELS}}

    return {"all": block(list(tested.values())),
            "by_class": {k: block([f for pid, f in tested.items() if classes.get(pid) == k]) for k in "ABC"
                         if any(classes.get(pid) == k for pid in tested)},
            "learning": {s: sum(1 for f in forecasts.values() if f and f["status"] == s)
                         for s in ("new", "learning", "ready")}}
