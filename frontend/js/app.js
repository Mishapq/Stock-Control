"use strict";
/* ---------- helpers ---------- */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = v => String(v ?? "").replace(/[&<>"']/g, ch => `&#${ch.charCodeAt(0)};`);
const num = (v, d = 0) => Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const uah = (v, d = 0) => "₴" + num(v, d);
const pct = v => v == null ? "n/a" : Math.round(v * 100) + "%";
const day = s => new Date(s.slice(0, 10) + "T12:00").toLocaleDateString("en-GB", { day: "numeric", month: "short" });
const days = n => `${n} ${n === 1 ? "day" : "days"}`;
const MODEL = { average: "28-day average", weekday: "weekday profile", poisson: "Poisson regression", estimate: "your estimate blended with the sales so far" };
/* A product with little history: "New product" (under 14 days of sales) or "Learning" (not enough for the backtest). */
const learn = r => r.status === "new" ? pill("New product", "blue") + " " : r.status === "learning" ? pill("Learning", "amber") + " " : "";
/* Read a CSV file: separator ; , or tab, quoted cells, first row = column names. */
function parseCsv(text) {
  text = text.replace(/^\uFEFF/, "");
  const first = text.split(/\r?\n/, 1)[0], sep = [";", ",", "\t"].map(c => [c, first.split(c).length]).sort((a, b) => b[1] - a[1])[0][0];
  const rows = []; let row = [], cell = "", quoted = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) { if (ch === '"') { if (text[i + 1] === '"') { cell += '"'; i++; } else quoted = false; } else cell += ch; }
    else if (ch === '"') quoted = true;
    else if (ch === sep) { row.push(cell); cell = ""; }
    else if (ch === "\n" || ch === "\r") { if (ch === "\r" && text[i + 1] === "\n") i++; row.push(cell); rows.push(row); row = []; cell = ""; }
    else cell += ch;
  }
  if (cell || row.length) { row.push(cell); rows.push(row); }
  const [head, ...body] = rows.filter(r => r.some(x => x.trim()));
  if (!head) return [];
  const keys = head.map(h => h.trim().toLowerCase().replace(/\s+/g, "_"));
  return body.map(r => Object.fromEntries(keys.map((k, i) => [k, (r[i] ?? "").trim()])));
}
/* Numbers become numbers (comma decimals are fine), empty cells are left out so the defaults apply. */
function typed(rows, numeric) {
  return rows.map(r => Object.fromEntries(Object.entries(r).filter(([, v]) => v !== "").map(([k, v]) => [k, numeric.includes(k) ? Number(v.replace(",", ".")) : v])));
}
const isoDate = v => /^(\d{1,2})[./](\d{1,2})[./](\d{4})$/.test(v) ? v.replace(/^(\d{1,2})[./](\d{1,2})[./](\d{4})$/, (m, d, mo, y) => `${y}-${mo.padStart(2, "0")}-${d.padStart(2, "0")}`) : v;
const TYPE = { receipt: "Receipt", sale: "Sale", transfer: "Transfer", writeoff: "Write-off", count: "Stocktake" };
const ROLE = { admin: "Administrator", manager: "Manager", salesperson: "Salesperson" };
/* Picture for a product: first keyword found in its name, then a box. */
const PICS = Object.entries({ "ice cream": "🍦", milk: "🥛", kefir: "🥛", butter: "🧈", "sour cream": "🥣", cheese: "🧀", yogurt: "🍓", croissant: "🥐", baguette: "🥖", rye: "🍞", loaf: "🍞", bread: "🍞", banana: "🍌", apple: "🍎", tomato: "🍅", potato: "🥔", lemon: "🍋", buckwheat: "🌾", rice: "🍚", spaghetti: "🍝", pasta: "🍝", oil: "🌻", sugar: "🍬", egg: "🥚", chocolate: "🍫", coffee: "☕", tea: "🍵", salt: "🧂", water: "💧", juice: "🧃", cola: "🥤", kvass: "🍺", "dish soap": "🧽", soap: "🧼", laundry: "🧺", "toilet paper": "🧻", towel: "🧻", trash: "🗑️", honey: "🍯", meat: "🥩", fish: "🐟", carrot: "🥕", orange: "🍊", cookie: "🍪", candy: "🍬", wine: "🍷", beer: "🍺" });
const emoji = name => (PICS.find(([k]) => new RegExp("\\b" + k, "i").test(name)) || [0, "📦"])[1];
const pic = name => `<span class="pic" aria-hidden="true">${emoji(name)}</span>`;
const prod = (name, id) => id ? `<button class="link" data-forecast="${id}">${pic(name)}<span>${esc(name)}</span></button>` : `<span class="prod">${pic(name)}<span>${esc(name)}</span></span>`;
const pill = (text, color = "") => `<span class="pill ${color}">${text}</span>`;
const icon = d => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const BRAND = `<div class="brand"><svg viewBox="0 0 34 34" aria-hidden="true"><rect width="34" height="34" rx="11" fill="#0b7a53"/><path d="M9 24v-5M17 24V14M25 24V9" stroke="#fff" stroke-width="4" stroke-linecap="round"/></svg>StockControl</div>`;
const state = { user: null, meta: null, cart: new Map() };

