"""End-to-end tests: start the real server on a temporary database and call the API.
Run:  python -m pytest"""
import json
import os
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

os.environ["STOCKCONTROL_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")
os.environ["STOCKCONTROL_DEMO"] = "1"        # the tests run on the demo store

import numpy as np
import pytest
import uvicorn
from fastapi import HTTPException

from backend import main as api
from backend.database import db, seed
from backend.main import app
from backend.services import forecast


class Client:
    def __init__(self, base, username=None, password=None):
        self.base, self.cookie = base, ""
        if username:
            assert self.call("POST", "/api/login", {"username": username, "password": password})[0] == 200

    def call(self, method, path, body=None):
        request = urllib.request.Request(self.base + path, method=method,
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "Cookie": self.cookie})
        try:
            with urllib.request.urlopen(request) as r:
                if r.headers.get("Set-Cookie"):
                    self.cookie = r.headers["Set-Cookie"].split(";")[0]
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def get(self, path):
        status, data = self.call("GET", path)
        assert status == 200, data
        return data

    def product(self, pid):
        return next(p for p in self.get("/api/products") if p["id"] == pid)


@pytest.fixture(scope="session")
def base():
    if db.IS_PG:
        with db.tx() as c:
            db.drop_all(c)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(600):
        if server.started:
            break
        time.sleep(0.1)
    assert server.started
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True


@pytest.fixture(scope="session")
def boss(base):
    return Client(base, "admin", "admin123")


@pytest.fixture(scope="session")
def seller(base):
    return Client(base, "sales", "sales123")


@pytest.fixture
def item(boss):
    """A fresh product with 10 pieces on the sales floor and 20 in the warehouse."""
    n = time.time_ns() % 10**12
    status, r = boss.call("POST", "/api/products", {
        "sku": f"T{n}", "barcode": f"{n:012d}", "name": f"Test {n}", "category_id": 1, "supplier_id": 1,
        "cost": 5, "price": 8, "min_stock": 12, "pack_size": 6})
    assert status == 200, r
    for place, qty in ((2, 10), (1, 20)):
        assert move(boss, "receipt", r["id"], qty, place)[0] == 200
    return r["id"]


def move(client, kind, pid, qty, place, note="test"):
    return client.call("POST", "/api/movements",
                       {"type": kind, "product_id": pid, "qty": qty, "location_id": place, "note": note})


def open_alerts(client, pid):
    return {a["kind"] for a in client.get("/api/alerts") if a["product_id"] == pid}


def test_roles(base, boss, seller):
    assert Client(base).call("GET", "/api/products")[0] == 401
    for path in ("/api/dashboard", "/api/orders", "/api/reports/abc", "/api/movements", "/api/users"):
        assert seller.call("GET", path)[0] == 403
    assert Client(base, "manager", "manager123").call("GET", "/api/users")[0] == 403
    assert "cost" not in seller.get("/api/products")[0]
    assert "cost" in boss.get("/api/products")[0]


def test_wrong_password_locks(base):
    codes = [Client(base).call("POST", "/api/login", {"username": "ghost", "password": "x"})[0] for _ in range(6)]
    assert codes == [401] * 5 + [429]


def test_sale_and_alerts(boss, seller, item):
    status, r = seller.call("POST", "/api/sales", {"items": [{"product_id": item, "qty": 3}, {"product_id": item, "qty": 7}]})
    assert status == 200 and r["total"] == 80
    assert (boss.product(item)["floor"], boss.product(item)["warehouse"]) == (0, 20)
    assert open_alerts(boss, item) == {"refill"}
    move(boss, "writeoff", item, 10, 1)
    assert open_alerts(boss, item) == {"refill", "low"}
    move(boss, "transfer", item, 10, 1)
    assert open_alerts(boss, item) == {"low"}
    seller.call("POST", "/api/sales", {"items": [{"product_id": item, "qty": 10}]})
    assert open_alerts(boss, item) == {"out"}
    move(boss, "receipt", item, 50, 2)
    assert open_alerts(boss, item) == set()


def test_failed_sale_changes_nothing(boss, seller, item):
    other = boss.get("/api/products")[0]
    before = boss.product(other["id"])["floor"]
    status, _ = seller.call("POST", "/api/sales", {"items": [{"product_id": other["id"], "qty": 1},
                                                             {"product_id": item, "qty": 11}]})
    assert status == 409
    assert boss.product(other["id"])["floor"] == before and boss.product(item)["floor"] == 10


