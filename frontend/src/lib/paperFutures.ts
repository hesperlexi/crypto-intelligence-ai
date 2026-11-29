// FUTURES PAPER TRADING (manual, virtual USDT-margined perpetuals) stored in Firestore.
// Virtual money only; nothing is ever sent to an exchange.
//
// Isolated margin per position. Liquidation, stop-loss and take-profit are checked against every closed
// 15-minute candle since the last check (so they also trigger while the app was closed) and against the live
// price while it is open. When one candle touches both the stop and the target, the stop counts first.
// Funding is charged every 8 hours (00:00, 08:00, 16:00 UTC) at Binance's current rate for the coin.
import { collection, doc, getDoc, onSnapshot, query, runTransaction, setDoc, where } from "firebase/firestore";
import { derivatives, fklines as klines, futuresPrices, tickers } from "./binance";
import { futuresLast } from "./stream";
import { db } from "./firebase";
import { latestPrices } from "./live";
import { visibleInterval } from "./visibleInterval";
import { isAdmin, myUid } from "./session";
import { byNewest } from "./format";
import { depositedOf, newPaperFields, PAPER_START, paperTopUp, pace, PAPER_WRITES_PER_DAY, PAPER_WRITES_RESERVE } from "./writeShapes";

const ACC_REF = () => doc(db, "paper", `${myUid()}_futures`);   // one account per user
/** Every write of the account carries the day's write counter (writeShapes.pace, v3.7). */
function put(tx: any, acc: any, patch: Record<string, any>, housekeeping = false) {
  const p = pace(acc);
  if (housekeeping && p.w_n > PAPER_WRITES_PER_DAY - PAPER_WRITES_RESERVE) return;      // skipped: nothing is lost, it is retried later
  if (p.w_n > PAPER_WRITES_PER_DAY) throw new Error("This practice account has reached today's activity limit. It opens again at 04:00 Dubai time (midnight UTC).");
  tx.update(ACC_REF(), { ...patch, ...p });
}
/** A trade record is saved together with a counted account write (the rules will require it). */
async function saveTrade(coll: string, trade: Record<string, any>) {
  const ref = doc(collection(db, coll));
  await runTransaction(db, async (tx) => {
    const acc: any = (await tx.get(ACC_REF())).data();
    put(tx, acc, {});
    tx.set(ref, trade);
  });
}
let migrated = false;
/** Accounts made before member accounts existed (paper/futures) move to the owner's own document once. */
async function adoptLegacy() {
  if (migrated || !isAdmin()) return;
  migrated = true;
  try {
    if ((await getDoc(ACC_REF())).exists()) return;
    const old = await getDoc(doc(db, "paper", "futures"));
    if (old.exists()) await setDoc(ACC_REF(), old.data()!);
  } catch { /* ignore */ }
}
const TRADES = "paper_futures_trades";
export const FEE = 0.0005;             // 0.05% taker
export const MMR = 0.01;               // maintenance margin for a coin not in MMR_TIERS (v2.13; was a flat 0.5%)
/** v2.13: approximate Binance tier-1 maintenance rates (same table as backend engine/futures.py MAINTENANCE_TIERS). */
export const MMR_TIERS: Record<string, number> = {
  BTC: 0.004, ETH: 0.004, BNB: 0.005, SOL: 0.005, XRP: 0.005, LTC: 0.005, ADA: 0.005, LINK: 0.005, DOT: 0.005,
  AVAX: 0.01, AAVE: 0.01, TRX: 0.01, BCH: 0.01, ATOM: 0.01, NEAR: 0.01, TON: 0.01, GRAM: 0.01,
  DOGE: 0.02, SHIB: 0.02, PEPE: 0.02, "1000PEPE": 0.02, "1000SHIB": 0.02, WIF: 0.02, BONK: 0.02, "1000BONK": 0.02,
  FLOKI: 0.02, "1000FLOKI": 0.02, TRUMP: 0.025, PAXG: 0.02, XAUT: 0.02, GOLD: 0.02, MSTR: 0.025, ANTHROPIC: 0.025, XAG: 0.02,
};
export const mmrOf = (symbol?: string) => (symbol ? MMR_TIERS[symbol.toUpperCase().split("/")[0].replace("USDT", "")] ?? MMR : MMR);
const ADVERSE = (2 + 0.5) / 1e4;       // slippage + half spread
const SLIP = 2 / 1e4;
const STEP = 900_000;
const FUNDING_MS = 8 * 3_600_000;
export const MAX_LEV = 50;