async function api(path, body, method) {
  let r;
  try {
    r = await fetch("/api/" + path, body === undefined && !method ? {} :
      { method: method || "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  } catch { throw new Error("The server does not respond. Check that StockControl is running."); }
  const data = await r.json().catch(() => ({}));
  if (r.ok) return data;
  if (r.status === 401 && state.user) { state.user = null; state.cart.clear(); showLogin(); }
  const d = data.detail;
  throw new Error(Array.isArray(d) ? d.map(e => `${String(e.loc.at(-1)).replace(/_/g, " ")}: ${e.msg}`).join("; ") : d || `Server error (${r.status}).`);
}
let toastTimer;
function toast(text, fail) {
  const t = $("#toast"); t.textContent = text; t.className = "on" + (fail ? " fail" : "");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.className = "", fail ? 6000 : 3000);
}
/* Run an action from a button: block double clicks, show errors. */
async function act(button, fn) {
  if (button) button.disabled = true;
  try { return await fn(); } catch (e) { toast(e.message, true); } finally { if (button) button.disabled = false; }
}
const options = (list, selected) => list.map(o => `<option value="${o.id}" ${o.id === selected ? "selected" : ""}>${esc(o.name)}</option>`).join("");
function dialog(html, onSave) {
  const d = $("#dialog");
  d.innerHTML = `<form>${html}<p class="error" role="alert"></p><div class="actions"><button type="button" data-close>${onSave ? "Cancel" : "Close"}</button></div></form>`;
  $("[data-close]", d).onclick = () => d.close();
  if (onSave) $(".actions", d).insertAdjacentHTML("beforeend", `<button class="main">${onSave.label}</button>`);
  $("form", d).onsubmit = async e => {
    e.preventDefault();
    if (!onSave) return d.close();
    const b = $("button.main", d); b.disabled = true;
    try { await onSave.run(new FormData(e.target)); d.close(); } catch (err) { $(".error", d).textContent = err.message; b.disabled = false; }
  };
  if (!d.open) d.showModal();
  return d;
}
function csv(name, head, rows) {
  const cell = v => {
    let s = typeof v === "number" ? String(Math.round(v * 10000) / 10000).replace(".", ",") : String(v);
    if (typeof v !== "number" && /^[=+\-@]/.test(s)) s = "'" + s;   // a name must never run as a formula
    return `"${s.replace(/"/g, '""')}"`;
  };
  const blob = new Blob(["﻿" + [head, ...rows].map(r => r.map(cell).join(";")).join("\r\n")], { type: "text/csv" });
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/* ---------- charts ---------- */
function showTip(e, text) {
  const t = $("#tip"); t.textContent = text; t.hidden = false;
  t.style.left = Math.min(e.clientX + 14, innerWidth - t.offsetWidth - 8) + "px"; t.style.top = Math.max(8, e.clientY - t.offsetHeight - 10) + "px";
}
const hideTip = () => $("#tip").hidden = true;
function niceMax(v) {
  if (v <= 40) return Math.max(4, Math.ceil(v / 4) * 4);   // whole numbers on all four grid lines
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 1.2, 1.6, 2, 2.4, 3, 4, 5, 6, 8, 10].map(m => m * p).find(m => m >= v);
}
/* points: [{day, a, b, low, high, tip}] - a = blue solid line, b = orange dashed line, low/high = band */
function lineChart(el, points, { fmt = num, label, fill }) {
  const draw = () => {
    const W = Math.max(300, el.clientWidth), H = 240, L = 52, R = 12, T = 10, B = 26;
    const top = niceMax(Math.max(...points.map(p => Math.max(p.a ?? 0, p.b ?? 0, p.high ?? 0))));
    const x = i => L + (W - L - R) * i / (points.length - 1), y = v => T + (H - T - B) * (1 - v / top);
    const path = k => points.map((p, i) => p[k] == null ? "" : `${i && points[i - 1][k] != null ? "L" : "M"}${x(i).toFixed(1)} ${y(p[k]).toFixed(1)}`).join("");
    const band = points.map((p, i) => ({ ...p, i })).filter(p => p.high != null);
    const step = Math.ceil(points.length / Math.max(3, Math.floor(W / 95)));
    el.innerHTML = `<svg class="chart" viewBox="0 0 ${W} ${H}" height="${H}" role="img" aria-label="${esc(label)}">
      ${[0, .25, .5, .75, 1].map(f => `<line x1="${L}" x2="${W - R}" y1="${y(top * f)}" y2="${y(top * f)}" style="stroke:var(${f ? "--line" : "--edge"})"/><text x="${L - 7}" y="${y(top * f) + 4}" text-anchor="end">${fmt(top * f)}</text>`).join("")}
      ${points.map((p, i) => i % step ? "" : `<text x="${x(i)}" y="${H - 6}" text-anchor="${i ? i > points.length - 4 ? "end" : "middle" : "start"}">${day(p.day)}</text>`).join("")}
      ${band.length ? `<path style="fill:var(--violet)" opacity=".16" d="M${band.map(p => `${x(p.i)} ${y(p.high)}`).join("L")}L${band.reverse().map(p => `${x(p.i)} ${y(p.low)}`).join("L")}Z"/>` : ""}
      ${fill ? `<path d="${path("a")}L${x(points.length - 1)} ${y(0)}L${x(0)} ${y(0)}Z" style="fill:var(--green)" opacity=".12"/>` : ""}
      <path d="${path("a")}" fill="none" style="stroke:var(--green)" stroke-width="2" stroke-linejoin="round"/>
      <path d="${path("b")}" fill="none" style="stroke:var(--violet)" stroke-width="2" stroke-dasharray="5 4"/>
      <line class="cross" y1="${T}" y2="${H - B}" style="stroke:var(--soft)" visibility="hidden"/>
      <rect x="${L}" y="0" width="${W - L - R}" height="${H}" fill="transparent"/></svg>`;
    const svg = $("svg", el), cross = $(".cross", el);
    $("rect", svg).onpointermove = e => {
      const px = (e.clientX - svg.getBoundingClientRect().left) * W / svg.getBoundingClientRect().width;
      const i = Math.max(0, Math.min(points.length - 1, Math.round((px - L) / (W - L - R) * (points.length - 1))));
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
      showTip(e, points[i].tip);
    };
    $("rect", svg).onpointerleave = () => { hideTip(); cross.setAttribute("visibility", "hidden"); };
  };
  draw();
  let width = el.clientWidth;
  new ResizeObserver(() => { if (el.isConnected && el.clientWidth !== width) { width = el.clientWidth; draw(); } }).observe(el);
}
function salesChart(el, rows) {
  lineChart(el, rows.map(r => ({ day: r.day, a: r.revenue, tip: `${day(r.day)}\nRevenue ${uah(r.revenue)}\nGross profit ${uah(r.profit)}\n${num(r.units)} units` })),
    { fmt: v => v >= 1000 ? `₴${+(v / 1000).toFixed(1)}k` : uah(v), label: "Daily revenue", fill: true });
}
/* EAN-13 barcode as SVG */
function barcode(code) {
  if (!/^\d{13}$/.test(code)) return "";
  const A = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"];
  const P = ["AAAAAA", "AABABB", "AABBAB", "AABBBA", "ABAABB", "ABBAAB", "ABBBAA", "ABABAB", "ABABBA", "ABBABA"][code[0]];
  const inv = s => [...s].map(b => b === "1" ? "0" : "1").join(""), rev = s => [...s].reverse().join("");
  const left = [...code.slice(1, 7)].map((d, i) => P[i] === "A" ? A[d] : rev(inv(A[d]))).join("");
  const bits = "101" + left + "01010" + [...code.slice(7)].map(d => inv(A[d])).join("") + "101";
  return `<svg class="code" viewBox="-11 0 117 62" role="img" aria-label="Barcode ${code}">${[...bits].map((b, i) => b === "1" ? `<rect x="${i}" width="1" height="48"/>` : "").join("")}<text x="47" y="60" text-anchor="middle" style="font:11px Arial;fill:#000;letter-spacing:1px">${code}</text></svg>`;
}

/* ---------- pages ---------- */
const stockNote = r => (r.on_hand === 0 ? pill("Out of stock", "red")
  : r.days_of_stock != null && r.days_of_stock <= r.lead_time_days && !r.on_order ? pill("Ends before delivery", "amber")
  : pill(`${num(r.on_hand)} in stock`)) + (r.on_order ? " " + pill(`${num(r.on_order)} on the way`, "blue") : "");

const pages = {
  async today(main) {
    const d = await api("dashboard"), rec = d.recommendations;
    const now = rec.filter(r => r.order_in_days === 0), span = 14;
    const runway = rec.filter(r => r.days_of_stock != null).sort((a, b) => a.days_of_stock - b.days_of_stock).slice(0, 10);
    const slow = rec.filter(r => r.has_forecast && r.on_hand > 0 && r.days_of_stock == null);
    const out = rec.filter(r => r.on_hand === 0), late = rec.filter(r => r.on_hand > 0 && r.days_of_stock != null && r.days_of_stock <= r.lead_time_days);
    const health = [["Out of stock", out.length, "--bad-bar"], ["Ends before a new order could arrive", late.length, "--warn-bar"], ["Enough", rec.length - out.length - late.length - slow.length, "--green"], ["Too much, over 45 days", slow.length, "--violet"]];
    const week = d.sales.slice(-7).reduce((s, r) => s + r.revenue, 0), before = d.sales.slice(-14, -7).reduce((s, r) => s + r.revenue, 0);
    main.innerHTML = `
      <section class="hero"><div><h1>${now.length ? `${num(now.length)} ${now.length === 1 ? "product needs" : "products need"} ordering today` : "Nothing to order today"}</h1>
        <p>${now.length ? `The suggested orders cost ${uah(now.reduce((s, r) => s + r.qty * r.cost, 0))}.` : "Stock and open orders cover the expected demand."}</p>
        <a class="button" href="#orders">${now.length ? "Review orders" : "Open orders"}</a></div>
        <div class="basket">${now.slice(0, 6).map(r => `<button data-forecast="${r.id}"><span aria-hidden="true">${emoji(r.name)}</span>${esc(r.name.split(",")[0])}<b>order ${num(r.qty)}</b></button>`).join("")}</div></section>
      <div class="two"><section><div class="head in"><h2>Revenue, last 60 days</h2></div><div class="figures">
        <div><div class="num">${uah(d.today.revenue)}</div><span class="soft small">today, ${num(d.today.units)} units</span></div>
        <div><div class="num">${uah(week)}</div><span class="soft small">last 7 full days${before ? `, ${week >= before ? "up" : "down"} ${pct(Math.abs(week / before - 1))}` : ""}</span></div></div><div id="chart" style="margin-top:14px"></div></section>
      <section><h2>Stock health</h2><div class="health" aria-hidden="true">${health.filter(h => h[1]).map(h => `<i style="flex:${h[1]};background:var(${h[2]})"></i>`).join("")}</div>
        <div class="keys">${health.map(h => `<div><i class="dot" style="background:var(${h[2]})"></i>${h[0]}<b>${num(h[1])}</b></div>`).join("")}</div>
        <div class="figures" style="margin-top:22px"><div><div class="num">${uah(d.stock_value)}</div><span class="soft small">stock at cost</span></div><div><div class="num">${d.turnover.days_of_stock == null ? "n/a" : num(d.turnover.days_of_stock, 1) + " days"}</div><span class="soft small">average time to sell it</span></div></div></section></div>
      <section><h2>Running out first</h2>
        <div class="legend"><span><i class="key" style="width:3px;height:14px;border-radius:2px;background:var(--text)"></i>delivery time if ordered today</span><span>Full bar is 14 days</span></div>
        <div class="run">${runway.map(r => `<div>${prod(r.name, r.id)}</div>
          <div class="track" data-tip="${esc(`${r.name}\n${days(r.days_of_stock)} of stock\n${days(r.lead_time_days)} delivery`)}"><span class="bar ${r.days_of_stock <= r.lead_time_days ? "late" : ""}" style="width:${Math.min(100, r.days_of_stock / span * 100)}%"></span><span class="due" style="left:${Math.min(99, r.lead_time_days / span * 100)}%"></span></div>
          <div><b>${days(r.days_of_stock)}</b></div><div class="say">${stockNote(r)}</div>`).join("")}</div>
        ${runway.length ? "" : "<p>No product is expected to run out in the next 45 days.</p>"}</section>
      <section><h2>Too much stock</h2>${slow.length ? `<p class="soft">Enough for more than 45 days. Consider a promotion and pause orders.</p><table>${slow.map(r => `<tr><td>${prod(r.name, r.id)}<td class="r">${num(r.on_hand)} units<br><span class="soft small">${uah(r.on_hand * r.cost)}</span></tr>`).join("")}</table>` : "<p>No product has more than 45 days of stock.</p>"}</section>`;
    salesChart($("#chart"), d.sales);
  },

  async checkout(main) {
    let list = (await api("products")).filter(p => p.active);
    main.innerHTML = `<div class="head"><div><h1>Checkout</h1><p class="soft">Scan a barcode, or type a name and choose the product.</p></div></div>
      <div class="two"><section><input id="scan" aria-label="Barcode, SKU or name" placeholder="Barcode, SKU or name" autocomplete="off" autofocus><div class="chips">${[{ id: 0, name: "All" }, ...state.meta.categories].map(c => `<button data-cat="${c.id}" aria-pressed="${!c.id}">${esc(c.name)}</button>`).join("")}</div><div class="found"></div></section>
      <section class="bill"><h2>Cart</h2><table class="cart"></table><div class="total"><span>Total</span><span class="price" id="total"></span></div><button class="main" id="sell">Complete sale</button><button id="clear">Clear cart</button></section></div>`;
    let cat = 0;
    const scan = $("#scan"), cart = state.cart, find = id => list.find(p => p.id === id);
    const draw = () => {
      for (const id of [...cart.keys()]) if (!find(id)) cart.delete(id);
      const total = [...cart].reduce((s, [id, q]) => s + find(id).price * q, 0);
      $("#total").textContent = uah(total, 2);
      $("#sell").disabled = $("#clear").disabled = !cart.size;
      $(".cart").innerHTML = [...cart].map(([id, q]) => { const p = find(id); return `<tr><td>${esc(p.name)}<div class="small ${q > p.floor ? "bad" : "soft"}">${q > p.floor ? `Only ${num(p.floor)} on the sales floor` : uah(p.price, 2)}</div><td><input class="qty" type="number" min="0" step="1" value="${q}" data-id="${id}" aria-label="Quantity of ${esc(p.name)}"><td class="r">${uah(p.price * q, 2)}</tr>`; }).join("") || `<tr><td class="soft">The cart is empty.</td></tr>`;
    };
    const search = () => {
      const q = scan.value.trim().toLowerCase();
      const hits = list.filter(p => (q || !cat || p.category_id === cat) && [p.name, p.sku, p.barcode].some(v => v.toLowerCase().includes(q)));
      $(".found").innerHTML = hits.map(p => `<button data-add="${p.id}"><span class="emoji" aria-hidden="true">${emoji(p.name)}</span><span class="name">${esc(p.name)}</span><b>${uah(p.price, 2)}</b><span class="small ${p.floor ? "soft" : "bad"}">${p.floor ? num(p.floor) + " on the floor" : p.warehouse ? "only in warehouse" : "out of stock"}</span></button>`).join("") || `<p class="soft">No product matches “${esc(scan.value || "this category")}”.</p>`;
      return hits;
    };
    const add = id => { cart.set(id, (cart.get(id) || 0) + 1); draw(); scan.value = ""; search(); scan.focus(); };
    $(".chips").onclick = e => { const b = e.target.closest("[data-cat]"); if (!b) return; cat = +b.dataset.cat; scan.value = ""; $$("[data-cat]", main).forEach(x => x.setAttribute("aria-pressed", x === b)); search(); };
    scan.oninput = search;
    scan.onkeydown = e => {
      if (e.key !== "Enter") return;
      const q = scan.value.trim().toLowerCase(), exact = list.find(p => p.barcode === q || p.sku.toLowerCase() === q), hits = search();
      if (!q) return;
      if (exact) add(exact.id); else if (hits.length === 1) add(hits[0].id);
      else { toast(hits.length ? "Several products match. Choose one from the list." : "No product has this barcode or name.", true); scan.select(); }
    };
    $(".found").onclick = e => { const b = e.target.closest("[data-add]"); if (b) add(+b.dataset.add); };
    $(".cart").onchange = e => { const q = Math.floor(+e.target.value), id = +e.target.dataset.id; q > 0 ? cart.set(id, q) : cart.delete(id); draw(); };
    $("#clear").onclick = () => { cart.clear(); draw(); scan.focus(); };
    $("#sell").onclick = async e => {
      await act(e.target, async () => {
        const r = await api("sales", { items: [...cart].map(([product_id, qty]) => ({ product_id, qty })) });
        cart.clear(); toast(`Sale ${r.doc} completed, ${uah(r.total, 2)}`);
      });
      if (!state.user) return;
      await act(null, async () => { list = (await api("products")).filter(p => p.active); });
      if (!main.contains(scan)) return;
      draw(); search(); scan.focus(); badge();
    };
    draw(); search(); scan.focus();
  },

  async products(main) {
    const list = await api("products"), boss = state.user.role !== "salesperson";
    main.innerHTML = `<div class="head"><div><h1>Products</h1><p class="soft">${num(list.filter(p => p.active).length)} on sale</p></div>${boss ? `<div class="row"><button id="cat">Add category</button><button id="sup">Add supplier</button><button class="main" id="add">Add product</button></div>` : ""}</div>
      <section><div class="row"><label>Search<input id="q" placeholder="Name, SKU or barcode"></label><label>Category<select id="c"><option value="0">All categories</option>${options(state.meta.categories)}</select></label><label>Show<select id="s"><option value="">On sale</option><option value="low">At or below minimum</option><option value="off">Archived</option></select></label></div>
      <div class="scroll" style="margin-top:14px"><table><thead><tr><th>SKU<th>Product<th>Category<th class="r">Price${boss ? `<th class="r">Cost` : ""}<th class="r">Sales floor<th class="r">Warehouse<th class="r">Minimum<th class="r">Shelf life<th></tr></thead><tbody></tbody></table></div></section>`;
    const draw = () => {
      const q = $("#q").value.trim().toLowerCase(), c = +$("#c").value, s = $("#s").value;
      const rows = list.filter(p => (s === "off") !== !!p.active && (!c || p.category_id === c) && (s !== "low" || p.floor + p.warehouse <= p.min_stock) && [p.name, p.sku, p.barcode].some(v => v.toLowerCase().includes(q)));
      $("tbody").innerHTML = rows.map(p => `<tr><td>${esc(p.sku)}<td><button class="link" data-label="${p.id}">${pic(p.name)}<span>${esc(p.name)}</span></button><td>${esc(p.category)}<td class="r">${uah(p.price, 2)}${boss ? `<td class="r">${uah(p.cost, 2)}` : ""}<td class="r">${p.floor ? num(p.floor) : pill("0", "red")}<td class="r">${num(p.warehouse)}<td class="r">${num(p.min_stock)}<td class="r">${p.shelf_life_days ? days(p.shelf_life_days) : ""}<td class="r">${boss ? `<button data-forecast="${p.id}">Forecast</button> <button data-edit="${p.id}">Edit</button>` : ""}</tr>`).join("") || `<tr><td colspan="10">No products match these filters.</td></tr>`;
    };
    $("#q").oninput = $("#c").onchange = $("#s").onchange = draw; draw();
    main.onclick = e => {
      const l = e.target.closest("[data-label]"), ed = e.target.closest("[data-edit]");
      if (l) { const p = list.find(x => x.id === +l.dataset.label); dialog(`<h2>${esc(p.name)}</h2><p class="soft">${esc(p.sku)}, ${esc(p.category)}</p><div class="row" style="align-items:center;gap:24px"><div class="label"><span class="emoji" aria-hidden="true">${emoji(p.name)}</span><div class="price">${uah(p.price, 2)}</div></div><div>${barcode(p.barcode) || "Barcode " + esc(p.barcode)}</div></div><p style="margin-top:16px">${num(p.floor)} on the sales floor, ${num(p.warehouse)} in the warehouse.</p>`); }
      if (ed) productForm(list.find(x => x.id === +ed.dataset.edit));
    };
    if (!boss) return;
    $("#add").onclick = () => productForm();
    $("#cat").onclick = () => dialog(`<h2>Add category</h2><div class="grid"><label class="wide">Name<input name="name" required maxlength="80"></label></div>`, { label: "Add category", run: async f => { await api("categories", { name: f.get("name") }); await refresh("Category added"); } });
    $("#sup").onclick = () => dialog(`<h2>Add supplier</h2><div class="grid"><label class="wide">Name<input name="name" required maxlength="80"></label><label class="wide">Email<input name="email" type="email"></label><label>Delivery time, days<input name="lead" type="number" min="1" max="30" value="3" required></label><label>Days between orders<input name="review" type="number" min="1" max="14" value="7" required></label><label class="wide">Delivery is usually off by, days (0 = always on time)<input name="sd" type="number" min="0" max="10" step="0.1" value="0.5" required></label></div>`, { label: "Add supplier", run: async f => { await api("suppliers", { name: f.get("name"), email: f.get("email"), lead_time_days: +f.get("lead"), review_days: +f.get("review"), lead_time_sd: +f.get("sd") }); await refresh("Supplier added"); } });
  },

  async stock(main) {
    const list = (await api("products")).filter(p => p.active);
    main.innerHTML = `<div class="head"><div><h1>Stock operations</h1><p class="soft">Receive, move, write off and count goods. Every change is kept in the journal.</p></div></div>
      <section><form id="op"><div class="row"><label>Operation<select name="type"><option value="receipt">Receipt</option><option value="transfer">Transfer</option><option value="writeoff">Write-off</option><option value="count">Stocktake</option></select></label>
        <label style="flex-grow:2">Barcode, SKU or name<input name="product" list="plist" required autocomplete="off"><datalist id="plist">${list.map(p => `<option value="${esc(p.name)}">${esc(p.sku)} ${esc(p.barcode)}</option>`).join("")}</datalist></label>
        <label><span id="where"></span><select name="location">${options(state.meta.locations)}</select></label><label style="flex-basis:90px"><span id="howmany"></span><input name="qty" type="number" min="0" step="1" required></label><label id="expwrap" style="display:none">Expires on<input name="expires" type="date"></label><label>Note<input name="note" maxlength="200"></label><button class="main">Save</button></div><p class="small soft" id="now" style="margin:8px 0 0"></p></form></section>
      <section><div class="head in"><h2>Journal, last 200 entries</h2><select id="filter" style="width:auto" aria-label="Filter by operation"><option value="">All operations</option>${Object.entries(TYPE).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select></div><div class="scroll"><table><thead><tr><th>Time<th>Operation<th>Product<th class="r">Quantity<th>From<th>To<th>Who<th>Note</tr></thead><tbody></tbody></table></div></section>`;
    const f = $("#op"), pick = () => { const q = f.product.value.trim().toLowerCase(); return q && list.find(p => [p.barcode, p.sku.toLowerCase(), p.name.toLowerCase()].includes(q)); };
    const hint = () => {
      $("#where").textContent = { receipt: "To", transfer: "From", writeoff: "From", count: "Counted in" }[f.type.value];
      $("#howmany").textContent = f.type.value === "count" ? "Counted" : "Quantity"; f.note.required = f.type.value === "writeoff";
      const p = pick(), dated = f.type.value === "receipt" && p && p.shelf_life_days;
      $("#expwrap").style.display = dated ? "" : "none"; if (!dated) f.expires.value = "";
      $("#now").textContent = p ? `${p.name}: ${num(p.floor)} on the sales floor, ${num(p.warehouse)} in the warehouse.${dated ? ` Shelf life ${days(p.shelf_life_days)}: leave the date empty to use today plus ${days(p.shelf_life_days)}.` : ""}` : f.type.value === "writeoff" ? "Write the reason in the note, for example “expired”." : "";
    };
    f.onchange = f.oninput = hint; hint();
    f.product.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); if (pick()) { hint(); f.qty.focus(); } } };
    const journal = async () => {
      const rows = await api("movements?type=" + $("#filter").value);
      $("tbody", main).innerHTML = rows.map(m => `<tr><td style="white-space:nowrap">${day(m.ts)}, ${m.ts.slice(11, 16)}<td>${pill(TYPE[m.type], { receipt: "green", sale: "", transfer: "blue", writeoff: "red", count: "amber" }[m.type])}<td>${esc(m.product)}<td class="r">${num(m.qty)}<td>${esc(m.from_name || "")}<td>${esc(m.to_name || "")}<td>${esc(m.who)}<td>${esc([m.doc, m.note].filter(Boolean).join(", "))}</tr>`).join("") || `<tr><td colspan="8">No entries yet.</td></tr>`;
    };
    $("#filter").onchange = () => act(null, journal);
    f.onsubmit = e => {
      e.preventDefault(); const p = pick(); if (!p) return toast("Choose a product from the list or scan its barcode.", true);
      act($("button", f), async () => {
        const r = await api("movements", { type: f.type.value, product_id: p.id, qty: +f.qty.value, location_id: +f.location.value, note: f.note.value, expires_on: f.expires.value || undefined });
        toast(`${TYPE[f.type.value]} saved: ${p.name}` + (r.difference != null ? `, difference ${r.difference > 0 ? "+" : ""}${r.difference}` : "")); badge(); await pages.stock(main);
      });
    };
    await journal();
  },

  async orders(main) {
    const [{ rows, quality: q }, orders] = await Promise.all([api("recommendations"), api("orders")]);
    const now = rows.filter(r => r.order_in_days === 0), soon = rows.filter(r => r.order_in_days > 0 && r.order_in_days <= 7), groups = Object.values(Object.groupBy ? Object.groupBy(now, r => r.supplier_id) : now.reduce((g, r) => ((g[r.supplier_id] ||= []).push(r), g), {}));
    const open = orders.filter(o => o.status === "ordered"), closed = orders.filter(o => o.status !== "ordered"), today = new Date().toLocaleDateString("sv");
    const orderRow = o => `<tr><td>${o.id}<td>${esc(o.supplier)}<td>${o.items.map(i => `${esc(i.name)} × ${num(i.qty)}`).join("<br>")}<td class="r">${uah(o.total)}`;
    main.innerHTML = `<div class="head"><div><h1>Orders</h1><p class="soft">Quantities come from the demand forecast. Change them if you know better.</p></div></div>
      ${groups.map(g => `<section><div class="head in"><div><h2>${esc(g[0].supplier)}</h2><span class="soft">Delivers in ${days(g[0].lead_time_days)}, ordered every ${g[0].review_days === 1 ? "day" : days(g[0].review_days)}</span></div><button class="main" data-order="${g[0].supplier_id}">Create order</button></div><div class="scroll"><table><tr><th>Product<th>Why<th class="r">Pack<th class="r">Order<th class="r">Cost</tr>${g.map(r => `<tr><td>${prod(r.name, r.id)}<td class="small">${stockNote(r)}<br>${learn(r)}${r.has_forecast ? `Expected sales for ${days(r.lead_time_days + r.review_days)}: ${num(r.demand_cover)}. Order when stock falls to ${num(r.reorder_point)}.${r.shelf_limited ? ` Limited to what can sell within the ${days(r.shelf_life_days)} of shelf life.` : ""}` : `No sales history yet, so only the minimum of ${num(r.min_stock)} is used. You can give an expected daily demand in the product.`}<td class="r">${num(r.pack_size)}<td class="r"><input class="qty" type="number" min="0" step="${r.pack_size}" value="${r.qty}" data-p="${r.id}" data-cost="${r.cost}" data-s="${r.supplier_id}" aria-label="Order quantity of ${esc(r.name)}"><td class="r cost">${uah(r.qty * r.cost)}</tr>`).join("")}</table></div></section>`).join("") || `<section><h2>Nothing to order today</h2><p>Stock and open orders cover the expected demand.</p></section>`}
      <section><h2>On the way</h2><div class="scroll"><table><tr><th>No.<th>Supplier<th>Products<th class="r">Cost<th>Expected<th></tr>${open.map(o => `${orderRow(o)}<td class="${o.expected_on < today ? "bad" : ""}">${o.expected_on === today ? pill("Today", "green") : day(o.expected_on)}${o.expected_on < today ? ", late" : ""}<td class="r"><button data-receive="${o.id}">Receive</button> <button data-csv="${o.id}">CSV</button> <button data-cancel="${o.id}">Cancel</button></tr>`).join("") || `<tr><td colspan="6">No open orders.</td></tr>`}</table></div></section>
      <div class="two"><section><h2>Order within a week</h2><table><tr><th>Product<th class="r">Order in</tr>${soon.map(r => `<tr><td>${prod(r.name, r.id)}<td class="r">${days(r.order_in_days)}</tr>`).join("") || `<tr><td colspan="2">Nothing.</td></tr>`}</table></section>
      <section><h2>Forecast accuracy</h2>${q.error == null ? "<p>Accuracy appears after about three months of sales.</p>" : `<p>Average daily error over the last 14 days: <b>${pct(q.error)}</b>. A plain 28-day average gives ${pct(q.baseline_error)}.</p><p class="small soft">Best model by product: ${Object.entries(q.models).filter(m => m[1]).map(([m, n]) => `${MODEL[m]} ${n}`).join(", ")}.</p>`}</section></div>
      ${closed.length ? `<section><h2>Closed orders</h2><div class="scroll"><table><tr><th>No.<th>Supplier<th>Products<th class="r">Cost<th>Status</tr>${closed.map(o => `${orderRow(o)}<td>${pill(o.status === "received" ? "Received" : "Cancelled", o.status === "received" ? "green" : "")} ${day(o.closed_at)}</tr>`).join("")}</table></div></section>` : ""}`;
    main.oninput = e => { if (e.target.dataset.p) $(".cost", e.target.closest("tr")).textContent = uah(e.target.value * e.target.dataset.cost); };
    const done = async text => { toast(text); badge(); await pages.orders(main); };
    main.onclick = e => {
      const b = e.target.closest("button"), d = b?.dataset; if (!d) return;
      if (d.order) act(b, async () => {
        const items = $$(`[data-s="${d.order}"]`, main).map(i => ({ product_id: +i.dataset.p, qty: Math.floor(+i.value) })).filter(i => i.qty > 0);
        if (!items.length) throw new Error("Enter a quantity for at least one product.");
        const r = await api("orders", { supplier_id: +d.order, items }); await done(`Order ${r.id} created`);
      });
      if (d.receive) act(b, async () => { await api(`orders/${d.receive}/receive`, {}); await done(`Order ${d.receive} received into the warehouse`); });
      if (d.cancel) dialog(`<h2>Cancel order ${d.cancel}?</h2><p>Its products will return to the recommendations. Tell the supplier yourself.</p>`, { label: "Cancel order", run: async () => { await api(`orders/${d.cancel}/cancel`, {}); await done(`Order ${d.cancel} cancelled`); } });
      if (d.csv) { const o = orders.find(x => x.id === +d.csv); csv(`order-${o.id}.csv`, ["SKU", "Barcode", "Product", "Quantity", "Unit cost"], o.items.map(i => [i.sku, i.barcode, i.name, i.qty, i.unit_cost])); }
    };
  },

  async reports(main, period = 90) {
    const [sales, abc, turn] = await Promise.all(["sales", "abc", "turnover"].map(r => api(`reports/${r}?days=${period}`)));
    const acc = await api("reports/forecast");
    const accRow = (name, g) => `<tr><td>${name}<td class="r">${num(g.products)}<td class="r">${pct(g.models.average)}<td class="r">${pct(g.models.weekday)}<td class="r">${pct(g.models.poisson)}<td class="r"><b>${pct(g.selected)}</b></tr>`;
    const sum = k => sales.reduce((s, r) => s + r[k], 0), max = Math.max(1, ...abc.map(r => r.revenue)), top = Math.max(.1, ...turn.rows.map(r => r.turnover || 0));
    const groups = ["A", "B", "C"].map(c => { const g = abc.filter(r => r.cls === c); return { c, n: g.length, share: g.reduce((s, r) => s + r.share, 0) }; });
    const tRow = r => `<tr><td>${esc(r.category)}<td style="width:26%">${r === turn.total ? "" : `<span class="mini" style="width:${(r.turnover || 0) / top * 100}%"></span>`}<td class="r">${r.turnover == null ? "n/a" : num(r.turnover, 1)}<td class="r">${r.days_of_stock == null ? "n/a" : num(r.days_of_stock, 1)}<td class="r">${uah(r.avg_stock)}</tr>`;
    main.innerHTML = `<div class="head"><div><h1>Reports</h1><p class="soft">${day(sales[0].day)} to ${day(sales.at(-1).day)}. Today is not included.</p></div><div class="row"><select id="period" style="width:auto" aria-label="Period">${[30, 90, 180, 365].map(d => `<option value="${d}" ${d === period ? "selected" : ""}>Last ${d} days</option>`).join("")}</select><button id="print">Print</button></div></div>
      <section class="figures"><div><div class="num">${uah(sum("revenue"))}</div><span class="soft">revenue</span></div><div><div class="num">${uah(sum("profit"))}</div><span class="soft">gross profit, ${pct(sum("revenue") ? sum("profit") / sum("revenue") : null)} of revenue</span></div><div><div class="num">${num(sum("units"))}</div><span class="soft">units sold</span></div></section>
      <section><h2>Revenue by day</h2><div id="chart"></div></section>
      <section><h2>Forecast accuracy</h2>${acc.all.products ? `<p class="soft">Error on the latest 14 days, which no model saw while it was being chosen. Error = total |actual − forecast| / total actual, lower is better. The last column is what the system uses: the best model for each product, chosen on earlier weeks.</p><div class="scroll"><table><tr><th>Products<th class="r">Count<th class="r">28-day average<th class="r">Weekday profile<th class="r">Poisson regression<th class="r">Chosen per product</tr>${accRow("All products", acc.all)}${Object.entries(acc.by_class).map(([k, g]) => accRow(`Class ${k}`, g)).join("")}</table></div><p class="small soft">Products still learning: ${num(acc.learning.new)} new, ${num(acc.learning.learning)} with too little history for a backtest.</p>` : "<p>Accuracy appears after about three months of sales.</p>"}</section>
      <section><h2>Stock turnover by category</h2><p class="soft">How many times the average stock was sold in the period, at cost.</p><div class="scroll"><table><tr><th>Category<th><th class="r">Turnover<th class="r">Days to sell<th class="r">Average stock</tr>${turn.rows.map(tRow).join("")}${tRow(turn.total)}</table></div></section>
      <section><div class="head in"><div><h2>ABC analysis by revenue</h2><span class="soft">${groups.map(g => `${g.c}: ${num(g.n)} ${g.n === 1 ? "product" : "products"}, ${pct(g.share)} of revenue`).join(". ")}.</span></div><button id="csv">Download CSV</button></div><div class="scroll"><table><tr><th>Class<th>Product<th>Category<th class="r">Units<th class="r">Revenue<th><th class="r">Cumulative<th class="r">Profit</tr>${abc.map(r => `<tr><td><span class="cls ${r.cls}">${r.cls}</span><td>${prod(r.name)}<td>${esc(r.category)}<td class="r">${num(r.units)}<td class="r">${uah(r.revenue)}<td style="width:20%"><span class="mini" style="width:${r.revenue / max * 100}%"></span><td class="r">${pct(r.cumulative)}<td class="r">${uah(r.profit)}</tr>`).join("")}</table></div></section>`;
    salesChart($("#chart"), sales);
    $("#period").onchange = e => act(null, () => pages.reports(main, +e.target.value));
    $("#print").onclick = () => print();
    $("#csv").onclick = () => csv(`abc-${period}-days.csv`, ["Class", "SKU", "Product", "Category", "Units", "Revenue", "Cumulative share", "Profit"], abc.map(r => [r.cls, r.sku, r.name, r.category, r.units, r.revenue, r.cumulative, r.profit]));
  },

  async alerts(main) {
    const list = await api("alerts"), boss = state.user.role !== "salesperson";
    const G = { out: ["Out of stock", "Nothing left on the sales floor or in the warehouse."], low: ["At or below the minimum", "Total stock has reached the minimum set for the product."], refill: ["Empty shelf", "The warehouse has this product. Move some to the sales floor."], expired: ["Expired goods", "They cannot be sold. A manager writes them off on the Expiry page."], expiring: ["Will not sell in time", "The forecast says these units will still be on the shelf after their expiry date."] };
    main.innerHTML = `<div class="head"><div><h1>Notifications</h1><p class="soft">They close by themselves when the stock is back.</p></div></div>` + (Object.entries(G).map(([k, [title, text]]) => {
      const g = list.filter(a => a.kind === k);
      if (g.length && (k === "expired" || k === "expiring")) return `<section><h2>${title} ${pill(g.length, k === "expired" ? "red" : "amber")}</h2><p class="soft">${text}</p><table><tr><th>Product<th class="r">Units<th class="r">${k === "expired" ? "Expired" : "Expires"}</tr>${g.map(a => `<tr><td>${prod(a.name, boss && a.product_id)}<td class="r">${num(a.qty)}<td class="r">${day(a.expires_on)}</tr>`).join("")}</table></section>`;
      return g.length ? `<section><h2>${title} ${pill(g.length, { out: "red", low: "amber", refill: "blue" }[k])}</h2><p class="soft">${text}</p><table><tr><th>Product<th class="r">In stock<th class="r">Minimum<th class="r">Since</tr>${g.map(a => `<tr><td>${prod(a.name, boss && a.product_id)}<td class="r">${num(a.on_hand)}<td class="r">${num(a.min_stock)}<td class="r">${day(a.created_at)}, ${a.created_at.slice(11, 16)}</tr>`).join("")}</table></section>` : "";
    }).join("") || "<section>All products are above their minimum.</section>");
  },

  async expiry(main) {
    const list = await api("expiry"), risk = list.reduce((t, p) => t + p.risk_value, 0);
    const state_ = p => p.status === "expired" ? pill("Expired goods", "red") : p.status === "risk" ? pill(`${num(p.risk_qty)} units will not sell in time`, "amber") : pill("On track", "green");
    main.innerHTML = `<div class="head"><div><h1>Expiry</h1><p class="soft">Goods with a shelf life are kept in batches. The batch that expires first sells first, and expired goods are never sold. “Will not sell in time” comes from the demand forecast.</p></div></div>
      ${list.length ? `<section class="figures"><div><div class="num">${uah(risk)}</div><span class="soft">at cost, expired or expected to expire unsold</span></div><div><div class="num">${num(list.filter(p => p.status !== "ok").length)}</div><span class="soft">products need attention</span></div></section>` : ""}
      ${list.map(p => `<section><div class="head in"><div><h2>${prod(p.name, p.product_id)}</h2>${state_(p)} <span class="soft small">shelf life ${days(p.shelf_life_days)}, ${num(p.units)} units in stock</span></div>${p.expired_qty ? `<button class="main" data-writeoff="${p.product_id}">Write off ${num(p.expired_qty)} expired</button>` : ""}</div>
        <table><tr><th>Where<th class="r">Units<th>Expires<th></tr>${p.batches.map(b => `<tr><td>${esc(b.location)}<td class="r">${num(b.qty)}<td>${day(b.expires_on)}<td>${b.expired ? pill("Expired", "red") : b.days_left <= 1 ? pill(b.days_left ? "Tomorrow" : "Today", "amber") : days(b.days_left)}</tr>`).join("")}</table></section>`).join("") || `<section><h2>No batches yet</h2><p>Give a product a shelf life (Products, Edit) and its stock is tracked by expiry date from then on.</p></section>`}`;
    main.onclick = e => {
      const b = e.target.closest("[data-writeoff]"); if (!b) return;
      act(b, async () => { const r = await api("expiry/writeoff", { product_id: +b.dataset.writeoff }); toast(`${num(r.written_off)} expired units written off`); badge(); await pages.expiry(main); });
    };
  },

  async import(main) {
    const TEMPLATE = {
      products: [["sku", "name", "cost", "price", "barcode", "category", "supplier", "min_stock", "pack_size", "shelf_life_days", "daily_estimate", "stock_warehouse", "stock_floor"], ["MILK-1", "Milk 2.5%, 900 ml", "34", "46", "", "Dairy", "Dairy Dale", "20", "12", "7", "10", "60", "24"]],
      sales: [["date", "sku", "qty", "price"], ["2026-11-01", "MILK-1", "12", ""]],
    };
    const NUM = { products: ["cost", "price", "min_stock", "pack_size", "shelf_life_days", "daily_estimate", "stock_warehouse", "stock_floor"], sales: ["qty", "price"] };
    const box = (kind, title, text) => `<section><h2>${title}</h2><p class="soft">${text}</p><div class="row" style="align-items:center"><button data-t="${kind}">Download template</button><input type="file" accept=".csv,text/csv" data-f="${kind}" aria-label="${title}, CSV file"><button class="main" data-go="${kind}" disabled>Import</button></div><p class="small soft" data-m="${kind}"></p></section>`;
    main.innerHTML = `<div class="head"><div><h1>Import</h1><p class="soft">Bring a store's own data in from CSV files (Excel: Save as CSV). Import products first, then sales history. If anything in a file is wrong, nothing is imported and the message names the row.</p></div></div>
      ${box("products", "1. Products and opening stock", "Required columns: sku, name, cost, price. Optional: barcode (made up if empty), category, supplier, min_stock, pack_size, shelf_life_days, daily_estimate (expected sales per day for a new product), stock_warehouse, stock_floor. A known SKU is updated; a new one is created together with its category and supplier, and its opening stock is booked as a receipt.")}
      ${box("sales", "2. Sales history", "Required columns: date (YYYY-MM-DD), sku or barcode, qty. Optional: price. One row per product per day is best. This is history for the forecast: it does not change today's stock. Importing the same product and day again replaces the earlier import. Days without stock cannot be told apart, so they count as normal days. Three months or more give the full forecast.")}`;
    const data = {};
    main.onchange = async e => {
      const kind = e.target.dataset.f; if (!kind) return;
      const file = e.target.files[0], note = $(`[data-m="${kind}"]`, main), go = $(`[data-go="${kind}"]`, main);
      data[kind] = null; go.disabled = true; if (!file) return note.textContent = "";
      try {
        let rows = typed(parseCsv(await file.text()), NUM[kind]);
        if (kind === "sales") rows = rows.map(({ date, ...r }) => ({ ...r, day: isoDate(date || "") }));
        if (!rows.length) throw new Error("The file has no rows.");
        data[kind] = rows; go.disabled = false; note.textContent = `${num(rows.length)} rows read from ${file.name}. Press Import to save them.`;
      } catch (err) { note.textContent = err.message; }
    };
    main.onclick = e => {
      const b = e.target.closest("button"), d = b?.dataset; if (!d) return;
      if (d.t) csv(`${d.t}-template.csv`, TEMPLATE[d.t][0], [TEMPLATE[d.t][1]]);
      if (d.go) act(b, async () => {
        const r = await api("import/" + d.go, { rows: data[d.go] }); data[d.go] = null; b.disabled = true;
        $(`[data-m="${d.go}"]`, main).textContent = d.go === "products" ? `Done: ${num(r.created)} products created, ${num(r.updated)} updated.` : `Done: ${num(r.imported)} sales imported.`;
        state.meta = await api("meta"); badge(); toast("Import finished");
      });
    };
  },

  async users(main) {
    const list = await api("users");
    const form = u => dialog(`<h2>${u ? "Edit " + esc(u.username) : "Add user"}</h2><div class="grid">${u ? "" : `<label>Username<input name="username" required pattern="[a-z0-9._\\-]{3,40}" title="3 to 40 lowercase letters, digits, dots or dashes"></label>`}<label>Name<input name="full_name" required maxlength="80" value="${esc(u?.full_name)}"></label><label>Role<select name="role">${Object.entries(ROLE).reverse().map(([k, v]) => `<option value="${k}" ${u?.role === k ? "selected" : ""}>${v}</option>`).join("")}</select></label><label>${u ? "New password (leave empty to keep)" : "Password, 8 characters or more"}<input name="password" type="password" minlength="8" autocomplete="new-password" ${u ? "" : "required"}></label>${u ? `<label class="wide"><input type="checkbox" name="active" ${u.active ? "checked" : ""}>Can sign in</label>` : ""}</div>`,
      { label: u ? "Save changes" : "Add user", run: async f => { const b = Object.fromEntries(f); if (u) { b.active = f.has("active"); await api("users/" + u.id, b, "PUT"); } else await api("users", b); await refresh(u ? "Changes saved" : "User added"); } });
    main.innerHTML = `<div class="head"><div><h1>Users</h1><p class="soft">Salespeople sell and see stock. Managers also run stock, orders and reports. Administrators also manage users.</p></div><button class="main" id="add">Add user</button></div><section class="scroll"><table><tr><th>Username<th>Name<th>Role<th>Access<th></tr>${list.map(u => `<tr><td>${esc(u.username)}<td>${esc(u.full_name)}<td>${ROLE[u.role]}<td>${u.active ? pill("Can sign in", "green") : pill("Blocked", "red")}<td class="r"><button data-u="${u.id}">Edit</button></tr>`).join("")}</table></section>`;
    $("#add").onclick = () => form();
    main.onclick = e => { const b = e.target.closest("[data-u]"); if (b) form(list.find(u => u.id === +b.dataset.u)); };
  },
};

