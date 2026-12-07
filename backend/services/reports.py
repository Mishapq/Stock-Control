"""Analytical reports: sales dynamics, ABC analysis, stock turnover."""
from datetime import date, timedelta


def period(days):
    """The last full `days` days: today is incomplete, so it is left out."""
    today = date.today()
    return (today - timedelta(days=days)).isoformat(), (today - timedelta(days=1)).isoformat()


def sales(c, days):
    start, end = period(days)
    found = {r["day"]: r for r in c.all(
        "SELECT day, SUM(qty * unit_price) AS revenue, SUM(qty * (unit_price - unit_cost)) AS profit, "
        "SUM(qty) AS units FROM movements WHERE type = 'sale' AND day BETWEEN ? AND ? GROUP BY day", (start, end))}
    out = []
    for i in range(days):
        d = (date.fromisoformat(start) + timedelta(days=i)).isoformat()
        out.append(found.get(d) or {"day": d, "revenue": 0, "profit": 0, "units": 0})
    return out


def abc(c, days):
    start, end = period(days)
    rows = c.all(
        "SELECT p.id, p.sku, p.name, cat.name AS category, COALESCE(SUM(m.qty), 0) AS units, "
        "COALESCE(SUM(m.qty * m.unit_price), 0) AS revenue, "
        "COALESCE(SUM(m.qty * (m.unit_price - m.unit_cost)), 0) AS profit "
        "FROM products p JOIN categories cat ON cat.id = p.category_id "
        "LEFT JOIN movements m ON m.product_id = p.id AND m.type = 'sale' AND m.day BETWEEN ? AND ? "
        "WHERE p.active = 1 GROUP BY p.id, p.sku, p.name, cat.name ORDER BY revenue DESC, p.name", (start, end))
    total, before = sum(r["revenue"] for r in rows), 0
    for r in rows:
        # A product belongs to the class in which its share starts: A up to 80 %, B up to 95 %.
        share = before / total if total else 1
        r["cls"] = "C" if not r["revenue"] else "A" if share < 0.8 else "B" if share < 0.95 else "C"
        before += r["revenue"]
        r["share"] = r["revenue"] / total if total else 0
        r["cumulative"] = before / total if total else 0
    return rows


def turnover(c, days):
    """Turnover = cost of goods sold / average stock value at cost, by category.
    Past stock is rebuilt by walking the movement journal back from today."""
    start, end = period(days)
    cats = {r["id"]: {"category": r["name"], "cogs": 0.0, "value": float(r["value"]), "sum": 0.0} for r in c.all(
        "SELECT cat.id, cat.name, COALESCE(SUM(s.qty * p.cost), 0) AS value FROM categories cat "
        "JOIN products p ON p.category_id = cat.id LEFT JOIN stock s ON s.product_id = p.id "
        "GROUP BY cat.id, cat.name ORDER BY cat.name")}
    by_day = {}
    for r in c.all(
            "SELECT m.day, p.category_id AS cat, "
            "SUM(CASE WHEN m.to_id IS NOT NULL THEN m.qty * p.cost ELSE 0 END) - "
            "SUM(CASE WHEN m.from_id IS NOT NULL THEN m.qty * p.cost ELSE 0 END) AS delta, "
            "SUM(CASE WHEN m.type = 'sale' THEN m.qty * m.unit_cost ELSE 0 END) AS cogs "
            "FROM movements m JOIN products p ON p.id = m.product_id WHERE m.day >= ? "
            "GROUP BY m.day, p.category_id", (start,)):
        by_day.setdefault(r["day"], []).append(r)
    closing = {k: v["value"] for k, v in cats.items()}
    for r in by_day.get(date.today().isoformat(), []):
        closing[r["cat"]] -= r["delta"]
    for i in range(days):
        day = (date.fromisoformat(end) - timedelta(days=i)).isoformat()
        for k, v in cats.items():
            v["sum"] += closing[k]
        for r in by_day.get(day, []):
            cats[r["cat"]]["cogs"] += r["cogs"]
            closing[r["cat"]] -= r["delta"]

    def line(name, cogs, total, value):
        avg = total / days
        return {"category": name, "cogs": cogs, "avg_stock": avg, "stock_now": value,
                "turnover": cogs / avg if avg > 0 else None,
                "days_of_stock": avg / (cogs / days) if cogs > 0 else None}

    rows = [line(v["category"], v["cogs"], v["sum"], v["value"]) for v in cats.values()]
    return {"rows": sorted(rows, key=lambda r: -(r["turnover"] or 0)),
            "total": line("All products", *(sum(v[k] for v in cats.values()) for k in ("cogs", "sum", "value")))}