/** Isolated-margin liquidation price with the coin's maintenance rate and the fee of closing there (v2.13). */
export const liqPrice = (entry: number, side: number, lev: number, symbol?: string) => {
  const m = mmrOf(symbol), L = Math.max(1, lev);
  return side > 0 ? Math.max(0, (entry * (1 - 1 / L)) / (1 - m - FEE)) : (entry * (1 + 1 / L)) / (1 + m + FEE);
};

const keyOf = (s: string) => s.replace("/", "");
/** Position key: one position per coin in one-way mode, one per coin AND side in hedge mode. */
export const posKey = (symbol: string, side: number, hedge: boolean) => (hedge ? `${keyOf(symbol)}_${side > 0 ? "LONG" : "SHORT"}` : keyOf(symbol));
export type PositionMode = "oneway" | "hedge";

/** Futures prices from REST, refreshed on every settle; the trading screen's stream is fresher still. */
const futPx: Record<string, { px: number; ts: number }> = {};
/** Best current futures price: live stream (< 15 s old), then the futures REST price (< 60 s), then spot. */
function fpx(symbol: string): number | undefined {
  const now = Date.now();
  const a = futuresLast[symbol], b = futPx[symbol];
  if (a && now - a.ts < 15_000) return a.px;
  if (b && now - b.ts < 60_000) return b.px;
  return latestPrices[symbol];
}
async function refreshFutures(symbols: string[]) {
  const p = await futuresPrices([...new Set(symbols)]);
  const now = Date.now();
  for (const [k, v] of Object.entries(p)) futPx[k] = { px: v, ts: now };
}

async function price(symbol: string): Promise<number> {
  if (!(futuresLast[symbol] && Date.now() - futuresLast[symbol].ts < 15_000)) await refreshFutures([symbol]);
  const f = fpx(symbol);
  if (f) return f;
  const t = await tickers([symbol]);
  if (!t[symbol]?.last) throw new Error(`no market price available for ${symbol}`);
  latestPrices[symbol] = t[symbol].last;
  return t[symbol].last;
}

/** A fresh futures practice account with $1,000 virtual USDT (v2.14). */
export async function reset(startingBalance = PAPER_START) {
  if (!(startingBalance > 0)) throw new Error("starting balance must be positive");
  const acc = { id: Math.random().toString(36).slice(2, 12), ...newPaperFields(startingBalance), wallet: startingBalance, created_at: Date.now(),
    positions: {}, position_mode: "oneway", totals: { realized: 0, fees: 0, funding: 0, count: 0, wins: 0, liquidations: 0 } };
  let before: any;
  try { before = (await getDoc(ACC_REF())).data(); } catch { before = undefined; }
  await setDoc(ACC_REF(), { ...acc, ...pace(before) });     // a reset never restarts the day's write count
  return acc;
}

/** "Add funds": adds virtual USDT to the wallet and records it as a deposit (P&L stays equity − deposited). */
export async function addFunds(amount: number) {
  await adoptLegacy();
  if (!(await getDoc(ACC_REF())).exists()) await reset();
  await runTransaction(db, async (tx) => {
    const acc: any = (await tx.get(ACC_REF())).data();
    put(tx, acc, paperTopUp(acc, amount, "futures", Date.now()));
  });
}

async function log(trade: any) {
  await saveTrade(TRADES, { ...trade, uid: myUid(), created_at: trade.created_at ?? Date.now(), mode: "PAPER FUTURES" });
}

