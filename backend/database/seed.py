"""Demo data: a fictional grocery store with 15 months of simulated trade.

Reset everything to fresh demo data:   python -m backend.database.seed --reset
Wipe everything (first-run screen):    python -m backend.database.seed --empty
"""
import sys
from datetime import date, timedelta

import numpy as np

from ..security import hash_password
from ..services.inventory import sync_alerts
from . import db

DAYS = 450
USERS = [("admin", "Store administrator", "admin", "admin123"),
         ("manager", "Shift manager", "manager", "manager123"),
         ("sales", "Checkout 1", "salesperson", "sales123")]
# name, delivery time in days, days between orders
SUPPLIERS = [("Dairy Dale", 2, 3), ("Morning Bakery", 1, 1), ("Green Field Produce", 2, 2),
             ("North Grocery Wholesale", 5, 7), ("Aqua & Drinks", 4, 7), ("Home Supply Co", 8, 14)]
# name, cost, price, demand per day, yearly swing (+ peaks in July, - in January), yearly growth, pack
CATALOG = {
    ("Dairy", 0): [("Milk 2.5%, 900 ml", 34, 46, 42, 0, .05, 12), ("Kefir 1%, 900 ml", 35, 48, 16, .1, 0, 12),
                   ("Butter 82%, 200 g", 78, 104, 13, -.1, 0, 10), ("Sour cream 20%, 350 g", 41, 56, 15, 0, 0, 10),
                   ("Hard cheese, 250 g", 98, 139, 10, 0, .1, 8), ("Yogurt strawberry, 280 g", 24, 35, 18, .1, .15, 12),
                   ("Vanilla ice cream, 100 g", 19, 32, 15, .75, 0, 24),
                   ("Oat drink, 1 l", 52, 79, 6, 0, 0, 12), ("Greek yogurt, 150 g", 26, 39, 9, 0, 0, 12)],
    ("Bakery", 1): [("White loaf, 500 g", 18, 27, 38, 0, -.05, 10), ("Rye bread, 400 g", 20, 30, 24, 0, .05, 10),
                    ("Baguette, 250 g", 15, 24, 18, 0, 0, 10), ("Croissant, 60 g", 14, 25, 17, 0, .2, 12)],
    ("Produce", 2): [("Bananas, 1 kg", 48, 67, 25, 0, 0, 18), ("Apples, 1 kg", 22, 35, 20, -.15, 0, 10),
                     ("Tomatoes, 1 kg", 62, 89, 14, .3, 0, 6), ("Potatoes, 1 kg", 14, 22, 28, -.1, 0, 25),
                     ("Lemons, 1 kg", 58, 84, 5, 0, 0, 5)],
    ("Grocery", 3): [("Buckwheat, 1 kg", 38, 54, 10, -.1, 0, 10), ("Rice, 1 kg", 46, 65, 9, 0, 0, 10),
                     ("Spaghetti, 400 g", 24, 37, 13, 0, .05, 20), ("Sunflower oil, 850 ml", 56, 74, 11, 0, 0, 15),
                     ("Sugar, 1 kg", 27, 36, 12, .2, 0, 10), ("Eggs, 10 pcs", 49, 66, 27, 0, 0, 18),
                     ("Dark chocolate, 90 g", 36, 56, 11, -.3, .1, 20), ("Ground coffee, 250 g", 118, 169, 6, -.15, .1, 12),
                     ("Black tea, 100 bags", 72, 108, 4, -.4, 0, 12), ("Sea salt, 500 g", 11, 19, 2, 0, 0, 20)],
    ("Drinks", 4): [("Still water, 1.5 l", 13, 22, 24, .45, 0, 6), ("Sparkling water, 1.5 l", 13, 22, 19, .45, 0, 6),
                    ("Orange juice, 1 l", 44, 64, 9, .2, 0, 12), ("Cola, 1 l", 27, 41, 16, .35, 0, 12),
                    ("Kvass, 1.5 l", 29, 43, 7, .8, 0, 6)],
    ("Household", 5): [("Dish soap, 500 ml", 34, 53, 4, 0, 0, 12), ("Laundry powder, 1.5 kg", 112, 159, 2.5, 0, 0, 6),
                       ("Paper towels, 2 rolls", 39, 59, 6, 0, .1, 12), ("Toilet paper, 8 rolls", 76, 109, 8, 0, 0, 8),
                       ("Trash bags 35 l, 30 pcs", 25, 41, 4, 0, 0, 20),
                       ("Sponges, 5 pcs", 22, 38, 5, 0, 0, 20)],
}
WEEK = np.array([.88, .86, .92, .97, 1.15, 1.28, .94])      # Monday ... Sunday
# Shelf life in days (goods that are not listed do not expire).
SHELF = {"Milk 2.5%, 900 ml": 7, "Kefir 1%, 900 ml": 10, "Butter 82%, 200 g": 60, "Sour cream 20%, 350 g": 14,
         "Hard cheese, 250 g": 45, "Yogurt strawberry, 280 g": 21, "Oat drink, 1 l": 90, "Greek yogurt, 150 g": 18,
         "White loaf, 500 g": 3, "Rye bread, 400 g": 4, "Baguette, 250 g": 2, "Croissant, 60 g": 2,
         "Bananas, 1 kg": 6, "Apples, 1 kg": 20, "Tomatoes, 1 kg": 7, "Lemons, 1 kg": 21, "Eggs, 10 pcs": 25}
