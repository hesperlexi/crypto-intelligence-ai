// Stage 3: one way to turn an engine position / closed trade into the `TradeView` the trading cards draw, for every
// book that follows the standard exits (challenge runs, demo bots). The sentences are fixed templates filled in from
// the engine's own numbers - nothing here is AI-written, and nothing is worked out beyond simple arithmetic.
import type { TradeView } from "../components/TradeCards";
import { base, fmtDate, fmtPrice, isNum } from "./format";

export const coinLabel = (s: unknown) => (String(s ?? "").startsWith("PAXG") ? "GOLD" : String(s ?? "").startsWith("XAG") ? "SILVER" : base(String(s ?? "")));
const tfUp = (tf: unknown) => String(tf ?? "").toUpperCase();
const money = (v: unknown) => (isNum(v) ? `$${Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: Math.abs(v) < 1000 ? 2 : 0, maximumFractionDigits: Math.abs(v) < 1000 ? 2 : 0 })}` : "—");
const signed = (v: unknown) => (isNum(v) ? `${v > 0 ? "+" : v < 0 ? "−" : ""}${money(v)}` : "—");

/** "Why it was opened", for a book that copies the AI's signals. */
export const copiedWhy = (o: any, who: string, grade = "A") =>
  `${who} copied a ${grade ? `grade-${grade} ` : ""}${o.side > 0 ? "long" : "short"} signal on ${coinLabel(o.symbol)}${o.timeframe ? ` (${tfUp(o.timeframe)})` : ""}: the technical picture and the AI models agreed on the ${o.side > 0 ? "up" : "down"} side.`;

/** How a trade ended, in plain words: [pattern in the engine's exit reason, short status, one sentence]. */
export const EXIT_WORDS: [RegExp, string, string][] = [
  [/liquidat/i, "Liquidated", "Price moved against the trade past the liquidation price; the money in this trade was lost."],
  [/tp3|target 3|final/i, "Closed · all targets", "Every target was reached and the last part closed in profit."],
  [/trail/i, "Closed · raised stop", "Targets were reached, then price came back to the raised stop and the rest closed there, still in profit."],
  [/break/i, "Closed · at the entry", "Target 1 was reached and half was closed in profit; price then came back to the entry and the rest closed there."],
  [/tp2|target 2/i, "Closed · target 2", "Targets 1 and 2 were reached; the trade closed in profit."],
  [/tp1|target 1/i, "Closed · target 1", "Target 1 was reached; the trade closed in profit."],
  [/admin/i, "Closed by admin", "The admin closed this trade at the market price."],
  [/time|expire/i, "Closed · time limit", "The time limit ran out and the trade closed at the market price."],
  [/revers|flip/i, "Closed · signal changed", "The AI signal changed side, so the trade was closed at the market price."],
  [/stop/i, "Closed · stop-loss", "Price reached the stop-loss before any target; the trade closed at a loss."],
];
export const exitWords = (reason: unknown) => EXIT_WORDS.find(([re]) => re.test(String(reason ?? ""))) ?? null;

export interface OpenOpts { px: number | null; pnl: number | null; roi: number | null; why: string; source: string; grade?: string | null; riskOf?: string; idPrefix?: string }