/** Testing period (v2.4): at most this many open practice trades (positions + waiting limit orders) at a time. */
export const MAX_OPEN_TRADES = 5;
function checkTradeLimit(acc: any, symbol: string, side: number) {
  const pos = Object.values<any>(acc.positions ?? {});
  if (pos.some((p) => p.symbol === symbol && p.side === side)) return;          // adding to a trade you already hold
  const n = pos.length + Object.keys(acc.orders ?? {}).length;
  if (n >= MAX_OPEN_TRADES) throw new Error(`during the testing period you can hold up to ${MAX_OPEN_TRADES} open trades and orders; close one first`);
}

export interface OpenOrder { symbol: string; side: 1 | -1; margin: number; leverage: number; stop?: number | null; take?: number | null }

/** One-way: a coin holds either a long or a short. Hedge: a long and a short can be open on the same coin at once. */
export async function setMode(mode: PositionMode) {
  await adoptLegacy();
  if (!(await getDoc(ACC_REF())).exists()) await reset();
  await runTransaction(db, async (tx) => {
    const acc: any = (await tx.get(ACC_REF())).data();
    if (mode === "oneway") {
      const sides: Record<string, Set<number>> = {};
      for (const p of Object.values<any>(acc.positions ?? {})) (sides[p.symbol] ??= new Set()).add(p.side);
      const both = Object.entries(sides).filter(([, v]) => v.size > 1).map(([k]) => k);
      if (both.length) throw new Error(`close one side of ${both.join(", ")} first: one-way mode allows only one direction per coin`);
    }
    put(tx, acc, { position_mode: mode });
  });
}

export async function open(o: OpenOrder) {
  const lev = Math.round(Number(o.leverage));
  if (!(lev >= 1 && lev <= MAX_LEV)) throw new Error(`leverage must be between 1x and ${MAX_LEV}x`);
  if (!(o.margin > 0)) throw new Error("enter a positive margin amount");
  await adoptLegacy();
  if (!(await getDoc(ACC_REF())).exists()) await reset();
  const mark = await price(o.symbol);
  const fill = mark * (1 + o.side * ADVERSE);
  const qty = (o.margin * lev) / fill;
  const fee = qty * fill * FEE;
  const stop = o.stop || null, take = o.take || null;
  if (stop && o.side * (fill - stop) <= 0) throw new Error(`the stop-loss must be ${o.side > 0 ? "below" : "above"} the entry price`);
  if (take && o.side * (take - fill) <= 0) throw new Error(`the take-profit must be ${o.side > 0 ? "above" : "below"} the entry price`);
  const res = await runTransaction(db, async (tx) => {
    const acc: any = (await tx.get(ACC_REF())).data();
    if (o.margin + fee > acc.wallet + 1e-9) throw new Error(`not enough virtual balance: need $${(o.margin + fee).toFixed(2)}, have $${acc.wallet.toFixed(2)}`);
    checkTradeLimit(acc, o.symbol, o.side);
    const positions = { ...(acc.positions ?? {}) };
    const hedge = acc.position_mode === "hedge";
    const now = Date.now();
    if (!hedge) {
      const opposite = Object.values<any>(positions).find((p) => p.symbol === o.symbol && p.side !== o.side);
      if (opposite) throw new Error(`you have a ${opposite.side > 0 ? "LONG" : "SHORT"} ${o.symbol} position. Close it first, or switch to Hedge mode to hold both sides.`);
    }
    const { pos } = mergeFill(positions, o.symbol, o.side, qty, fill, lev, o.margin, fee, stop, take, now, hedge);
    const t = acc.totals;
    put(tx, acc, { wallet: acc.wallet - o.margin - fee, positions, totals: { ...t, fees: t.fees + fee } });
    return { account_id: acc.id, pos, hedge };
  });
  await log({ account_id: res.account_id, type: "OPEN", symbol: o.symbol, side: o.side, qty, price: fill, mark_price: mark,
    leverage: lev, margin: o.margin, fee, liquidation_price: res.pos.liq, stop, take, hedge: res.hedge });
  return res.pos;
}


