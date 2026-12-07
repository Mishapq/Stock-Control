"""StockControl web application: REST API + static web interface."""
import secrets
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import List, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import security
from .database import db, seed
from .services import forecast, inventory, reports
from .security import admin, current_user, manager

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


@asynccontextmanager
async def lifespan(app):
    seed.ensure()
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


class Category(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class Supplier(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(default="", max_length=120)
    lead_time_days: int = Field(ge=1, le=30)
    review_days: int = Field(default=7, ge=1, le=14)


class Order(BaseModel):
    supplier_id: int
    items: List[Line] = Field(min_length=1, max_length=200)


class NewUser(BaseModel):
    username: str = Field(pattern=r"^[a-z0-9._-]{3,40}$")
    full_name: str = Field(min_length=1, max_length=80)
    role: Literal["admin", "manager", "salesperson"]
    password: str = Field(min_length=8, max_length=200)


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
            "pack_size, active) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (body.sku.strip(), body.barcode, body.name.strip(), body.category_id, body.supplier_id, body.cost,
             body.price, body.min_stock, body.pack_size, int(body.active)))
        inventory.sync_alerts(c, pid)
        return {"id": pid}


@app.put("/api/products/{product_id}")
def edit_product(product_id: int, body: Product, user: dict = Depends(manager)):
    with db.tx() as c:
        if not c.run("UPDATE products SET sku=?, barcode=?, name=?, category_id=?, supplier_id=?, cost=?, price=?, "
                     "min_stock=?, pack_size=?, active=? WHERE id=?",
                     (body.sku.strip(), body.barcode, body.name.strip(), body.category_id, body.supplier_id,
                      body.cost, body.price, body.min_stock, body.pack_size, int(body.active), product_id)):
            raise HTTPException(404, "Product not found.")
        inventory.sync_alerts(c, product_id)
        return {"id": product_id}


@app.post("/api/categories")
def add_category(body: Category, user: dict = Depends(manager)):
    with db.tx() as c:
        return {"id": c.insert("INSERT INTO categories (name) VALUES (?)", (body.name.strip(),))}


@app.post("/api/suppliers")
def add_supplier(body: Supplier, user: dict = Depends(manager)):
    with db.tx() as c:
        return {"id": c.insert("INSERT INTO suppliers (name, email, lead_time_days, review_days) VALUES (?,?,?,?)",
                               (body.name.strip(), body.email.strip(), body.lead_time_days,
                                body.review_days))}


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
        inventory.move(c, user, body.type, product, body.qty, note=body.note, **ends)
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
        return c.all(
            "SELECT a.id, a.kind, a.created_at, p.id AS product_id, p.name, p.sku, p.min_stock, "
            "(SELECT COALESCE(SUM(qty), 0) FROM stock WHERE product_id = p.id) AS on_hand "
            "FROM alerts a JOIN products p ON p.id = a.product_id WHERE a.resolved_at IS NULL "
            "ORDER BY CASE a.kind WHEN 'out' THEN 0 WHEN 'low' THEN 1 ELSE 2 END, p.name")


# ---------- forecasting and orders ----------
@app.get("/api/recommendations")
def recommendations(user: dict = Depends(manager)):
    with db.tx() as c:
        return {"rows": forecast.recommendations(c), "quality": forecast.quality(forecast.all_forecasts(c))}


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
