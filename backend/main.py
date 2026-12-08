"""StockControl web application: REST API + static web interface."""
import os
import secrets
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import List, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from . import security
from .database import db, seed
from .services import expiry, forecast, inventory, reports
from .security import admin, current_user, manager

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


@asynccontextmanager
async def lifespan(app):
    # STOCKCONTROL_DEMO=1 fills an empty database with the demo store; otherwise the first-run screen asks.
    seed.ensure(demo=os.environ.get("STOCKCONTROL_DEMO") == "1")
    yield


app = FastAPI(title="StockControl", lifespan=lifespan)


@app.exception_handler(db.IntegrityError)
def integrity_error(request: Request, exc: Exception):
    return JSONResponse({"detail": "Not saved: this name, SKU, barcode or username already exists, "
                                   "or a linked record is missing."}, status_code=409)


# ---------- request bodies ----------
class Login(BaseModel):
    username: str = Field(max_length=60)
    password: str = Field(max_length=200)


class Line(BaseModel):
    product_id: int
    qty: int = Field(gt=0, le=100000)


class Sale(BaseModel):
    items: List[Line] = Field(min_length=1, max_length=200)


class Movement(BaseModel):
    type: Literal["receipt", "transfer", "writeoff", "count"]
    product_id: int
    qty: int = Field(ge=0, le=100000)
    location_id: int
    note: str = Field(default="", max_length=200)
    expires_on: Optional[date] = None        # receipts of goods with a shelf life; default = today + shelf life


class Product(BaseModel):
    sku: str = Field(min_length=1, max_length=40)
    barcode: str = Field(pattern=r"^[0-9]{8,14}$")
    name: str = Field(min_length=1, max_length=120)
    category_id: int
    supplier_id: int
    cost: float = Field(ge=0, le=1000000)
    price: float = Field(ge=0, le=1000000)
    min_stock: int = Field(ge=0, le=100000)
    pack_size: int = Field(ge=1, le=10000)
    active: bool = True
    shelf_life_days: int = Field(default=0, ge=0, le=3650)          # 0 = does not expire
    daily_estimate: float = Field(default=0, ge=0, le=100000)       # expected sales per day for a new product