/** An open engine position (bots.py `_open` shape: entry, stop, stop0, targets, tp_hit, qty_open, margin, liq, realized). */
export function openTradeView(o: any, x: OpenOpts): TradeView {
  const lev = o.leverage ?? o.lev ?? 1, tf = o.timeframe ?? o.info?.timeframe;
  const hits = Number(o.tp_hit ?? 0), tg: number[] = (o.targets ?? []).filter(isNum);
  const runT = o.run_target ?? o.info?.run_target, run = isNum(runT) ? runT : null;
  const safe = isNum(o.stop) && o.side * (o.stop - o.entry) >= 0;
  const atStop = isNum(o.stop) ? o.qty_open * Math.abs(o.entry - o.stop) : null;
  const alloc: number | null = isNum(o.margin) ? o.margin : isNum(o.qty ?? o.qty_open) && isNum(o.entry) ? ((o.qty ?? o.qty_open) * o.entry) / lev : null;
  const riskPct = o.risk_pct ?? o.info?.risk_pct, bars = o.horizon_bars ?? o.info?.horizon_bars;
  const next = !tg.length ? null
    : run ? (hits < tg.length ? `Nothing closes on the way. At target ${hits + 1} (${fmtPrice(tg[hits])}) the stop moves up; the whole trade closes at the final target ${fmtPrice(run)}.` : `The whole trade closes at the final target ${fmtPrice(run)}, or at the raised stop.`)
    : hits === 0 ? `At target 1 (${fmtPrice(tg[0])}) half is closed and the stop moves to the entry. If the stop (${fmtPrice(o.stop)}) is reached first, the trade closes at a loss.`
    : hits < tg.length ? `${hits === 1 ? "Half" : "Three quarters"} of the trade is already closed in profit. Next is target ${hits + 1} (${fmtPrice(tg[hits])}); if price returns to the stop (${fmtPrice(o.stop)}), the rest closes there.`
    : "Every target was reached; the last part is closing.";
  return {
    id: `${x.idPrefix ?? ""}${o.id}`, symbol: o.symbol, timeframe: tf, side: o.side, leverage: lev, grade: x.grade === undefined ? "A" : x.grade, state: "running",
    status: hits > 0 ? `Running · target ${hits} reached` : "Running",
    pnl: x.pnl, roi: x.roi ?? (isNum(x.pnl) && alloc ? (x.pnl / alloc) * 100 : null), allocated: alloc, size: o.qty_open * (x.px ?? o.entry),
    entry: o.entry, mark: x.px, stop: o.stop, stop0: o.stop0 ?? o.stop, targets: tg, hits, finalTarget: run,
    stopNote: hits >= 2 ? "moved to target 1" : hits === 1 || (safe && isNum(o.stop0) && o.stop !== o.stop0) ? "moved to the entry" : "where the trade is wrong",
    opened_at: o.opened_at, why: x.why, next,
    risk: !isNum(o.stop) ? null
      : safe ? "The stop is at the entry or better, so what is left can no longer turn into a loss (fees aside)."
      : atStop != null ? `If the stop is reached, this trade loses about ${money(atStop)}${isNum(riskPct) && riskPct > 0 && x.riskOf ? `, which is ${riskPct}% of ${x.riskOf}` : ""}.` : null,
    source: x.source,
    facts: [
      ["All targets", tg.map((p) => fmtPrice(p)).join(" · ") || "—"], ...(run ? [["Final target (let it run)", fmtPrice(run)] as [string, string]] : []),
      ["First stop", isNum(o.stop0) ? fmtPrice(o.stop0) : isNum(o.stop) ? fmtPrice(o.stop) : "—"], ["Liquidation price", isNum(o.liq) && o.liq > 0 ? fmtPrice(o.liq) : "—"],
      ["Leverage", `${Math.round(lev)}x`], ["Profit already booked", signed(o.realized ?? 0)],
      ["Time limit", isNum(bars) ? `${bars} candles${tf ? ` of ${tfUp(tf)}` : ""}` : "—"], ["Opened", fmtDate(o.opened_at)],
    ],
  };
}

export interface ClosedOpts { why: string; source: string; sub?: string; grade?: string | null; extraFacts?: [string, string][] }

/** A finished trade (entry, exit, pnl, margin, roi on margin, exit_reason, tp_hit). */
export function closedTradeView(t: any, x: ClosedOpts): TradeView {
  const w = exitWords(t.exit_reason), lev = t.leverage ?? t.info?.leverage ?? 1, tf = t.timeframe ?? t.info?.timeframe;
  const margin = t.margin ?? t.info?.margin, roi = t.roi_pct ?? t.info?.roe_pct ?? t.return_pct;
  const fees = t.fees, funding = t.funding ?? t.info?.funding;
  return {
    id: String(t.id), symbol: t.symbol, timeframe: tf, side: t.side, leverage: lev, grade: x.grade === undefined ? "A" : x.grade, state: "closed",
    status: w ? w[1] : `Closed · ${t.exit_reason ?? "—"}`, pnl: t.pnl, roi, allocated: margin,
    size: isNum(margin) && isNum(lev) ? margin * lev : null, entry: t.entry, mark: t.exit, hits: Number(t.tp_hit ?? t.info?.tp_hit ?? 0),
    opened_at: t.opened_at, closed_at: t.closed_at, why: x.why, next: w ? w[2] : null, sub: x.sub, source: x.source,
    facts: [
      ...(x.extraFacts ?? []), ["Leverage", `${Math.round(lev)}x`],
      ...(isNum(fees) ? [["Fees paid", money(fees)] as [string, string]] : []), ...(isNum(funding) && funding !== 0 ? [["Funding", money(funding)] as [string, string]] : []),
      ["How it closed", String(t.exit_reason ?? "—")], ["Closed", fmtDate(t.closed_at)],
    ],
  };
}
