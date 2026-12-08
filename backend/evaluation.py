"""Does the intelligent ordering beat the usual rules? A controlled simulation.

    python -m backend.evaluation [--products 36] [--days 120] [--refit 14] [--seed 637] [--write]

Products of the demo store (36 by default, sampled evenly) are simulated for 330 warm-up days under the same simple rule, so that all
policies start from the same stock and the same sales history. Then three policies run for `--days` days
on exactly the same random demand and the same late deliveries (common random numbers):

  fixed minimum   order a fixed quantity when stock + orders falls to a minimum set once from typical sales
                  (the manual rule that the project replaces)
  forecast        forecast + safety stock for demand error only, 95 % for every product
  StockControl    the same, plus delivery-time variability, service level by ABC class (A 98 %, B 95 %,
                  C 90 %) and the shelf-life limit on order size

Demand is lost when the shelf is empty (no back orders), goods with a shelf life are sold first-expiring-first
and written off when they expire. The forecast is refitted every `--refit` days on the sales the policy itself
has seen, with the empty-shelf days left out, exactly as the application does it.
"""
import argparse
import copy
import math
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from .database import seed
from .services import forecast

WARM = 330
POLICIES = ("fixed minimum", "forecast", "StockControl")


def catalogue(limit):
    items = []
    for (_, s), rows in seed.CATALOG.items():
        lead, review = seed.SUPPLIERS[s][1:]
        for name, cost, price, base, swing, growth, pack in rows:
            items.append(dict(name=name, cost=cost, price=price, base=base, swing=swing, growth=growth, pack=pack,
                              lead=lead, review=review, shelf=seed.SHELF.get(name, 0),
                              minimum=int(math.ceil(base * 1.5))))
    step = max(1, len(items) / limit)
    return [items[int(i * step)] for i in range(min(limit, len(items)))]


def demand(item, total, rng, noise, first):
    t = np.arange(total)
    days = [first + timedelta(days=int(i)) for i in t]
    yday = np.array([d.timetuple().tm_yday for d in days])
    season = 1 + item["swing"] * np.cos(2 * np.pi * (yday - 197) / 365.25)
    level = item["base"] * season * (1 + item["growth"] * (t - total) / 365) * seed.WEEK[[d.weekday() for d in days]] * noise
    return rng.poisson(np.maximum(level, 0.05))


def new_state(item):
    return {"stock": 0, "pipe": {0: int(item["base"] * (item["lead"] + item["review"] + 2))}, "batches": [],
            "y": [], "ok": [], "fit": None, "fit_day": None, "waste": 0, "orders": 0}


def sell_day(st, item, t, wanted):
    """One day: write off expired goods, receive deliveries, sell what is there. Returns (sold, lost)."""
    if item["shelf"]:
        gone = sum(q for e, q in st["batches"] if e < t)
        if gone:
            st["batches"] = [b for b in st["batches"] if b[0] >= t]
            st["stock"] -= gone
            st["waste"] += gone
    arrived = st["pipe"].pop(t, 0)
    if arrived:
        st["stock"] += arrived
        if item["shelf"]:
            st["batches"] = sorted(st["batches"] + [[t + item["shelf"], arrived]])
    sold = min(int(wanted), st["stock"])
    st["stock"] -= sold
    left = sold
    while left > 0 and st["batches"]:
        n = min(st["batches"][0][1], left)
        left -= n
        if n == st["batches"][0][1]:
            st["batches"].pop(0)
        else:
            st["batches"][0][1] -= n
    st["y"].append(sold)
    st["ok"].append(st["stock"] > 0)
    return sold, int(wanted) - sold


def order(st, item, t, qty, late):
    st["pipe"][t + item["lead"] + int(late[t])] = st["pipe"].get(t + item["lead"] + int(late[t]), 0) + int(qty)
    st["orders"] += 1


def fixed_qty(item):
    return math.ceil(item["base"] * (item["lead"] + item["review"]) / item["pack"]) * item["pack"]


def decide(policy, st, item, t, first, z_class):
    """Quantity to order at the end of day t (0 = nothing)."""
    position = st["stock"] + sum(st["pipe"].values())
    if policy == "fixed minimum":
        return fixed_qty(item) if position <= item["minimum"] else 0
    if st["fit"] is None or t - st["fit_day"] >= ARGS.refit:
        y, ok = np.array(st["y"], dtype=float), np.array(st["ok"])
        st["fit"], st["fit_day"] = forecast.fit(y, ok, first.weekday(), 0), t
    f, k = st["fit"], t - st["fit_day"]
    mean = f["forecast"][k:]
    if policy == "forecast":
        p = forecast.plan(mean, f["sigma"], st["stock"], position - st["stock"], item["lead"], item["review"],
                          item["minimum"], item["pack"])
    else:
        p = forecast.plan(mean, f["sigma"], st["stock"], position - st["stock"], item["lead"], item["review"],
                          item["minimum"], item["pack"], z_class, seed.LEAD_SD, item["shelf"])
    return p["qty"] if p["order_in_days"] == 0 else 0