class Category(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class Supplier(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(default="", max_length=120)
    lead_time_days: int = Field(ge=1, le=30)
    review_days: int = Field(default=7, ge=1, le=14)
    lead_time_sd: float = Field(default=0, ge=0, le=10)             # how many days a delivery is usually off


class Order(BaseModel):
    supplier_id: int
    items: List[Line] = Field(min_length=1, max_length=200)


class NewUser(BaseModel):
    username: str = Field(pattern=r"^[a-z0-9._-]{3,40}$")
    full_name: str = Field(min_length=1, max_length=80)
    role: Literal["admin", "manager", "salesperson"]
    password: str = Field(min_length=8, max_length=200)


class Setup(BaseModel):
    mode: Literal["empty", "demo"]
    username: str = Field(default="admin", pattern=r"^[a-z0-9._-]{3,40}$")
    full_name: str = Field(default="Administrator", min_length=1, max_length=80)
    password: str = Field(default="", max_length=200)


class ImportRows(BaseModel):
    rows: List[dict] = Field(min_length=1, max_length=200000)


class ImportProduct(BaseModel):
    sku: str = Field(min_length=1, max_length=40)
    barcode: str = Field(default="", pattern=r"^([0-9]{8,14})?$")
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(default="General", min_length=1, max_length=80)
    supplier: str = Field(default="Main supplier", min_length=1, max_length=80)
    cost: float = Field(ge=0, le=1000000)
    price: float = Field(ge=0, le=1000000)
    min_stock: int = Field(default=0, ge=0, le=100000)
    pack_size: int = Field(default=1, ge=1, le=10000)
    shelf_life_days: int = Field(default=0, ge=0, le=3650)
    daily_estimate: float = Field(default=0, ge=0, le=100000)
    stock_warehouse: int = Field(default=0, ge=0, le=1000000)
    stock_floor: int = Field(default=0, ge=0, le=1000000)


class ImportSale(BaseModel):
    day: date
    sku: str = Field(default="", max_length=40)
    barcode: str = Field(default="", max_length=14)
    qty: int = Field(gt=0, le=100000)
    price: Optional[float] = Field(default=None, ge=0, le=1000000)


class EditUser(BaseModel):
    full_name: str = Field(min_length=1, max_length=80)
    role: Literal["admin", "manager", "salesperson"]
    active: bool
    password: str = Field(default="", max_length=200)


def merged(items):
    """Join repeated lines; a fixed order prevents deadlocks between checkouts."""
    total = {}
    for i in items:
        total[i.product_id] = total.get(i.product_id, 0) + i.qty
    return sorted(total.items())


# ---------- first run ----------
@app.get("/api/setup")
def setup_status():
    with db.tx() as c:
        return {"needed": c.one("SELECT id FROM users LIMIT 1") is None}


@app.post("/api/setup")
def setup(body: Setup):
    """Only works while there are no users: create the first administrator (empty store) or load the demo store."""
    with db.tx() as c:
        if c.one("SELECT id FROM users LIMIT 1"):
            raise HTTPException(409, "StockControl is already set up.")
        if body.mode == "demo":
            seed.base_data(c)
            seed.demo_data(c)
        else:
            if len(body.password) < 8:
                raise HTTPException(400, "The password needs at least 8 characters.")
            seed.locations(c)
            c.run("INSERT INTO users (username, full_name, role, password_hash) VALUES (?,?,?,?)",
                  (body.username, body.full_name.strip(), "admin", security.hash_password(body.password)))
    forecast.clear_cache()
    return {"ok": True}


# ---------- session ----------
@app.post("/api/login")
def login(body: Login, request: Request):
    response = JSONResponse({"ok": True})
    response.set_cookie(security.COOKIE, security.login(body.username, body.password), httponly=True,
                        samesite="strict", secure=request.url.scheme == "https",
                        max_age=security.SESSION_HOURS * 3600)
    return response


@app.post("/api/logout")
def logout(request: Request):
    security.logout(request)
    response = JSONResponse({"ok": True})
    response.delete_cookie(security.COOKIE)
    return response


@app.get("/api/me")
def me(user: dict = Depends(current_user)):
    return user


# ---------- catalogue ----------
@app.get("/api/meta")
def meta(user: dict = Depends(current_user)):
    with db.tx() as c:
        return {"categories": c.all("SELECT * FROM categories ORDER BY name"),
                "suppliers": c.all("SELECT * FROM suppliers ORDER BY name") if user["role"] != "salesperson" else [],
                "locations": c.all("SELECT * FROM locations ORDER BY id")}


@app.get("/api/products")
def products(user: dict = Depends(current_user)):
    with db.tx() as c:
        rows = c.all(
            "SELECT p.*, cat.name AS category, s.name AS supplier, "
            "COALESCE((SELECT SUM(qty) FROM stock k JOIN locations l ON l.id = k.location_id "
            " WHERE k.product_id = p.id AND l.kind = 'floor'), 0) AS floor, "
            "COALESCE((SELECT SUM(qty) FROM stock k JOIN locations l ON l.id = k.location_id "
            " WHERE k.product_id = p.id AND l.kind = 'warehouse'), 0) AS warehouse "
            "FROM products p JOIN categories cat ON cat.id = p.category_id "
            "JOIN suppliers s ON s.id = p.supplier_id ORDER BY p.name")
    if user["role"] == "salesperson":
        for r in rows:
            for field in ("cost", "supplier", "supplier_id"):
                r.pop(field)
    return rows


@app.post("/api/products")
def add_product(body: Product, user: dict = Depends(manager)):
    with db.tx() as c:
        pid = c.insert(
            "INSERT INTO products (sku, barcode, name, category_id, supplier_id, cost, price, min_stock, "
            "pack_size, active, shelf_life_days, daily_estimate) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (body.sku.strip(), body.barcode, body.name.strip(), body.category_id, body.supplier_id, body.cost,
             body.price, body.min_stock, body.pack_size, int(body.active), body.shelf_life_days,
             body.daily_estimate))
        inventory.sync_alerts(c, pid)
        return {"id": pid}


@app.put("/api/products/{product_id}")
def edit_product(product_id: int, body: Product, user: dict = Depends(manager)):
    with db.tx() as c:
        if not c.run("UPDATE products SET sku=?, barcode=?, name=?, category_id=?, supplier_id=?, cost=?, price=?, "
                     "min_stock=?, pack_size=?, active=?, shelf_life_days=?, daily_estimate=? WHERE id=?",
                     (body.sku.strip(), body.barcode, body.name.strip(), body.category_id, body.supplier_id,
                      body.cost, body.price, body.min_stock, body.pack_size, int(body.active),
                      body.shelf_life_days, body.daily_estimate, product_id)):
            raise HTTPException(404, "Product not found.")
        inventory.sync_batches(c, c.one("SELECT * FROM products WHERE id = ?", (product_id,)))
        inventory.sync_alerts(c, product_id)
        return {"id": product_id}


@app.post("/api/categories")
def add_category(body: Category, user: dict = Depends(manager)):
    with db.tx() as c:
        return {"id": c.insert("INSERT INTO categories (name) VALUES (?)", (body.name.strip(),))}


@app.post("/api/suppliers")
def add_supplier(body: Supplier, user: dict = Depends(manager)):
    with db.tx() as c:
        return {"id": c.insert("INSERT INTO suppliers (name, email, lead_time_days, review_days, lead_time_sd) "
                               "VALUES (?,?,?,?,?)", (body.name.strip(), body.email.strip(), body.lead_time_days,
                                                      body.review_days, body.lead_time_sd))}


# ---------- stock operations ----------
@app.post("/api/sales")
def sell(body: Sale, user: dict = Depends(current_user)):
    doc, total = "S-" + secrets.token_hex(4).upper(), 0
    with db.tx() as c:
        floor = inventory.location(c, "floor")
        for pid, qty in merged(body.items):
            product = inventory.get_product(c, pid)
            inventory.move(c, user, "sale", product, qty, from_id=floor, doc=doc)
            total += product["price"] * qty
    return {"doc": doc, "total": round(total, 2)}


@app.post("/api/movements")
def add_movement(body: Movement, user: dict = Depends(manager)):
    """location_id is where goods arrive (receipt), leave (transfer, writeoff) or are counted."""
    with db.tx() as c:
        product = inventory.get_product(c, body.product_id)
        places = [r["id"] for r in c.all("SELECT id FROM locations")]
        if body.location_id not in places:
            raise HTTPException(404, "Location not found.")
        if body.type == "count":
            return {"difference": inventory.count(c, user, product, body.location_id, body.qty, body.note)}
        if body.qty == 0:
            raise HTTPException(400, "Enter a quantity greater than zero.")
        if body.type == "writeoff" and not body.note.strip():
            raise HTTPException(400, "Write the reason for the write-off in the note.")
        other = next(p for p in places if p != body.location_id)
        ends = {"receipt": {"to_id": body.location_id}, "writeoff": {"from_id": body.location_id},
                "transfer": {"from_id": body.location_id, "to_id": other}}[body.type]
        if body.expires_on and (body.type != "receipt" or not product["shelf_life_days"]):
            raise HTTPException(400, "An expiry date only applies to receipts of goods with a shelf life.")
        inventory.move(c, user, body.type, product, body.qty, note=body.note, **ends,
                       expires_on=body.expires_on.isoformat() if body.expires_on else None)
        return {"ok": True}


@app.get("/api/movements")
def movements(type: str = "", product_id: int = 0, user: dict = Depends(manager)):
    with db.tx() as c:
        return c.all(
            "SELECT m.id, m.ts, m.type, m.qty, m.doc, m.note, p.name AS product, p.sku, a.name AS from_name, "
            "b.name AS to_name, u.full_name AS who FROM movements m JOIN products p ON p.id = m.product_id "
            "JOIN users u ON u.id = m.user_id LEFT JOIN locations a ON a.id = m.from_id "
            "LEFT JOIN locations b ON b.id = m.to_id "
            "WHERE (? = '' OR m.type = ?) AND (? = 0 OR m.product_id = ?) ORDER BY m.ts DESC, m.id DESC LIMIT 200",
            (type, type, product_id, product_id))


@app.get("/api/alerts")
def alerts(user: dict = Depends(current_user)):
    with db.tx() as c:
        stock = c.all(
            "SELECT a.id, a.kind, a.created_at, p.id AS product_id, p.name, p.sku, p.min_stock, "
            "(SELECT COALESCE(SUM(qty), 0) FROM stock WHERE product_id = p.id) AS on_hand "
            "FROM alerts a JOIN products p ON p.id = a.product_id WHERE a.resolved_at IS NULL "
            "ORDER BY CASE a.kind WHEN 'out' THEN 0 WHEN 'low' THEN 1 ELSE 2 END, p.name")
        return stock + expiry.alerts(c)


# ---------- expiry ----------
@app.get("/api/expiry")
def expiry_overview(user: dict = Depends(manager)):
    with db.tx() as c:
        return expiry.overview(c)


@app.post("/api/expiry/writeoff")
def write_off_expired(body: dict, user: dict = Depends(manager)):
    """Write off every expired batch of one product, in all locations."""
    with db.tx() as c:
        product = inventory.get_product(c, int(body.get("product_id", 0)))
        rows = c.all("SELECT location_id, SUM(qty) AS qty FROM batches WHERE product_id = ? AND expires_on < ? "
                     "GROUP BY location_id ORDER BY location_id", (product["id"], date.today().isoformat()))
        for r in rows:
            inventory.move(c, user, "writeoff", product, int(r["qty"]), from_id=r["location_id"], note="Expired")
        return {"written_off": sum(int(r["qty"]) for r in rows)}


# ---------- forecasting and orders ----------
@app.get("/api/recommendations")
def recommendations(user: dict = Depends(manager)):
    with db.tx() as c:
        return {"rows": forecast.recommendations(c), "quality": forecast.quality(forecast.all_forecasts(c))}


@app.get("/api/reports/forecast")
def forecast_accuracy(user: dict = Depends(manager)):
    with db.tx() as c:
        return forecast.accuracy(c)


@app.get("/api/forecast/{product_id}")
def product_forecast(product_id: int, user: dict = Depends(manager)):
    with db.tx() as c:
        return {"forecast": forecast.product_forecast(c, product_id)}


@app.get("/api/orders")
def orders(user: dict = Depends(manager)):
    with db.tx() as c:
        rows = c.all("SELECT o.*, s.name AS supplier, s.email, u.full_name AS who FROM orders o "
                     "JOIN suppliers s ON s.id = o.supplier_id JOIN users u ON u.id = o.user_id "
                     "ORDER BY CASE o.status WHEN 'ordered' THEN 0 ELSE 1 END, "
                     "CASE o.status WHEN 'ordered' THEN o.expected_on END, o.id DESC LIMIT 100")
        items = c.all("SELECT i.*, p.name, p.sku, p.barcode FROM order_items i "
                      "JOIN products p ON p.id = i.product_id ORDER BY p.name")
    for r in rows:
        r["items"] = [i for i in items if i["order_id"] == r["id"]]
        r["total"] = round(sum(i["qty"] * i["unit_cost"] for i in r["items"]), 2)
    return rows


@app.post("/api/orders")
def add_order(body: Order, user: dict = Depends(manager)):
    with db.tx() as c:
        supplier = c.one("SELECT * FROM suppliers WHERE id = ?", (body.supplier_id,))
        if not supplier:
            raise HTTPException(404, "Supplier not found.")
        expected = date.today() + timedelta(days=supplier["lead_time_days"])
        oid = c.insert("INSERT INTO orders (supplier_id, status, created_at, expected_on, user_id) "
                       "VALUES (?, 'ordered', ?, ?, ?)",
                       (supplier["id"], inventory.now(), expected.isoformat(), user["id"]))
        for pid, qty in merged(body.items):
            product = inventory.get_product(c, pid)
            if product["supplier_id"] != supplier["id"]:
                raise HTTPException(400, f"{product['name']} comes from another supplier.")
            c.run("INSERT INTO order_items (order_id, product_id, qty, unit_cost) VALUES (?,?,?,?)",
                  (oid, pid, qty, product["cost"]))
        return {"id": oid}


def close_order(c, order_id, status):
    # Only one request can close an order, so a double click never books goods twice.
    if not c.run("UPDATE orders SET status = ?, closed_at = ? WHERE id = ? AND status = 'ordered'",
                 (status, inventory.now(), order_id)):
        raise HTTPException(409, "This order is already closed or does not exist.")


@app.post("/api/orders/{order_id}/receive")
def receive_order(order_id: int, user: dict = Depends(manager)):
    with db.tx() as c:
        close_order(c, order_id, "received")
        warehouse = inventory.location(c, "warehouse")
        for i in c.all("SELECT * FROM order_items WHERE order_id = ? ORDER BY product_id", (order_id,)):
            product = c.one("SELECT * FROM products WHERE id = ?", (i["product_id"],))
            inventory.move(c, user, "receipt", product, i["qty"], to_id=warehouse, doc=f"Order {order_id}",
                           unit_cost=i["unit_cost"])
        return {"ok": True}


@app.post("/api/orders/{order_id}/cancel")
def cancel_order(order_id: int, user: dict = Depends(manager)):
    with db.tx() as c:
        close_order(c, order_id, "cancelled")
        return {"ok": True}


# ---------- reports ----------
def clamp(days):
    return max(7, min(days, 365))


@app.get("/api/dashboard")
def dashboard(user: dict = Depends(manager)):
    with db.tx() as c:
        today = c.one("SELECT COALESCE(SUM(qty * unit_price), 0) AS revenue, COALESCE(SUM(qty), 0) AS units "
                      "FROM movements WHERE type = 'sale' AND day = ?", (date.today().isoformat(),))
        value = c.one("SELECT COALESCE(SUM(s.qty * p.cost), 0) AS v FROM stock s JOIN products p ON p.id = s.product_id")
        return {"today": today, "stock_value": value["v"], "sales": reports.sales(c, 60),
                "turnover": reports.turnover(c, 30)["total"], "recommendations": forecast.recommendations(c)}


@app.get("/api/reports/sales")
def sales_report(days: int = 90, user: dict = Depends(manager)):
    with db.tx() as c:
        return reports.sales(c, clamp(days))


@app.get("/api/reports/abc")
def abc_report(days: int = 90, user: dict = Depends(manager)):
    with db.tx() as c:
        return reports.abc(c, clamp(days))


@app.get("/api/reports/turnover")
def turnover_report(days: int = 90, user: dict = Depends(manager)):
    with db.tx() as c:
        return reports.turnover(c, clamp(days))


# ---------- import ----------
def validated(model, rows, first_row):
    good, errors = [], []
    for i, raw in enumerate(rows, first_row):
        try:
            good.append(model.model_validate(raw))
        except ValidationError as e:
            errors.append(f"row {i}: " + ", ".join(f"{str(x['loc'][-1])} ({x['msg']})" for x in e.errors()))
    if errors:
        more = f" and {len(errors) - 5} more rows" if len(errors) > 5 else ""
        raise HTTPException(400, "Nothing was imported. Fix the file: " + "; ".join(errors[:5]) + more + ".")
    return good


@app.post("/api/import/products")
def import_products(body: ImportRows, user: dict = Depends(manager)):
    """Create products (and their categories and suppliers), or update those with a known SKU.
    Opening stock is booked as receipts for new products only, so a repeated import never doubles stock."""
    rows = validated(ImportProduct, body.rows, 2)          # row 1 of the file is the header
    created = updated = 0
    with db.tx() as c:
        cats = {r["name"].lower(): r["id"] for r in c.all("SELECT id, name FROM categories")}
        sups = {r["name"].lower(): r["id"] for r in c.all("SELECT id, name FROM suppliers")}
        warehouse, floor = inventory.location(c, "warehouse"), inventory.location(c, "floor")
        for r in rows:
            name = r.category.strip()
            cat = cats.get(name.lower()) or cats.setdefault(
                name.lower(), c.insert("INSERT INTO categories (name) VALUES (?)", (name,)))
            name = r.supplier.strip()
            sup = sups.get(name.lower()) or sups.setdefault(
                name.lower(), c.insert("INSERT INTO suppliers (name, email, lead_time_days, review_days) "
                                       "VALUES (?, '', 3, 7)", (name,)))
            old = c.one("SELECT id FROM products WHERE sku = ?", (r.sku.strip(),))
            if old:
                c.run("UPDATE products SET name=?, category_id=?, supplier_id=?, cost=?, price=?, min_stock=?, "
                      "pack_size=?, shelf_life_days=?, daily_estimate=?, active=1 WHERE id=?",
                      (r.name.strip(), cat, sup, r.cost, r.price, r.min_stock, r.pack_size, r.shelf_life_days,
                       r.daily_estimate, old["id"]))
                if r.barcode:
                    c.run("UPDATE products SET barcode = ? WHERE id = ?", (r.barcode, old["id"]))
                inventory.sync_batches(c, c.one("SELECT * FROM products WHERE id = ?", (old["id"],)))
                updated += 1
                continue
            code, n = r.barcode, 5000000 + c.one("SELECT COALESCE(MAX(id), 0) + 1 AS n FROM products")["n"]
            while not code or c.one("SELECT id FROM products WHERE barcode = ?", (code,)):
                code, n = seed.ean13(n), n + 1
            pid = c.insert(
                "INSERT INTO products (sku, barcode, name, category_id, supplier_id, cost, price, min_stock, "
                "pack_size, shelf_life_days, daily_estimate) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (r.sku.strip(), code, r.name.strip(), cat, sup, r.cost, r.price, r.min_stock, r.pack_size,
                 r.shelf_life_days, r.daily_estimate))
            product = c.one("SELECT * FROM products WHERE id = ?", (pid,))
            for qty, place in ((r.stock_warehouse, warehouse), (r.stock_floor, floor)):
                if qty:
                    inventory.move(c, user, "receipt", product, qty, to_id=place, doc="Import", note="Opening stock")
            inventory.sync_alerts(c, pid)
            created += 1
    forecast.clear_cache()
    return {"created": created, "updated": updated}