function productForm(p) {
  const v = k => esc(p?.[k]);
  dialog(`<h2>${p ? "Edit product" : "Add product"}</h2><div class="grid"><label class="wide">Name<input name="name" required maxlength="120" value="${v("name")}"></label><label>SKU<input name="sku" required maxlength="40" value="${v("sku")}"></label><label>Barcode, 8 to 14 digits<input name="barcode" required pattern="[0-9]{8,14}" value="${v("barcode")}"></label><label>Category<select name="category_id">${options(state.meta.categories, p?.category_id)}</select></label><label>Supplier<select name="supplier_id">${options(state.meta.suppliers, p?.supplier_id)}</select></label><label>Cost, ₴<input name="cost" type="number" min="0" step="0.01" required value="${v("cost")}"></label><label>Price, ₴<input name="price" type="number" min="0" step="0.01" required value="${v("price")}"></label><label>Minimum stock<input name="min_stock" type="number" min="0" required value="${p ? p.min_stock : 10}"></label><label>Units in a supplier pack<input name="pack_size" type="number" min="1" required value="${p ? p.pack_size : 1}"></label><label>Shelf life, days (0 = does not expire)<input name="shelf_life_days" type="number" min="0" required value="${p ? p.shelf_life_days : 0}"></label><label>Expected sales per day, for a new product (optional)<input name="daily_estimate" type="number" min="0" step="0.1" value="${p ? p.daily_estimate : 0}"></label><label class="wide"><input type="checkbox" name="active" ${!p || p.active ? "checked" : ""}>On sale (clear to archive)</label></div>`,
    { label: p ? "Save changes" : "Add product", run: async f => {
      const b = Object.fromEntries(f); b.active = f.has("active");
      for (const k of ["category_id", "supplier_id", "cost", "price", "min_stock", "pack_size", "shelf_life_days", "daily_estimate"]) b[k] = +b[k] || 0;
      await api(p ? "products/" + p.id : "products", b, p ? "PUT" : "POST"); await refresh(p ? "Changes saved" : "Product added");
    } });
}
async function showForecast(id) {
  const [{ rows }, { forecast: f }] = await Promise.all([api("recommendations"), api("forecast/" + id)]), r = rows.find(x => x.id === id);
  if (!r) throw new Error("This product is archived.");
  const d = dialog(`<h2>${emoji(r.name)} ${esc(r.name)}</h2><p>${stockNote(r)} ${r.order_in_days === 0 ? `Order <b>${num(r.qty)}</b> today.` : r.order_in_days ? `Next order in ${days(r.order_in_days)}.` : "No order needed in the next 45 days."}</p>${r.status !== "ready" ? `<p>${learn(r)}${r.status === "new" ? `Only ${days(r.usable_days)} of sales so far, so the forecast is cautious: the safety stock is 50% larger${r.daily_estimate ? ` and your estimate of ${num(r.daily_estimate, 1)} a day is blended with the real sales` : ". Give an expected daily demand in the product to help it"}.` : `${days(r.usable_days)} of sales is not enough to test the models yet, so the safety stock is 25% larger until it is.`}</p>` : ""}${f ? `<div class="legend"><span><i class="key" style="width:18px;border-top:2px solid var(--green)"></i>units sold</span><span><i class="key" style="width:18px;border-top:2px dashed var(--violet)"></i>forecast, with 80% range</span></div><div id="fc"></div>
    <p class="small soft" style="margin-top:8px">Model: ${MODEL[f.model]}.${f.error == null ? "" : ` Daily error on the last 14 days: ${pct(f.error)}, against ${pct(f.baseline_error)} for a plain average.`} Gaps in the solid line are days without stock or sales; the forecast skips them.</p>
    <table><tr><td>Expected sales during delivery (${days(r.lead_time_days)})<td class="r">${num(r.demand_lead, 1)}</tr><tr><td>Safety stock for ${pct(r.service_level)} availability (class ${r.abc})${r.lead_time_sd ? `, delivery off by ±${num(r.lead_time_sd, 1)} days` : ""}<td class="r">${num(r.safety_stock)}</tr>${r.shelf_life_days ? `<tr><td>Shelf life${r.shelf_limited ? ", the order is limited to what sells in time" : ""}<td class="r">${days(r.shelf_life_days)}</tr>` : ""}<tr><td>Order when stock plus deliveries falls to<td class="r">${num(r.reorder_point)}</tr></table>` : "<p>The forecast appears after the first full day of sales.</p>"}`);
  if (f) lineChart($("#fc", d), [...f.history.map(h => ({ day: h.day, a: h.usable ? h.qty : null, tip: `${day(h.day)}\n${h.usable ? h.qty + " sold" : "No stock or store closed"}` })), ...f.forecast.map(h => ({ day: h.day, b: h.qty, low: h.low, high: h.high, tip: `${day(h.day)}\nForecast ${num(h.qty, 1)}\nRange ${num(h.low)} to ${num(h.high)}` }))], { label: "Units sold and forecast" });
}

