# Ordering policies compared in simulation

`python -m backend.evaluation` (about two minutes). Three policies run on exactly the same random demand and the same
late deliveries, for 36 products sampled evenly from the demo catalogue, after a 330-day warm-up under the manual rule.

| Policy | What it does |
|---|---|
| fixed minimum | orders a fixed quantity when stock plus orders falls to a minimum set once from typical sales (the manual rule the project replaces) |
| forecast | forecast and safety stock for demand error only, 95 % for every product |
| StockControl | adds delivery-time variability, service level by ABC class (A 98 %, B 95 %, C 90 %) and the shelf-life limit on order size |

## Result (36 products, 120 days, seed 637)

| Policy | Demand met | Product-days with an empty shelf | Lost margin | Written off (cost) | Average stock at cost | Orders |
|---|---|---|---|---|---|---|
| fixed minimum | 89.7% | 15.2% | 103,353 | 3,270 | 58,841 | 618 |
| forecast | 98.8% | 1.9% | 9,755 | 1,605 | 70,435 | 832 |
| StockControl | 99.3% | 1.3% | 6,684 | 765 | 76,650 | 854 |

Two more seeds (11 and 42) give the same picture: demand met 89.4 / 89.8 % for the fixed minimum against 99.4 / 99.3 % for
StockControl, lost margin down by 94-95 %, write-offs down by 70-72 %.

## How to read it

- **Availability is bought with stock.** StockControl holds about 30 % more stock at cost than the fixed minimum. It does
  not reduce inventory: it removes most lost sales, and spends the stock where the forecast says it is needed.
- **The fixed minimum is a deliberately plain baseline.** It is set once from typical daily sales and ignores delivery
  time, which is up to 8 days for some suppliers. The middle row, forecast with safety stock, is the stronger comparison:
  it already removes most of the gap. Against it, StockControl's additions (delivery variability, class service levels,
  shelf-life limit) add about half a point of demand met and cut the write-offs by 30-50 %, for about 9-10 % more stock.
- **Simulation, not a field trial.** Demand comes from the same generator as the demo data (Poisson with weekday, season
  and trend), so the forecast models suit it. Real data would show larger errors. The numbers support the method, not a
  promise for a particular store.
- Unmet demand is lost, not back-ordered. Write-offs only occur for goods with a shelf life.