def abc_levels(items, states):
    """Service level per product from revenue over the last 90 warm-up days, as the Reports page does."""
    revenue = [sum(st["y"][-90:]) * it["price"] for it, st in zip(items, states)]
    total, before, out = sum(revenue) or 1, 0, {}
    for i in sorted(range(len(items)), key=lambda i: -revenue[i]):
        cls = "A" if before / total < 0.8 else "B" if before / total < 0.95 else "C"
        out[i] = forecast.z_for(forecast.SERVICE[cls])
        before += revenue[i]
    return out


def run():
    total = WARM + ARGS.days
    rng = np.random.default_rng(ARGS.seed)
    first = date.today() - timedelta(days=total)
    items = catalogue(ARGS.products)
    noise = rng.normal(1, 0.06, total)                                      # good and bad days for the whole store
    wants = [demand(it, total, rng, noise, first) for it in items]
    late = [(rng.random(total) < 0.12).astype(int) for _ in items]          # 12 % of deliveries come a day late
    states = [new_state(it) for it in items]
    for i, (it, st) in enumerate(zip(items, states)):                       # warm-up under the manual rule
        for t in range(WARM):
            sell_day(st, it, t, wants[i][t])
            if st["stock"] + sum(st["pipe"].values()) <= it["minimum"]:
                order(st, it, t, fixed_qty(it), late[i])
    z = abc_levels(items, states)
    totals = {p: dict(demand=0, sold=0, stockout_days=0, lost_margin=0.0, waste_cost=0.0, stock_value=0.0,
                      orders=0, days=0) for p in POLICIES}
    started = time.time()
    for n, policy in enumerate(POLICIES, 1):
        for i, it in enumerate(items):
            st = copy.deepcopy(states[i])
            waste0, orders0, m = st["waste"], st["orders"], totals[policy]
            for t in range(WARM, total):
                sold, lost = sell_day(st, it, t, wants[i][t])
                m["demand"] += sold + lost
                m["sold"] += sold
                m["stockout_days"] += lost > 0
                m["lost_margin"] += lost * (it["price"] - it["cost"])
                m["stock_value"] += st["stock"] * it["cost"]
                m["days"] += 1
                qty = decide(policy, st, it, t, first, z[i])
                if qty:
                    order(st, it, t, qty, late[i])
            m["waste_cost"] += (st["waste"] - waste0) * it["cost"]
            m["orders"] += st["orders"] - orders0
        print(f"  {policy}: done ({n}/{len(POLICIES)}, {time.time() - started:.0f} s)", flush=True)
    return items, totals


def report(items, totals):
    days = ARGS.days
    lines = [f"Simulation: {len(items)} products, {days} days after a {WARM}-day warm-up, seed {ARGS.seed}, "
             f"forecast refitted every {ARGS.refit} days.", "",
             "| Policy | Demand met | Product-days with an empty shelf | Lost margin | Written off | Average stock at cost | Orders |",
             "|---|---|---|---|---|---|---|"]
    for p in POLICIES:
        m = totals[p]
        lines.append(f"| {p} | {m['sold'] / m['demand']:.1%} | {m['stockout_days'] / m['days']:.1%} | "
                     f"{m['lost_margin']:,.0f} | {m['waste_cost']:,.0f} | {m['stock_value'] / days:,.0f} | {m['orders']} |")
    base, best = totals[POLICIES[0]], totals[POLICIES[-1]]
    lines += ["",
              f"Compared with the fixed minimum, StockControl meets {best['sold'] / best['demand'] - base['sold'] / base['demand']:+.1%} "
              f"more of the demand, changes the lost margin by {best['lost_margin'] / base['lost_margin'] - 1:+.0%}, "
              f"the write-offs by {best['waste_cost'] / base['waste_cost'] - 1 if base['waste_cost'] else 0:+.0%} "
              f"and the average stock by {best['stock_value'] / base['stock_value'] - 1:+.0%}.",
              "Money is in the store's currency at cost (stock, write-offs) or margin (lost sales)."]
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--products", type=int, default=36)
    parser.add_argument("--days", type=int, default=120)
    parser.add_argument("--refit", type=int, default=14)
    parser.add_argument("--seed", type=int, default=637)
    parser.add_argument("--write", action="store_true", help="save the result to docs/evaluation.md")
    ARGS = parser.parse_args()
    print("Simulating, this takes a few minutes...", flush=True)
    text = report(*run())
    print("\n" + text)
    if ARGS.write:
        target = Path(__file__).resolve().parent.parent / "docs" / "evaluation.md"
        target.write_text("# Ordering policies compared in simulation\n\n" + text + "\n", encoding="utf8")
        print(f"\nSaved to {target}")