/** Adds a fill to the positions map (same coin and side: average in). Mutates `positions`; returns the position. */
function mergeFill(positions: Record<string, any>, symbol: string, side: number, qty: number, fill: number, lev: number, margin: number,
  fee: number, stop: number | null, take: number | null, now: number, hedge: boolean) {
  // same coin and side: add to the existing position (it may sit under the other mode's key)
  const key = Object.keys(positions).find((k) => positions[k].symbol === symbol && positions[k].side === side) ?? posKey(symbol, side, hedge);
  const cur = positions[key];
  let pos: any;
  if (cur) {   // add to the position: average entry, combined margin, effective leverage
    const q = cur.qty + qty;
    const entry = (cur.entry * cur.qty + fill * qty) / q;
    const m = cur.margin + margin;
    const effLev = (q * entry) / m;
    pos = { ...cur, qty: q, entry, margin: m, leverage: effLev, liq: liqPrice(entry, side, effLev, symbol), fees: cur.fees + fee,
      stop: stop ?? cur.stop ?? null, take: take ?? cur.take ?? null };
  } else {
    pos = { key, symbol, side, qty, entry: fill, margin, leverage: lev, liq: liqPrice(fill, side, lev, symbol),
      stop, take, opened_at: now, checked_at: now, funded_until: now, funding: 0, fees: fee };
  }
  positions[key] = { ...pos, key };
  return { pos, key };
}

const MAKER = 0.0002;                  // 0.02% maker fee for limit orders
export interface LimitOrder extends OpenOrder { price: number }

/** Limit order: the margin is set aside now; the position opens when the price reaches the limit. */
export async function placeLimit(o: LimitOrder) {
  const lev = Math.round(Number(o.leverage));
  if (!(lev >= 1 && lev <= MAX_LEV)) throw new Error(`leverage must be between 1x and ${MAX_LEV}x`);
  if (!(o.margin > 0)) throw new Error("enter a positive margin amount");
  if (!(o.price > 0)) throw new Error("enter a limit price");
  const stop = o.stop || null, take = o.take || null;
  if (stop && o.side * (o.price - stop) <= 0) throw new Error(`the stop-loss must be ${o.side > 0 ? "below" : "above"} the limit price`);
  if (take && o.side * (take - o.price) <= 0) throw new Error(`the take-profit must be ${o.side > 0 ? "above" : "below"} the limit price`);
  await adoptLegacy();
  if (!(await getDoc(ACC_REF())).exists()) await reset();
  const mark = await price(o.symbol);
  if (o.side > 0 ? o.price >= mark : o.price <= mark) throw new Error(`a ${o.side > 0 ? "buy" : "sell"} limit must be ${o.side > 0 ? "below" : "above"} the current price (${mark}); use Market to trade now`);
  const reserve = o.margin * (1 + lev * MAKER);
  await runTransaction(db, async (tx) => {
    const acc: any = (await tx.get(ACC_REF())).data();
    if (reserve > acc.wallet + 1e-9) throw new Error(`not enough virtual balance: need $${reserve.toFixed(2)}, have $${acc.wallet.toFixed(2)}`);
    checkTradeLimit(acc, o.symbol, o.side);
    if (acc.position_mode !== "hedge") {
      const opposite = Object.values<any>(acc.positions ?? {}).find((p) => p.symbol === o.symbol && p.side !== o.side);
      if (opposite) throw new Error(`you have a ${opposite.side > 0 ? "LONG" : "SHORT"} ${o.symbol} position. Close it first, or switch to Hedge mode.`);
    }
    const now = Date.now();
    const id = Math.random().toString(36).slice(2, 10);
    put(tx, acc, { wallet: acc.wallet - reserve, orders: { ...(acc.orders ?? {}), [id]: { id, symbol: o.symbol, side: o.side, price: o.price, margin: o.margin,
      leverage: lev, stop, take, reserve, created_at: now, checked_at: now } } });
  });
}

export async function cancelOrder(id: string) {
  await runTransaction(db, async (tx) => {
    const acc: any = (await tx.get(ACC_REF())).data();
    const od = acc?.orders?.[id];
    if (!od) return;
    const orders = { ...acc.orders }; delete orders[id];
    put(tx, acc, { wallet: acc.wallet + od.reserve, orders });
  });
}

