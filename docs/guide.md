# StockControl guide

An intelligent inventory management system for a retail store.
Authors: Steshenko Valentyna, Mykhailo Ivanov, group 637 CSE.

## Getting started

You need Python 3.10 or newer ([python.org](https://www.python.org/downloads/); tick **Add Python to PATH** during installation). The first start needs an internet connection. After that the system works offline.

- **Windows:** double-click `start.bat`.
- **VS Code:** choose File, Open Folder and select the project folder. Open `start.bat`, then choose Terminal, Run Active File.
- **macOS / Linux:** `sh start.sh`

The browser opens by itself. The usual address is http://127.0.0.1:8000. If another program uses port 8000, the system takes a different port and prints the address in the start window.

| Username | Password | Role | Access |
|---|---|---|---|
| `sales` | `sales123` | Salesperson | checkout, products without purchase costs, notifications |
| `manager` | `manager123` | Manager | the above, plus stock operations, orders, forecasts, reports |
| `admin` | `admin123` | Administrator | the above, plus users |

These are demo passwords. Change them on the Users page before any real use.

The first start creates a **fictional** store: 36 products and 15 months of simulated sales that end yesterday. **Before a presentation, run `reset_demo.bat`** (or `.venv/bin/python -m backend.database.seed --reset`) so that the history ends yesterday again. This deletes everything you have entered.

## Demo script (5 minutes)

1. Sign in as `manager`. **Today** shows which products to order and how long the others will last.
2. Click **Ground coffee** to see its sales chart, 28-day forecast and reorder point.
3. In **Orders**, find the North Grocery Wholesale section, which includes the coffee, and click Create order. Then click Receive on the new order. The stock goes up and the recommendation disappears.
4. In **Notifications**, the coffee is now under Empty shelf, because it is in the warehouse. In **Stock operations**, transfer some from the warehouse to the sales floor, and the notification closes.
5. In **Checkout** (you can sign in as `sales`), enter the barcode `2000000000015` (milk), press Enter and click Complete sale.
6. **Reports** shows sales dynamics, stock turnover and ABC analysis.

## Where each feature lives

| Feature | File |
|---|---|
| Receipt, sale, transfer, write-off, stocktake | `backend/services/inventory.py` |
| Minimum stock monitoring, notifications | `backend/services/inventory.py`, `sync_alerts` |
| Demand forecasting | `backend/services/forecast.py`, `fit` |
| Order recommendations | `backend/services/forecast.py`, `plan` |
| Sales dynamics, ABC analysis, turnover | `backend/services/reports.py` |
| Sign-in and roles | `backend/security.py` |
| REST API (interactive docs: the system address + `/docs`) | `backend/main.py` |
| Database | `backend/database/db.py` |
| Demo data | `backend/database/seed.py` |
| Web interface | `frontend/` |

## How the intelligent part works

**Forecast.** Three models compete for each product: a 28-day average (the baseline), a day-of-week profile, and Poisson regression (scikit-learn) with weekday, trend and yearly season. The model with the lowest error on three past 14-day windows is chosen (backtesting). Its accuracy is then measured on the latest 14 days, which took no part in the choice. The metric is WAPE = sum of |actual − forecast| / sum of actual.

Days when a product was out of stock are skipped: zero sales from an empty shelf do not mean zero demand (censored demand).

**Order quantity.** L is the delivery time (lead time), R is the number of days between orders (review period), σ is the daily forecast error, and z = 1.645 (95% service level).

- Safety stock = z · σ · √L
- Reorder point = max(demand during L + safety stock, minimum stock)
- Target stock = max(demand during (L + R) + z · σ · √(L + R), reorder point + demand during R)
- Order = target stock − stock on hand − stock on the way, rounded up to full packs

**ABC analysis.** Products are sorted by revenue: A is the first 80%, B the next 15%, C the rest.

**Turnover** = cost of goods sold / average stock value at cost.

## PostgreSQL

The default database is SQLite (the file `stockcontrol.db`), so the project runs without setup. To use PostgreSQL with Docker, run in PowerShell:

```
docker compose up -d
$env:DATABASE_URL="postgresql://stock:stock@127.0.0.1:5432/stockcontrol"
.\start.bat
```

## Tests

`.venv\Scripts\python -m pytest` (macOS / Linux: `.venv/bin/python -m pytest`)

## Prototype limits

- Forecast accuracy was measured on simulated data. It will differ on real sales.
- There are no expiry dates, batches, promotions, holidays or returns. A mistaken sale can be corrected in stock with a stocktake, but it stays in revenue.
- Goods sold by weight are counted in whole units.
- Orders are not sent to suppliers automatically. They can be exported to CSV.
- Notifications appear only inside the system.