# New products: days since the first sale, and the manager's guess of daily sales (0 = no guess).
LAUNCHED = {"Oat drink, 1 l": 9, "Greek yogurt, 150 g": 3, "Sponges, 5 pcs": 30}
ESTIMATE = {"Oat drink, 1 l": 5, "Greek yogurt, 150 g": 8}
# Delivery time is not exact: the standard deviation of the delay in days (about 12 % of deliveries are a day late).
LEAD_SD = 0.35
# Deliberate problems for the demo: no deliveries in the last N days / one oversized order.
NEGLECTED = {"Ground coffee, 250 g": 14, "Butter 82%, 200 g": 6, "Sugar, 1 kg": 12, "Dish soap, 500 ml": 20}
OVERSTOCKED = {"Sea salt, 500 g": 160, "Kvass, 1.5 l": 240}


def ean13(number):
    digits = f"20{number:010d}"                              # 20... = in-store codes
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(digits))
    return digits + str(-total % 10)


def locations(c):
    c.run("INSERT INTO locations (name, kind) VALUES ('Warehouse', 'warehouse')")
    c.run("INSERT INTO locations (name, kind) VALUES ('Sales floor', 'floor')")


def base_data(c):
    for username, name, role, password in USERS:
        c.run("INSERT INTO users (username, full_name, role, password_hash) VALUES (?,?,?,?)",
              (username, name, role, hash_password(password)))
    locations(c)