@app.post("/api/import/sales")
def import_sales(body: ImportRows, user: dict = Depends(manager)):
    """Past sales for the forecast (date, SKU or barcode, quantity, optional price).
    They are history only: they do not change the stock that is on the shelves now.
    Importing a product's day again replaces what was imported for that day."""
    rows = validated(ImportSale, body.rows, 2)
    if any(r.day >= date.today() for r in rows):
        raise HTTPException(400, "Nothing was imported. Sales must be dated before today.")
    with db.tx() as c:
        by_sku, by_code = {}, {}
        for p in c.all("SELECT id, sku, barcode, price, cost FROM products"):
            by_sku[p["sku"]], by_code[p["barcode"]] = p, p
        journal, unknown = [], set()
        for r in rows:
            p = by_sku.get(r.sku.strip()) or by_code.get(r.barcode.strip())
            if not p:
                unknown.add(r.sku or r.barcode or "(empty)")
                continue
            journal.append((f"{r.day} 12:00:00", r.day.isoformat(), "sale", p["id"], None, None, r.qty,
                            p["price"] if r.price is None else r.price, p["cost"], user["id"], "Import", ""))
        if unknown:
            raise HTTPException(400, "Nothing was imported. Unknown products: " + ", ".join(sorted(unknown)[:8]) + ".")
        # A day imported before is replaced, so loading the same file twice does not double the history.
        c.many("DELETE FROM movements WHERE type = 'sale' AND doc = 'Import' AND product_id = ? AND day = ?",
               sorted({(m[3], m[1]) for m in journal}))
        c.many("INSERT INTO movements (ts, day, type, product_id, from_id, to_id, qty, unit_price, unit_cost, "
               "user_id, doc, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", journal)
    forecast.clear_cache()
    return {"imported": len(journal)}