async function fillOrder(id: string, at: number, when: number) {
  const res = await runTransaction(db, async (tx) => {
    const acc: any = (await tx.get(ACC_REF())).data();
    const od = acc?.orders?.[id];
    if (!od) return null;
    const orders = { ...acc.orders }; delete orders[id];
    const positions = { ...(acc.positions ?? {}) };
    const hedge = acc.position_mode === "hedge";
    if (!hedge && Object.values<any>(positions).some((p) => p.symbol === od.symbol && p.side !== od.side)) {
      put(tx, acc, { wallet: acc.wallet + od.reserve, orders });     // would flip a one-way position: cancel
      return null;
    }
    const qty = (od.margin * od.leverage) / at;
    const fee = qty * at * MAKER;
    const { pos, key } = mergeFill(positions, od.symbol, od.side, qty, at, od.leverage, od.margin, fee, od.stop, od.take, when, hedge);
    if (od.auto) positions[key] = { ...positions[key], auto: true, ...(od.signal ? { signal: od.signal } : {}) };
    const t = acc.totals;
    put(tx, acc, { wallet: acc.wallet + od.reserve - od.margin - fee, positions, orders, totals: { ...t, fees: t.fees + fee } });
    return { account_id: acc.id, od, qty, fee, pos, hedge };
  });
  if (res) await log({ account_id: res.account_id, type: "OPEN", order_type: "LIMIT", symbol: res.od.symbol, side: res.od.side, qty: res.qty, price: at,
    mark_price: at, leverage: res.od.leverage, margin: res.od.margin, fee: res.fee, liquidation_price: res.pos.liq, stop: res.od.stop, take: res.od.take,
    hedge: res.hedge, created_at: when });
}

/** Limit orders: filled when a closed 15m candle (or the live price) reaches the limit. A gap through it fills at the open. */
async function settleOrders(acc: any, now: number) {
  for (const od of Object.values<any>(acc.orders ?? {})) {
    let hit: { at: number; ts: number } | null = null;
    if (now - od.checked_at > STEP) {
      try {
        const need = Math.min(1000, Math.ceil((now - od.checked_at) / STEP) + 2);
        for (const c of await klines(od.symbol, "15m", need)) {
          if (c[0] + STEP <= od.created_at || c[0] + STEP > now) continue;
          const touched = od.side > 0 ? c[3] <= od.price : c[2] >= od.price;
          if (touched) { hit = { at: od.side > 0 ? Math.min(c[1], od.price) : Math.max(c[1], od.price), ts: c[0] + STEP }; break; }
        }
      } catch { /* next time */ }
    }
    if (!hit) {
      const px = fpx(od.symbol);
      if (px && (od.side > 0 ? px <= od.price : px >= od.price)) hit = { at: od.price, ts: now };
    }
    if (hit) await fillOrder(od.id, hit.at, hit.ts);
    else if (od.expires_at && now > od.expires_at) await cancelOrder(od.id);     // an auto-trade entry that never filled
    else if (now - od.checked_at > STEP) {
      await runTransaction(db, async (tx) => {
        const a: any = (await tx.get(ACC_REF())).data();
        const o2 = a?.orders?.[od.id];
        if (o2) put(tx, a, { orders: { ...a.orders, [od.id]: { ...o2, checked_at: now - (now % STEP) } } }, true);
      });
    }
  }
}