/* ---------- shell ---------- */
const MENU = [["today", "Today", 1], ["checkout", "Checkout", 0], ["products", "Products", 0], ["stock", "Stock operations", 1], ["expiry", "Expiry", 1], ["orders", "Orders", 1], ["reports", "Reports", 1], ["import", "Import", 1], ["alerts", "Notifications", 0], ["users", "Users", 2]];
const ICONS = {
  today: '<path d="M4 11l8-7 8 7v8a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z"/>', checkout: '<path d="M3 4h2l2.4 11h10.2L20 7H6"/><circle cx="9" cy="19.5" r="1.3"/><circle cx="16.500" cy="19.500" r="1.300"/>',
  products: '<path d="M12 3l8 4.500v9L12 21l-8-4.500v-9z"/><path d="M4 7.500l8 4.500 8-4.500M12 12v9"/>', stock: '<path d="M4 8h14l-3.500-3.500M20 16H6l3.500 3.500"/>',
  orders: '<path d="M3 6h11v10H3zM14 10h4l3 3v3h-7z"/><circle cx="7.500" cy="18" r="1.800"/><circle cx="17.500" cy="18" r="1.800"/>', reports: '<path d="M5 20v-7M12 20V4M19 20v-11"/>',
  expiry: '<circle cx="12" cy="13.500" r="7.500"/><path d="M12 9.500v4l2.500 1.500M9.500 3h5"/>', import: '<path d="M12 3v12M7 10.500l5 5 5-5M4 20h16"/>',
  alerts: '<path d="M6 10a6 6 0 0 1 12 0c0 5 2 6 2 7H4c0-1 2-2 2-7zM10 20.500h4"/>', users: '<circle cx="12" cy="8" r="4"/><path d="M4.500 20.500c1-4 4-5.500 7.500-5.500s6.500 1.500 7.500 5.500"/>' };
