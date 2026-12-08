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

The first start shows a **first-run screen** with two choices:

- **My own store** creates an empty database (the warehouse and the sales floor) and the first administrator, with the username and password you type. Then add products one by one, or use the **Import** page (see below).
- **The demo store** creates a **fictional** store: 39 products and 15 months of simulated sales that end yesterday, and the three demo accounts below.

**Before a presentation, run `reset_demo.bat`** (or `.venv/bin/python -m backend.database.seed --reset`) so that the history ends yesterday again. `reset_empty.bat` (`--empty`) wipes everything and brings the first-run screen back. Both delete everything you have entered. The environment variable `STOCKCONTROL_DEMO=1` skips the first-run screen and loads the demo store on an empty database.

Where the data lives: one file, `stockcontrol.db` (SQLite) in the project folder, or PostgreSQL when `DATABASE_URL` is set. `STOCKCONTROL_DB` moves the SQLite file, so one file per company is the simple way to keep stores apart. Passwords are stored as scrypt hashes. New accounts are created by an administrator on the Users page; there is no self-registration. Databases from earlier versions are upgraded automatically at start.

## Demo script (5 minutes)

1. Sign in as `manager`. **Today** shows which products to order and how long the others will last.
2. Click **Ground coffee** to see its sales chart, 28-day forecast and reorder point.
3. In **Orders**, find the North Grocery Wholesale section, which includes the coffee, and click Create order. Then click Receive on the new order. The stock goes up and the recommendation disappears.
4. In **Notifications**, the coffee is now under Empty shelf, because it is in the warehouse. In **Stock operations**, transfer some from the warehouse to the sales floor, and the notification closes.
5. In **Checkout** (you can sign in as `sales`), enter the barcode `2000000000015` (milk), press Enter and click Complete sale.
6. **Reports** shows sales dynamics, forecast accuracy, stock turnover and ABC analysis.
7. **Expiry** lists goods with a shelf life by batch. Croissants and bread show units that the forecast says will not sell in time.
8. Open **Greek yogurt** or **Oat drink**: they are new products. The forecast page explains that the estimate is blended with the few days of sales so far, and that the safety stock is wider until the models can be tested.
9. Start from an **empty store** (`reset_empty.bat`), then use **Import** with the templates to load products, opening stock and some sales history, and watch the forecast appear.

## Where each feature lives

| Feature | File |
|---|---|
| Receipt, sale, transfer, write-off, stocktake | `backend/services/inventory.py` |
| Minimum stock monitoring, notifications | `backend/services/inventory.py`, `sync_alerts` |
| Batches, FEFO, expired goods | `backend/services/inventory.py`, `move`, `take_batches`; `backend/services/expiry.py` |
| Demand forecasting, learning mode | `backend/services/forecast.py`, `fit` |
| Order recommendations | `backend/services/forecast.py`, `plan` |
| Sales dynamics, ABC analysis, turnover | `backend/services/reports.py` |
| Sign-in and roles | `backend/security.py` |
| REST API (interactive docs: the system address + `/docs`) | `backend/main.py` |
| Database | `backend/database/db.py` |
| Demo data, first-run setup | `backend/database/seed.py`, `POST /api/setup` |
| CSV import | `POST /api/import/products`, `POST /api/import/sales`, Import page |
| Policy simulation | `backend/evaluation.py` |
| Web interface | `frontend/` |

## How the intelligent part works

**Forecast.** Three models compete for each product: a 28-day average (the baseline), a day-of-week profile, and Poisson regression (scikit-learn) with weekday, trend and yearly season. The model with the lowest error on three past 14-day windows is chosen (backtesting). Its accuracy is then measured on the latest 14 days, which took no part in the choice. The metric is WAPE = sum of |actual − forecast| / sum of actual.

Days when a product was out of stock are skipped: zero sales from an empty shelf do not mean zero demand (censored demand).

**New products (learning).** A product with fewer than 14 usable days of sales is *new*; one that has too little history for the backtest (about 84 days) is *learning*. If the manager entered an expected daily demand `e`, it counts as a prior worth 14 days of sales: forecast = (14 · e + units sold) / (14 + days with stock). With no estimate the plain average is used. Until the models can be tested, the forecast error σ is multiplied by 1.5 (new) or 1.25 (learning), so the safety stock is wider. Both statuses show as badges on Orders and in the forecast window.

**Order quantity.** L is the delivery time (lead time), R is the number of days between orders (review period), σ is the daily forecast error, σL is how many days a delivery is usually off (a supplier setting), d is the average daily demand, and z comes from the service level: 98% for ABC class A, 95% for B (and for products not measured yet), 90% for C.

- Safety stock = z · √(L · σ² + (d · σL)²). The second term is the delivery uncertainty; with σL = 0 it is the classic z · σ · √L.
- Reorder point = max(demand during L + safety stock, minimum stock)
- Target stock = max(demand during (L + R) + z · √((L + R) · σ² + (d · σL)²), reorder point + demand during R)
- Order = target stock − stock on hand − stock on the way, rounded up to full packs
- Shelf life S: the order is also limited to the forecast sales in the window from L to L + S days, minus the stock that will still be there when the delivery arrives, so goods are not ordered that cannot sell before they expire (at least one pack is ordered when stock is low).

**Expiry.** Products with a shelf life are tracked in batches (expiry date and location). Receipts without a date get today + shelf life. Sales and transfers take the batch that expires first; expired batches are never sold, and write-offs and stocktake losses take them first. A transfer keeps the expiry dates. Units *at risk* are found by laying the forecast over the batches in expiry order: what the forecast cannot sell before a batch expires is reported on the Expiry and Notifications pages.

**Import.** Two CSV files (the templates can be downloaded on the Import page): products with opening stock, and sales history. A bad row stops the whole import and the message names it. Opening stock counts as stock that was there all along, and imported sales do not change today's stock. Importing the same product and day again replaces the earlier import, so loading a file twice is safe. Keep all sales of one product and day in one file. Days when a product was out of stock cannot be known from history alone, so imported days count as normal.

**ABC analysis.** Products are sorted by revenue: A is the first 80%, B the next 15%, C the rest.

**Turnover** = cost of goods sold / average stock value at cost.

## Evidence: ordering policies compared

`python -m backend.evaluation` simulates the demo store under three ordering policies on identical random demand and late deliveries: the fixed manual minimum, forecast with safety stock, and the full StockControl logic. Result and reading: [evaluation.md](evaluation.md).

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