def test_parallel_sales_never_oversell(boss, seller, item):
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: seller.call(
            "POST", "/api/sales", {"items": [{"product_id": item, "qty": 1}]})[0], range(16)))
    assert codes.count(200) == 10 and codes.count(409) == 6
    assert boss.product(item)["floor"] == 0


def test_count_and_validation(boss, item):
    assert move(boss, "count", item, 7, 2)[1] == {"difference": -3}
    assert move(boss, "count", item, 25, 1)[1] == {"difference": 5}
    assert move(boss, "writeoff", item, 1, 1, note="")[0] == 400
    assert move(boss, "receipt", item, -1, 1)[0] == 422
    copy = boss.product(item)
    copy["active"] = True
    assert boss.call("POST", "/api/products", copy)[0] == 409


def test_order_is_received_once(boss, item):
    status, order = boss.call("POST", "/api/orders", {"supplier_id": 1, "items": [{"product_id": item, "qty": 12}]})
    assert status == 200
    rec = next(r for r in boss.get("/api/recommendations")["rows"] if r["id"] == item)
    assert rec["on_order"] == 12
    assert boss.call("POST", f"/api/orders/{order['id']}/receive")[0] == 200
    assert boss.call("POST", f"/api/orders/{order['id']}/receive")[0] == 409
    assert boss.product(item)["warehouse"] == 32


def test_journal_matches_stock(boss):
    boss.get("/api/products")
    with db.tx() as c:
        wrong = c.all(
            "SELECT s.product_id FROM stock s WHERE s.qty <> "
            "(SELECT COALESCE(SUM(CASE WHEN m.to_id = s.location_id THEN m.qty ELSE 0 END), 0) - "
            " COALESCE(SUM(CASE WHEN m.from_id = s.location_id THEN m.qty ELSE 0 END), 0) "
            " FROM movements m WHERE m.product_id = s.product_id)")
    assert wrong == []


def test_reports(boss):
    abc = boss.get("/api/reports/abc?days=90")
    assert abs(sum(r["share"] for r in abc) - 1) < 1e-6
    assert [r["cls"] for r in abc] == sorted(r["cls"] for r in abc)
    sales = boss.get("/api/reports/sales?days=90")
    assert len(sales) == 90
    assert abs(sum(d["revenue"] for d in sales) - sum(r["revenue"] for r in abc)) < 0.01
    assert boss.get("/api/reports/turnover?days=90")["total"]["turnover"] > 0
    assert boss.get("/api/dashboard")["stock_value"] > 0


def test_forecast_beats_baseline(boss):
    q = boss.get("/api/recommendations")["quality"]
    assert q["products"] >= 30 and q["error"] < q["baseline_error"]
    f = boss.get("/api/forecast/1")["forecast"]
    assert len(f["forecast"]) == 28 and all(d["low"] <= d["qty"] <= d["high"] for d in f["forecast"])


def test_stockout_days_do_not_lower_forecast():
    y, ok = np.full(200, 10.0), np.full(200, True)
    y[-10:], ok[-10:] = 0, False
    assert abs(forecast.fit(y, ok, 0, 0)["forecast"].mean() - 10) < 0.5


def test_order_plan():
    mean = np.full(45, 10.0)
    # 2-day delivery: demand 20 + safety 1.645*3*sqrt(2) = 26.98
    p = forecast.plan(mean, 3, 20, 0, 2, 7, 5, 12)
    assert p["order_in_days"] == 0 and p["reorder_point"] == 27 and p["days_of_stock"] == 2
    assert p["qty"] == 96          # target 10*9 + 1.645*3*3 = 104.8, minus 20, rounded up to packs of 12
    p = forecast.plan(mean, 3, 60, 0, 2, 7, 5, 12)
    assert p["order_in_days"] == 4 and p["qty"] == 0


# ---------- new products: learning ----------
def test_new_product_blends_the_estimate_with_sales():
    f = forecast.fit(np.array([4.0, 6.0, 5.0]), np.full(3, True), 0, 0, estimate=10)
    assert f["status"] == "new" and f["model"] == "estimate"
    assert abs(f["forecast"][0] - (14 * 10 + 15) / (14 + 3)) < 1e-9          # (prior days * estimate + sold) / (prior days + days)
    nothing = forecast.fit(np.zeros(0), np.zeros(0, dtype=bool), 0, 0, estimate=8)
    assert nothing["status"] == "new" and nothing["forecast"][0] == 8
    assert forecast.fit(np.array([4.0, 6.0, 5.0]), np.full(3, True), 0, 0)["model"] == "average"      # no estimate given
    old = forecast.fit(np.full(200, 10.0), np.full(200, True), 0, 0, estimate=50)
    assert old["status"] == "ready" and abs(old["forecast"].mean() - 10) < 1     # a long history ignores the estimate


