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

os.environ["STOCKCONTROL_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

import numpy as np
import pytest
import uvicorn

from backend.database import db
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