/** Close all or part of a position. `at` is a trigger level (stop / target / liquidation); otherwise the live price. */
export async function close(key: string, fraction = 1, reason = "manual", at?: number, when?: number) {
  const snap: any = (await getDoc(ACC_REF())).data();
  const symbol: string | undefined = snap?.positions?.[key]?.symbol;
  if (!symbol) return null;
  const mark = at ?? (await price(symbol));
  const res = await runTransaction(db, async (tx) => {
    const acc: any = (await tx.get(ACC_REF())).data();
    const pos = acc?.positions?.[key];
    if (!pos) return null;                                    // already closed (e.g. by another check)
    const f = Math.min(1, Math.max(0, fraction));
    const q = pos.qty * f;
    const marginPart = pos.margin * f;
    let fill: number, fee: number, pnl: number, back: number;
    if (reason === "liquidated") {
      fill = pos.liq; fee = 0; pnl = -marginPart; back = 0;   // isolated margin: the margin is lost
    } else {
      fill = at != null ? mark * (1 - pos.side * SLIP) : mark * (1 - pos.side * ADVERSE);
      fee = q * fill * FEE;
      const gross = pos.side * q * (fill - pos.entry);
      back = Math.max(0, marginPart + gross) - fee;
      pnl = back - marginPart;
    }
    const openFee = (pos.fees ?? 0) * f;                       // the opening fee belongs to this trade's result
    pnl -= openFee;
    const positions = { ...acc.positions };
    if (f >= 1 - 1e-9) delete positions[key];
    else positions[key] = { ...pos, qty: pos.qty - q, margin: pos.margin - marginPart, fees: (pos.fees ?? 0) - openFee };
    const t = acc.totals;
    const closingPnl = pnl;
    put(tx, acc, { wallet: acc.wallet + back, positions, totals: { ...t, realized: t.realized + closingPnl, fees: t.fees + fee,
      count: t.count + 1, wins: t.wins + (closingPnl > 0 ? 1 : 0), liquidations: t.liquidations + (reason === "liquidated" ? 1 : 0) } });
    return { account_id: acc.id, pos, q, fill, fee, pnl: closingPnl, marginPart };
  });
  if (!res) return null;
  await log({ account_id: res.account_id, type: "CLOSE", reason, symbol, side: res.pos.side, qty: res.q, price: res.fill, entry: res.pos.entry,
    leverage: res.pos.leverage, margin: res.marginPart, fee: res.fee, realized_pnl: res.pnl, roe_pct: (res.pnl / res.marginPart) * 100,
    funding: res.pos.funding * fraction, opened_at: res.pos.opened_at, created_at: when ?? Date.now() });
  return res;
}

export async function setOrders(key: string, stop: number | null, take: number | null) {
  await runTransaction(db, async (tx) => {
    const acc: any = (await tx.get(ACC_REF())).data();
    const pos = acc?.positions?.[key];
    if (!pos) throw new Error("no open position");
    if (stop && pos.side * (pos.entry - stop) <= 0 && pos.side * ((fpx(pos.symbol) ?? pos.entry) - stop) <= 0) throw new Error("the stop would trigger immediately");
    put(tx, acc, { positions: { ...acc.positions, [key]: { ...pos, stop: stop || null, take: take || null } } });
  });
}

/** Trigger check for one candle (or the live price as a zero-range candle). Order: liquidation, stop, target. */
function trigger(pos: any, op: number, hi: number, lo: number): { reason: string; at: number } | null {
  const s = pos.side;
  const liqHit = s > 0 ? lo <= pos.liq : hi >= pos.liq;
  const stopHit = pos.stop != null && (s > 0 ? lo <= pos.stop : hi >= pos.stop);
  const stopProtects = pos.stop != null && s * (pos.stop - pos.liq) > 0 && s * (op - pos.stop) > 0;
  if (liqHit && !stopProtects) return { reason: "liquidated", at: pos.liq };
  if (stopHit) return { reason: "stop-loss", at: s > 0 ? Math.min(op, pos.stop) : Math.max(op, pos.stop) };
  if (pos.take != null && (s > 0 ? hi >= pos.take : lo <= pos.take)) return { reason: "take-profit", at: s > 0 ? Math.max(op, pos.take) : Math.min(op, pos.take) };
  return null;
}