def test_learning_status_in_recommendations(boss):
    rows = {r["name"]: r for r in boss.get("/api/recommendations")["rows"]}
    assert rows["Greek yogurt, 150 g"]["status"] == "new" and rows["Greek yogurt, 150 g"]["model"] == "estimate"
    assert rows["Oat drink, 1 l"]["status"] == "new"
    assert rows["Sponges, 5 pcs"]["status"] == "learning"
    assert rows["Milk 2.5%, 900 ml"]["status"] == "ready"


# ---------- order sizing ----------
def test_delivery_variability_service_level_and_shelf_life():
    mean = np.full(45, 10.0)
    base = forecast.plan(mean, 3, 20, 0, 2, 7, 5, 12)
    late = forecast.plan(mean, 3, 20, 0, 2, 7, 5, 12, lead_sd=1.0)
    assert late["safety_stock"] == 18 > base["safety_stock"]        # 1.645 * sqrt(2 * 3^2 + (10 * 1)^2)
    assert forecast.plan(mean, 3, 20, 0, 2, 7, 5, 12, z=forecast.z_for(0.98))["safety_stock"] > base["safety_stock"]
    short = forecast.plan(mean, 3, 20, 0, 2, 7, 5, 12, shelf_life=3)
    assert short["shelf_limited"] and short["qty"] == 24             # only 3 days of sales fit before expiry: 30 -> 2 packs
    assert not base["shelf_limited"] and base["qty"] == 96


def test_service_level_follows_abc_class(boss):
    rows = boss.get("/api/recommendations")["rows"]
    levels = {r["abc"]: r["service_level"] for r in rows if r["status"] == "ready"}
    assert levels == {"A": 0.98, "B": 0.95, "C": 0.90}
    assert all(r["service_level"] == 0.95 for r in rows if r["status"] != "ready")


def test_forecast_accuracy_report(boss):
    a = boss.get("/api/reports/forecast")
    assert a["all"]["products"] >= 30 and a["all"]["selected"] < a["all"]["baseline"]
    assert set(a["by_class"]) == {"A", "B", "C"} and a["learning"]["new"] == 2


# ---------- expiry ----------
def perishable(boss, days=5):
    n = time.time_ns() % 10**12
    status, r = boss.call("POST", "/api/products", {
        "sku": f"X{n}", "barcode": f"{n:012d}", "name": f"Fresh {n}", "category_id": 1, "supplier_id": 1,
        "cost": 5, "price": 8, "min_stock": 2, "pack_size": 6, "shelf_life_days": days})
    assert status == 200, r
    return r["id"]


def receive(boss, pid, qty, place, expires=None):
    body = {"type": "receipt", "product_id": pid, "qty": qty, "location_id": place, "note": "t"}
    if expires:
        body["expires_on"] = expires.isoformat()
    return boss.call("POST", "/api/movements", body)


def batches(boss, pid):
    entry = next((p for p in boss.get("/api/expiry") if p["product_id"] == pid), None)
    return [(b["expires_on"], b["qty"], b["location"]) for b in entry["batches"]] if entry else []


def test_expired_goods_are_not_sold_and_are_written_off(boss, seller):
    pid, today = perishable(boss), date.today()
    assert receive(boss, pid, 4, 2, today - timedelta(days=1))[0] == 200           # already expired
    assert receive(boss, pid, 10, 2, today + timedelta(days=3))[0] == 200
    status, r = seller.call("POST", "/api/sales", {"items": [{"product_id": pid, "qty": 11}]})
    assert status == 409 and "expired" in r["detail"]
    assert seller.call("POST", "/api/sales", {"items": [{"product_id": pid, "qty": 10}]})[0] == 200
    assert batches(boss, pid) == [((today - timedelta(days=1)).isoformat(), 4, "Sales floor")]
    kinds = {(a["kind"], a["product_id"]) for a in seller.get("/api/alerts")}
    assert ("expired", pid) in kinds
    status, r = boss.call("POST", "/api/expiry/writeoff", {"product_id": pid})
    assert status == 200 and r["written_off"] == 4
    assert batches(boss, pid) == [] and boss.product(pid)["floor"] == 0
    assert ("expired", pid) not in {(a["kind"], a["product_id"]) for a in boss.get("/api/alerts")}


