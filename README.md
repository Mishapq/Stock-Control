# StockControl

An intelligent inventory management system for a retail store.
Authors: Steshenko Valentyna, Mykhailo Ivanov, group 637 CSE.

![Today page](docs/screenshots/today.png)

## Features

- Goods receipt, sale, transfer, write-off and stocktake, with barcodes and categories
- Minimum stock monitoring with notifications
- Expiry control: goods with a shelf life are kept in batches, the oldest sells first, expired goods are never sold
- Demand forecasting on sales history (scikit-learn), with a "learning" mode for new products
- Recommendations on what, how much and when to order (safety stock, delivery variability, service level by ABC class, shelf-life limit)
- Start with an empty store of your own, or import products, stock and sales history from CSV files
- Reports: sales dynamics, ABC analysis, stock turnover
- Roles: administrator, manager, salesperson

## Quick start

Requires Python 3.10 or newer.

- **Windows:** double-click `start.bat`
- **macOS / Linux:** `sh start.sh`

The first start installs the packages. The browser opens by itself and asks how to start:

- **My own store:** empty. You create the administrator, then add products or import CSV files (Import page).
- **The demo store:** 39 products and 15 months of simulated sales, with these accounts:

| Username | Password | Role |
|---|---|---|
| `sales` | `sales123` | Salesperson |
| `manager` | `manager123` | Manager |
| `admin` | `admin123` | Administrator |

These are demo accounts. Change the passwords before any real use. The store and its sales are simulated.
`reset_demo.bat` loads fresh demo data, `reset_empty.bat` wipes everything so that the first screen appears again.

## Project structure

```
Stock-Control/
├── backend/               Server (Python, FastAPI)
│   ├── main.py            REST API
│   ├── security.py        Sign-in and roles
│   ├── database/
│   │   ├── db.py          Tables, SQLite and PostgreSQL
│   │   └── seed.py        Demo data
│   └── services/
│       ├── inventory.py   Stock movements, batches (FEFO), notifications
│       ├── forecast.py    Demand forecast, learning, order recommendations
│       ├── expiry.py      Expiry control, units that will not sell in time
│       └── reports.py     Sales, ABC, turnover
│   └── evaluation.py      Simulation: ordering policies compared
├── frontend/              Web interface (HTML, CSS, JavaScript)
│   ├── index.html
│   ├── css/
│   ├── js/
│   └── fonts/
├── tests/                 Automated tests
├── docs/                  Guide and screenshots
├── start.bat, start.sh    Start the system
├── reset_demo.bat         Load fresh demo data
├── reset_empty.bat        Wipe everything (first-run screen)
├── docker-compose.yml     PostgreSQL (optional)
└── requirements.txt       Python packages
```

Formulas, a 5-minute demo script, PostgreSQL setup and known limits: [docs/guide.md](docs/guide.md).

## More screenshots

| Checkout | Orders |
|---|---|
| ![Checkout](docs/screenshots/checkout.png) | ![Orders](docs/screenshots/orders.png) |