const setTheme = t => { document.documentElement.dataset.theme = t; try { localStorage.setItem("theme", t); } catch { /* private mode */ } };
const level = () => ({ salesperson: 0, manager: 1, admin: 2 })[state.user.role];
async function badge() { try { const n = (await api("alerts")).length, el = $("nav .count"); if (el) { el.textContent = n; el.hidden = !n; el.style.display = n ? "" : "none"; } } catch { /* the next page load shows the error */ } }
async function refresh(text) { state.meta = await api("meta"); if (text) toast(text); await route(); }
async function route() {
  if (!state.user) return;
  const allowed = MENU.filter(m => m[2] <= level()), id = location.hash.slice(1), page = allowed.find(m => m[0] === id) || allowed[0];
  $("#app").innerHTML = `<div class="shell"><nav aria-label="Main">${BRAND}${allowed.map(([k, t]) => `<a href="#${k}" ${k === page[0] ? `class="on" aria-current="page"` : ""}>${icon(ICONS[k])}${t}${k === "alerts" ? `<span class="count" style="display:none"></span>` : ""}</a>`).join("")}<div class="who"><span class="avatar" aria-hidden="true">${esc(state.user.full_name.split(/\s+/).map(w => w[0]).join("").slice(0, 2).toUpperCase())}</span><div><b>${esc(state.user.full_name)}</b><br><span class="soft">${ROLE[state.user.role]}</span></div><div class="row"><button id="theme"></button><button id="out">Sign out</button></div></div></nav><main><p class="soft">Loading…</p></main></div>`;
  const theme = $("#theme"), dark = () => document.documentElement.dataset.theme === "dark", name = () => theme.textContent = dark() ? "Light theme" : "Dark theme";
  name(); theme.onclick = () => { setTheme(dark() ? "light" : "dark"); name(); };
  $("#out").onclick = () => act(null, async () => { await api("logout", {}); state.user = null; state.cart.clear(); showLogin(); });
  hideTip(); badge();
  const main = $("main");
  try { await pages[page[0]](main); } catch (e) { if (state.user) main.innerHTML = `<section><h2>This page did not load</h2><p>${esc(e.message)}</p><button onclick="route()">Try again</button></section>`; }
}
function showLogin() {
  if ($("#dialog").open) $("#dialog").close();
  $("#app").innerHTML = `<div class="login"><div class="shelf" aria-hidden="true">${[..."🥛🥐🍎🧀🍋☕🍞🥚🍫🍅🧃🍌🥖🥔🍦🧺"].map(e => `<span>${e}</span>`).join("")}</div><form>${BRAND}<label>Username<input name="username" required autofocus autocomplete="username"></label><label>Password<input name="password" type="password" required autocomplete="current-password"></label><button class="main">Sign in</button><p class="error" role="alert"></p></form></div>`;
  $(".login form").onsubmit = async e => {
    e.preventDefault(); const b = $("button", e.target); b.disabled = true;
    try { await api("login", Object.fromEntries(new FormData(e.target))); await start(); } catch (err) { $(".error").textContent = err.message; b.disabled = false; }
  };
}
function showSetup() {
  $("#app").innerHTML = `<div class="login"><div class="shelf" aria-hidden="true">${[..."🥛🥐🍎🧀🍋☕🍞🥚🍫🍅🧃🍌🥖🥔🍦🧺"].map(e => `<span>${e}</span>`).join("")}</div><form>${BRAND}<p><b>Welcome.</b> How do you want to start?</p>
    <label><input type="radio" name="mode" value="empty" checked>My own store. It starts empty: add products or import CSV files.</label>
    <label><input type="radio" name="mode" value="demo">The demo store, with 15 months of simulated sales.</label>
    <div id="admin"><label>Username<input name="username" required pattern="[a-z0-9._\\-]{3,40}" value="admin" autocomplete="username"></label><label>Your name<input name="full_name" required maxlength="80" value="Administrator"></label><label>Password, 8 characters or more<input name="password" type="password" required minlength="8" autocomplete="new-password"></label></div>
    <button class="main">Start</button><p class="error" role="alert"></p></form></div>`;
  const form = $(".login form"), admin = $("#admin");
  form.onchange = () => { const demo = form.mode.value === "demo"; admin.style.display = demo ? "none" : ""; $$("input", admin).forEach(i => i.disabled = demo); };
  form.onsubmit = async e => {
    e.preventDefault(); const b = $("button", form), demo = form.mode.value === "demo"; b.disabled = true; b.textContent = demo ? "Creating the demo store, about 15 seconds…" : "Setting up…";
    try {
      const body = Object.fromEntries(new FormData(form)); await api("setup", body);
      if (demo) { showLogin(); toast("Demo accounts: admin / admin123, manager / manager123, sales / sales123"); }
      else { await api("login", { username: body.username, password: body.password }); await start(); }
    } catch (err) { $(".error").textContent = err.message; b.disabled = false; b.textContent = "Start"; }
  };
}
async function start() {
  if ((await api("setup")).needed) return showSetup();
  state.user = await api("me"); state.meta = await api("meta"); await route();
}
document.addEventListener("click", e => { const b = e.target.closest("[data-forecast]"); if (b) act(b, () => showForecast(+b.dataset.forecast)); });
document.addEventListener("pointermove", e => { const t = e.target.closest?.("[data-tip]"); if (t) showTip(e, t.dataset.tip); else if (!e.target.closest?.("svg")) hideTip(); });
addEventListener("hashchange", route);
let saved = null;
try { saved = localStorage.getItem("theme"); } catch { /* private mode */ }
document.documentElement.dataset.theme = saved || "light";
start().catch(showLogin);