def test_first_expiry_leaves_first_and_transfers_keep_dates(boss):
    pid, today = perishable(boss), date.today()
    soon, later = today + timedelta(days=2), today + timedelta(days=4)
    receive(boss, pid, 5, 1, later)
    receive(boss, pid, 5, 1, soon)
    assert move(boss, "transfer", pid, 7, 1)[0] == 200
    assert sorted(batches(boss, pid)) == sorted([(soon.isoformat(), 5, "Sales floor"), (later.isoformat(), 2, "Sales floor"),
                                                 (later.isoformat(), 3, "Warehouse")])
    assert receive(boss, pid, 1, 1, today)[0] == 200       # a date of today is accepted
    plain = next(p["id"] for p in boss.get("/api/products") if not p["shelf_life_days"])
    assert receive(boss, plain, 1, 1, today)[0] == 400     # a product without a shelf life has no expiry date


def test_receipt_without_a_date_uses_the_shelf_life(boss):
    pid = perishable(boss, days=6)
    assert receive(boss, pid, 3, 1)[0] == 200
    assert batches(boss, pid) == [((date.today() + timedelta(days=6)).isoformat(), 3, "Warehouse")]


def test_batches_match_stock(boss):
    boss.get("/api/products")
    with db.tx() as c:
        wrong = c.all(
            "SELECT s.product_id FROM stock s JOIN products p ON p.id = s.product_id WHERE p.shelf_life_days > 0 AND "
            "s.qty <> (SELECT COALESCE(SUM(b.qty), 0) FROM batches b WHERE b.product_id = s.product_id "
            "AND b.location_id = s.location_id)")
    assert wrong == []


def test_forecast_of_unsold_units():
    from backend.services.expiry import at_risk
    mean = np.full(45, 10.0)
    assert at_risk([(1, 15), (3, 25)], mean) == 0 and at_risk([(0, 15), (3, 25)], mean) == 5
    assert at_risk([(2, 100)], mean) == 70


def test_adding_a_shelf_life_tracks_existing_stock(boss, item):
    product = boss.product(item)
    assert batches(boss, item) == []
    product["shelf_life_days"] = 10
    assert boss.call("PUT", f"/api/products/{item}", product)[0] == 200
    assert sum(q for _, q, _ in batches(boss, item)) == 30
    product["shelf_life_days"] = 0
    assert boss.call("PUT", f"/api/products/{item}", product)[0] == 200
    assert batches(boss, item) == []


# ---------- import ----------
def test_import_products_and_sales(boss):
    n = time.time_ns() % 10**9
    rows = [{"sku": f"I{n}A", "name": "Imported tea", "cost": 10, "price": 15, "category": "Imported", "supplier": "New Supplier",
             "min_stock": 5, "pack_size": 6, "shelf_life_days": 0, "stock_warehouse": 30, "stock_floor": 6},
            {"sku": f"I{n}B", "name": "Imported milk", "cost": 3, "price": 5, "shelf_life_days": 4, "stock_floor": 8, "barcode": f"3{n:011d}"}]
    status, r = boss.call("POST", "/api/import/products", {"rows": rows})
    assert status == 200 and r == {"created": 2, "updated": 0}
    first = next(p for p in boss.get("/api/products") if p["sku"] == f"I{n}A")
    assert (first["warehouse"], first["floor"], first["category"]) == (30, 6, "Imported") and len(first["barcode"]) == 13
    assert batches(boss, next(p for p in boss.get("/api/products") if p["sku"] == f"I{n}B")["id"])[0][1] == 8
    rows[0]["price"] = 16
    assert boss.call("POST", "/api/import/products", {"rows": rows})[1] == {"created": 0, "updated": 2}
    again = next(p for p in boss.get("/api/products") if p["sku"] == f"I{n}A")
    assert again["price"] == 16 and (again["warehouse"], again["floor"]) == (30, 6)     # stock is never booked twice
    status, r = boss.call("POST", "/api/import/products", {"rows": [{"sku": "", "name": "x", "cost": -1, "price": 1}]})
    assert status == 400 and "row 2" in r["detail"]

    d1, d2 = (date.today() - timedelta(days=k) for k in (2, 1))
    sales = [{"day": d.isoformat(), "sku": f"I{n}A", "qty": q} for d, q in ((d1, 4), (d2, 6))]
    assert boss.call("POST", "/api/import/sales", {"rows": sales})[1] == {"imported": 2}
    assert boss.call("POST", "/api/import/sales", {"rows": [{"day": d1.isoformat(), "sku": "nope", "qty": 1}]})[0] == 400
    assert boss.call("POST", "/api/import/sales", {"rows": [{"day": date.today().isoformat(), "sku": f"I{n}A", "qty": 1}]})[0] == 400
    after = next(p for p in boss.get("/api/products") if p["sku"] == f"I{n}A")
    assert (after["warehouse"], after["floor"]) == (30, 6)                  # history does not move stock
    row = next(r for r in boss.get("/api/recommendations")["rows"] if r["sku"] == f"I{n}A")
    assert row["status"] == "new" and row["usable_days"] == 2