let settling = false;
/** Funding + liquidation / stop / target checks for every open position. Safe to call often. */
export async function settle() {
  if (settling) return;
  settling = true;
  try {
    const acc0: any = (await getDoc(ACC_REF())).data();
    if (!acc0) return;
    await refreshFutures([...Object.values<any>(acc0.positions ?? {}), ...Object.values<any>(acc0.orders ?? {})].map((x) => x.symbol));
    const now = Date.now();
    await settleOrders(acc0, now);
    const acc: any = (await getDoc(ACC_REF())).data();
    for (const [posK, pos] of Object.entries<any>(acc?.positions ?? {})) {
      // 1) funding payments since the last one
      const first = Math.floor(pos.funded_until / FUNDING_MS) * FUNDING_MS + FUNDING_MS;
      const n = first <= now ? Math.floor((now - first) / FUNDING_MS) + 1 : 0;
      if (n > 0) {
        let rate = 0.0001;
        try { const d = await derivatives(pos.symbol); if (d.available && Number.isFinite(d.funding?.rate)) rate = d.funding.rate; } catch { /* default */ }
        const px = fpx(pos.symbol) ?? pos.entry;
        const amount = n * pos.side * pos.qty * px * rate;
        const key = posK;
        await runTransaction(db, async (tx) => {
          const a: any = (await tx.get(ACC_REF())).data();
          const p = a?.positions?.[key];
          if (!p || p.opened_at !== pos.opened_at || p.funded_until !== pos.funded_until) return;
          // funding comes out of the position's margin (isolated), which moves the liquidation price
          const margin = p.margin - amount;
          const lev = (p.qty * p.entry) / Math.max(margin, 1e-9);
          put(tx, a, { positions: { ...a.positions, [key]: { ...p, margin, leverage: lev, liq: liqPrice(p.entry, p.side, lev, p.symbol),
            funding: (p.funding ?? 0) + amount, funded_until: first + (n - 1) * FUNDING_MS } },
            totals: { ...a.totals, funding: (a.totals.funding ?? 0) + amount, realized: a.totals.realized - amount } });
        });
      }
      // 2) closed 15m candles since the last check, then the live price
      let hit: { reason: string; at: number; ts: number } | null = null;
      if (now - pos.checked_at > STEP) {
        try {
          const need = Math.min(1000, Math.ceil((now - pos.checked_at) / STEP) + 2);
          for (const c of await klines(pos.symbol, "15m", need)) {
            if (c[0] < pos.checked_at - (pos.checked_at % STEP) || c[0] + STEP > now) continue;
            const t = trigger(pos, c[1], c[2], c[3]);
            if (t) { hit = { ...t, ts: c[0] + STEP }; break; }
          }
        } catch { /* try again next time */ }
      }
      if (!hit) {
        const px = fpx(pos.symbol);
        const t = px ? trigger(pos, px, px, px) : null;
        if (t) hit = { ...t, at: t.reason === "liquidated" ? pos.liq : px, ts: now };
      }
      if (hit) await close(posK, 1, hit.reason, hit.at, hit.ts);
      else if (now - pos.checked_at > STEP) {
        const key = posK;
        await runTransaction(db, async (tx) => {
          const a: any = (await tx.get(ACC_REF())).data();
          const p = a?.positions?.[key];
          if (p && p.opened_at === pos.opened_at) put(tx, a, { positions: { ...a.positions, [key]: { ...p, checked_at: now - (now % STEP) } } }, true);
        });
      }
    }
  } finally {
    settling = false;
  }
}