def demo_data(c):
    rng = np.random.default_rng(637)
    users = {r["username"]: r["id"] for r in c.all("SELECT id, username FROM users")}
    place = {r["kind"]: r["id"] for r in c.all("SELECT id, kind FROM locations")}
    wh, fl = place["warehouse"], place["floor"]
    supplier_ids = [c.insert("INSERT INTO suppliers (name, email, lead_time_days, review_days, lead_time_sd) "
                             "VALUES (?,?,?,?,?)", (name, f"orders{i + 1}@example.com", lead, review, LEAD_SD))
                    for i, (name, lead, review) in enumerate(SUPPLIERS)]
    first = date.today() - timedelta(days=DAYS)
    number, journal, on_the_way, batches = 0, [], {}, []
    noise = rng.normal(1, .06, DAYS)                         # good and bad days for the whole store
    for (category, s), items in CATALOG.items():
        cat_id = c.insert("INSERT INTO categories (name) VALUES (?)", (category,))
        lead, review = SUPPLIERS[s][1:]
        for name, cost, price, base, swing, growth, pack in items:
            number += 1
            minimum = int(np.ceil(base * 1.5))
            shelf, start = SHELF.get(name, 0), DAYS - LAUNCHED.get(name, DAYS)
            pid = c.insert("INSERT INTO products (sku, barcode, name, category_id, supplier_id, cost, price, "
                           "min_stock, pack_size, shelf_life_days, daily_estimate) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (f"SC-{number:03d}", ean13(number), name, cat_id, supplier_ids[s], cost, price, minimum, pack,
                            shelf, ESTIMATE.get(name, 0)))
            warehouse, floor, coming, recent = 0, 0, {start: int(base * (lead + review + 2))}, [base] * 14
            wq, fq = [], []            # batches [expiry day, qty] in the warehouse and on the floor, soonest first
            for d in range(start, DAYS):
                day = first + timedelta(days=d)

                def log(hour, kind, a, b, qty, who, note=""):
                    ts = f"{day} {hour:02d}:{rng.integers(60):02d}:{rng.integers(60):02d}"
                    journal.append((ts, day.isoformat(), kind, pid, a, b, int(qty), price, cost, users[who], "", note))

                def fefo(queue, qty):
                    taken = []
                    while qty > 0 and queue:
                        n = min(queue[0][1], qty)
                        taken.append([queue[0][0], n])
                        qty -= n
                        if n == queue[0][1]:
                            queue.pop(0)
                        else:
                            queue[0][1] -= n
                    return taken

                def put(queue, taken):
                    queue.extend(taken)
                    queue.sort()

                if shelf:                                    # goods whose date has passed are written off
                    for queue, place in ((wq, wh), (fq, fl)):
                        gone = sum(n for e, n in queue if e < d)
                        if gone:
                            queue[:] = [x for x in queue if x[0] >= d]
                            if place == wh:
                                warehouse -= gone
                            else:
                                floor -= gone
                            log(7, "writeoff", place, None, gone, "manager", "Expired")
                if d in coming:
                    qty = coming.pop(d)
                    warehouse += qty
                    put(wq, [[d + shelf, qty]] if shelf else [])
                    log(7, "receipt", None, wh, qty, "manager")
                season = 1 + swing * np.cos(2 * np.pi * (day.timetuple().tm_yday - 197) / 365.25)
                level = base * season * (1 + growth * (d - DAYS) / 365) * WEEK[day.weekday()] * noise[d]
                want = int(rng.poisson(max(level, .05)))
                if floor < max(want, base) and warehouse:
                    qty = min(warehouse, int(np.ceil(max(want, base) * 2.5)))
                    warehouse, floor = warehouse - qty, floor + qty
                    put(fq, fefo(wq, qty))
                    log(8, "transfer", wh, fl, qty, "manager")
                sold = min(want, floor)
                if sold:
                    floor -= sold
                    fefo(fq, sold)
                    log(int(rng.integers(9, 21)), "sale", fl, None, sold, "sales")
                recent = recent[1:] + [sold]
                rate = max(np.mean(recent), base * .15)
                if warehouse + floor + sum(coming.values()) <= rate * (lead + 1.8):
                    arrives = d + lead + int(rng.random() < .12)          # some deliveries are late
                    if name not in NEGLECTED or arrives < DAYS - NEGLECTED[name]:
                        coming[arrives] = int(np.ceil(rate * (review + .8) / pack)) * pack
                if name in OVERSTOCKED and d == DAYS - 12:
                    warehouse += OVERSTOCKED[name]
                    put(wq, [[d + shelf, OVERSTOCKED[name]]] if shelf else [])
                    log(7, "receipt", None, wh, OVERSTOCKED[name], "manager")
            for d, qty in coming.items():
                on_the_way.setdefault((s, d), []).append((pid, qty, cost))
            c.run("INSERT INTO stock (product_id, location_id, qty) VALUES (?,?,?)", (pid, wh, int(warehouse)))
            c.run("INSERT INTO stock (product_id, location_id, qty) VALUES (?,?,?)", (pid, fl, int(floor)))
            for queue, place in ((wq, wh), (fq, fl)):
                for e, n in queue:
                    batches.append((pid, place, int(n), (first + timedelta(days=e)).isoformat()))
            sync_alerts(c, pid)
    for (s, d), items in sorted(on_the_way.items()):
        expected = first + timedelta(days=d)
        order = c.insert("INSERT INTO orders (supplier_id, status, created_at, expected_on, user_id) "
                         "VALUES (?, 'ordered', ?, ?, ?)",
                         (supplier_ids[s], f"{min(expected - timedelta(days=SUPPLIERS[s][1]), date.today() - timedelta(days=1))} 18:00:00",
                          expected.isoformat(), users["manager"]))
        for pid, qty, cost in items:
            c.run("INSERT INTO order_items (order_id, product_id, qty, unit_cost) VALUES (?,?,?,?)", (order, pid, qty, cost))
    journal.sort()
    c.many("INSERT INTO batches (product_id, location_id, qty, expires_on) VALUES (?,?,?,?)", batches)
    c.many("INSERT INTO movements (ts, day, type, product_id, from_id, to_id, qty, unit_price, unit_cost, "
           "user_id, doc, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", journal)


def ensure(demo=False):
    """Create the schema (and upgrade an older database). With demo=True an empty database
    is also filled with the demo store; otherwise the first-run screen asks what to do."""
    with db.tx() as c:
        db.create_schema(c)
        if demo and not c.one("SELECT id FROM users LIMIT 1"):
            base_data(c)
            demo_data(c)


if __name__ == "__main__":
    if "--reset" not in sys.argv and "--empty" not in sys.argv:
        sys.exit("This deletes ALL data. To confirm: python -m backend.database.seed --reset (loads fresh demo data)"
                 " or --empty (leaves an empty database, the first-run screen opens at the next start)")
    with db.tx() as connection:
        db.drop_all(connection)
    ensure(demo="--reset" in sys.argv)
    print("Demo data is ready." if "--reset" in sys.argv else "The database is empty.")