def test_repeated_sales_import_does_not_double_history(boss, item):
    sku, day = boss.product(item)["sku"], (date.today() - timedelta(days=3)).isoformat()

    def imported():
        with db.tx() as c:
            return c.one("SELECT COALESCE(SUM(qty), 0) AS q FROM movements WHERE product_id = ? AND doc = 'Import'",
                         (item,))["q"]

    rows = [{"day": day, "sku": sku, "qty": 5}, {"day": day, "sku": sku, "qty": 2}]
    for _ in range(2):
        assert boss.call("POST", "/api/import/sales", {"rows": rows})[0] == 200
        assert imported() == 7
    assert boss.call("POST", "/api/import/sales", {"rows": [{"day": day, "sku": sku, "qty": 4}]})[0] == 200
    assert imported() == 4
    assert (boss.product(item)["floor"], boss.product(item)["warehouse"]) == (10, 20)


def test_expired_goods_do_not_count_as_stock_for_orders(boss):
    pid = perishable(boss)
    assert receive(boss, pid, 50, 1, date.today() - timedelta(days=1))[0] == 200
    rec = next(r for r in boss.get("/api/recommendations")["rows"] if r["id"] == pid)
    assert rec["on_hand"] == 0 and rec["order_in_days"] == 0 and rec["qty"] > 0
    assert receive(boss, pid, 50, 1, date.today() + timedelta(days=4))[0] == 200
    rec = next(r for r in boss.get("/api/recommendations")["rows"] if r["id"] == pid)
    assert rec["on_hand"] == 50 and rec["order_in_days"] != 0


def test_import_needs_the_manager_role(seller):
    assert seller.call("POST", "/api/import/products", {"rows": [{"sku": "a"}]})[0] == 403


# ---------- first run ----------
def test_first_run_setup(tmp_path, monkeypatch):
    if db.IS_PG:
        pytest.skip("uses a separate SQLite file")
    monkeypatch.setattr(db, "SQLITE_PATH", str(tmp_path / "fresh.db"))
    seed.ensure()                                              # no demo data: waits for the first-run screen
    assert api.setup_status() == {"needed": True}
    with pytest.raises(HTTPException):
        api.setup(api.Setup(mode="empty", username="owner", full_name="Owner", password="short"))
    api.setup(api.Setup(mode="empty", username="owner", full_name="Owner", password="long-enough-1"))
    assert api.setup_status() == {"needed": False}
    with pytest.raises(HTTPException) as e:
        api.setup(api.Setup(mode="demo"))
    assert e.value.status_code == 409
    with db.tx() as c:
        assert [(r["username"], r["role"]) for r in c.all("SELECT username, role FROM users")] == [("owner", "admin")]
        assert len(c.all("SELECT id FROM locations")) == 2
        assert forecast.recommendations(c) == [] and forecast.accuracy(c)["all"]["products"] == 0


def test_old_database_is_upgraded(tmp_path, monkeypatch):
    if db.IS_PG:
        pytest.skip("uses a separate SQLite file")
    monkeypatch.setattr(db, "SQLITE_PATH", str(tmp_path / "old.db"))
    with db.tx() as c:
        c.run("CREATE TABLE products (id INTEGER PRIMARY KEY, name TEXT)")
        c.run("CREATE TABLE suppliers (id INTEGER PRIMARY KEY, name TEXT)")
        c.run("INSERT INTO products VALUES (1, 'old')")
        db.create_schema(c)
        assert {"shelf_life_days", "daily_estimate"} <= db.columns(c, "products")
        assert "lead_time_sd" in db.columns(c, "suppliers")
        assert c.one("SELECT shelf_life_days FROM products")["shelf_life_days"] == 0