# ---------- users ----------
@app.get("/api/users")
def users(user: dict = Depends(admin)):
    with db.tx() as c:
        return c.all("SELECT id, username, full_name, role, active FROM users ORDER BY id")


@app.post("/api/users")
def add_user(body: NewUser, user: dict = Depends(admin)):
    with db.tx() as c:
        return {"id": c.insert("INSERT INTO users (username, full_name, role, password_hash) VALUES (?,?,?,?)",
                               (body.username, body.full_name.strip(), body.role,
                                security.hash_password(body.password)))}


@app.put("/api/users/{user_id}")
def edit_user(user_id: int, body: EditUser, user: dict = Depends(admin)):
    if user_id == user["id"] and (body.role != "admin" or not body.active):
        raise HTTPException(400, "You cannot remove your own administrator access.")
    if body.password and len(body.password) < 8:
        raise HTTPException(400, "The password needs at least 8 characters.")
    with db.tx() as c:
        if not c.run("UPDATE users SET full_name = ?, role = ?, active = ? WHERE id = ?",
                     (body.full_name.strip(), body.role, int(body.active), user_id)):
            raise HTTPException(404, "User not found.")
        if body.password:
            c.run("UPDATE users SET password_hash = ? WHERE id = ?", (security.hash_password(body.password), user_id))
        if body.password or not body.active:
            c.run("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return {"ok": True}


# ---------- web interface ----------
@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