/** Live account view: wallet, margin in use, unrealized P&L at the live price, history. */
export function subscribe(cb: (s: any) => void, err: (e: Error) => void) {
  let trades: any[] = [];
  let unsubTrades = () => {};
  let currentId = "";
  let lastAcc: any = null;
  const build = (acc: any) => {
    if (!acc) { reset().catch(err); return; }
    const positions = Object.entries<any>(acc.positions ?? {}).map(([key, p0]) => {
      const p = { ...p0, key };
      const mark = fpx(p.symbol) ?? null;
      const upnl = mark != null ? p.side * p.qty * (mark - p.entry) : null;
      // v2.22 Binance-style "Realized PNL" of this position: its partial closes (net) minus the opening fee and funding
      // still carried by the open part
      const closed = trades.filter((t) => t.type === "CLOSE" && t.symbol === p.symbol && t.side === p.side && t.opened_at === p.opened_at)
        .reduce((a, t) => a + (Number(t.realized_pnl) || 0), 0);
      const realized = closed - (p.fees ?? 0) - (p.funding ?? 0);
      return { ...p, mark, upnl, realized, roe_pct: upnl != null ? (upnl / p.margin) * 100 : null, notional: mark != null ? p.qty * mark : p.qty * p.entry };
    });
    const bySym: Record<string, any[]> = {};
    for (const p of positions) (bySym[p.symbol] ??= []).push(p);
    const hedges = Object.entries(bySym).filter(([, ps]) => ps.length > 1).map(([symbol, ps]) => {
      const long = ps.filter((p) => p.side > 0).reduce((a, p) => a + p.notional, 0);
      const short = ps.filter((p) => p.side < 0).reduce((a, p) => a + p.notional, 0);
      const pnl = ps.reduce((a, p) => a + (p.upnl ?? 0), 0);
      return { symbol, long, short, net: long - short, pnl, margin: ps.reduce((a, p) => a + p.margin, 0) };
    });
    // stable order (Firestore map keys come back in no fixed order): newest first by open time, then by key
    positions.sort(byNewest);
    const marginUsed = positions.reduce((s, p) => s + p.margin, 0);
    const upnl = positions.reduce((s, p) => s + (p.upnl ?? 0), 0);
    const orders = Object.values<any>(acc.orders ?? {}).sort(byNewest);
    const reserved = orders.reduce((s, o) => s + (o.reserve ?? 0), 0);
    const equity = acc.wallet + reserved + positions.reduce((s, p) => s + Math.max(0, p.margin + (p.upnl ?? 0)), 0);
    const closes = trades.filter((t) => t.type === "CLOSE");
    cb({
      account: acc, mode: acc.position_mode === "hedge" ? "hedge" : "oneway", hedges, wallet: acc.wallet, orders, reserved, margin_used: marginUsed, unrealized_pnl: upnl, equity,
      return_pct: depositedOf(acc) > 0 ? (equity / depositedOf(acc) - 1) * 100 : 0, positions, trades,
      deposited: depositedOf(acc), pnl: equity - depositedOf(acc),
      realized_pnl: acc.totals?.realized ?? 0, fees: acc.totals?.fees ?? 0, funding: acc.totals?.funding ?? 0,
      liquidations: acc.totals?.liquidations ?? 0, closed: closes.length,
      win_rate: closes.length ? closes.filter((t) => t.realized_pnl > 0).length / closes.length : null,
      exposure: positions.reduce((s, p) => s + p.notional, 0),
    });
  };
  let unsubAcc = () => {};
  let cancelled = false;
  adoptLegacy().finally(() => {
    if (cancelled) return;
    unsubAcc = onSnapshot(ACC_REF(), (s) => {
    lastAcc = s.data() ?? null;
    if (lastAcc && lastAcc.id !== currentId) {
      currentId = lastAcc.id;
      unsubTrades();
      unsubTrades = onSnapshot(query(collection(db, TRADES), where("account_id", "==", currentId), ...(isAdmin() ? [] : [where("uid", "==", myUid())])), (q) => {
        trades = q.docs.map((d) => ({ id: d.id, ...d.data() })).sort((a: any, b: any) => b.created_at - a.created_at).slice(0, 300);
        build(lastAcc);
      }, err);
    }
    build(lastAcc);
    }, err);
  });
  settle().catch(() => {});
  const timer = window.setInterval(() => { if (!document.hidden) settle().catch(() => {}); }, 15_000);
  // P&L follows the live price every second (no network: it reads the prices already streaming in)
  // paused while the tab is hidden; skipped when no mark price changed since the last tick (no re-render)
  let lastKey = "";
  const priceKey = (acc: any) => Object.values<any>(acc.positions ?? {}).map((p) => fpx(p.symbol)).join("|");
  const stopPnl = visibleInterval(() => {
    if (!lastAcc) return;
    const k = priceKey(lastAcc);
    if (k === lastKey) return;
    lastKey = k;
    build(lastAcc);
  }, 1000);
  return () => { cancelled = true; unsubAcc(); unsubTrades(); window.clearInterval(timer); stopPnl(); };
}
