// Hesper Challenge: an all-in demo bot on the public grade-A calls. A run keeps going until the admin stops it or it is
// liquidated / too small to trade; 10x the start is a milestone. v2.23: after a stop the admin starts the next run
// with a chosen amount.
// Data: views/hesper (backend services/hesper.py). Virtual money only.
import { PnlGradients } from "../components/PnlGradients";
import { PageHeader, Segmented } from "../components/kit";
import { AscentJourney, SingularityJourney } from "../components/Journeys";
import { useEffect, useMemo, useRef, useState } from "react";
import { botFacts, PositionGrid } from "../components/PositionInfo";
import { createPortal } from "react-dom";
import { Link, useSearchParams } from "react-router-dom";
import { CoinAvatar } from "../components/Polish";
import { useFocusTrap } from "../components/Shell";
import { ErrorBox } from "../components/ui";
import { TradeCard, TradeList, type TradeView } from "../components/TradeCards";
import { queueJob, setHesperVisibility, useApi, useHesperVisibility } from "../lib/api";
import { download } from "../lib/cardCanvas";
import { base, fmtDate, fmtPrice, isNum, slug } from "../lib/format";
import { drawHesperCard, drawLastStandCard, drawRunCard, drawTradeCard, lasted, liqDistance, progressOf, usd } from "../lib/hesperCard";
import { postToTelegram } from "../lib/telegramShare";
import { useLive, useTickerThrottled } from "../lib/live";
import { useIsAdmin } from "../lib/session";

const pct = (v: unknown, d = 1) => (isNum(v) ? `${v > 0 ? "+" : ""}${v.toFixed(d)}%` : "—");
const cents = (v: unknown) => usd(v, isNum(v) && Math.abs(v) < 1000 ? 2 : 0);
const money = (v: unknown) => usd(v, isNum(v) && Math.abs(v) < 10 ? 2 : 0);
const signedUsd = (v: unknown) => (isNum(v) ? `${v > 0 ? "+" : v < 0 ? "−" : ""}${usd(Math.abs(v))}` : "—");
const tone = (v: unknown) => (isNum(v) ? (v > 0 ? "text-bull" : v < 0 ? "text-bear" : "") : "text-mute");
const sideTxt = (s: number) => (s > 0 ? "LONG" : "SHORT");
const dur = (ms: unknown) => {
  if (!isNum(ms)) return "—";
  const h = ms / 3_600_000;
  return h < 1 ? `${Math.max(1, Math.round(ms / 60_000))} min` : h < 48 ? `${h.toFixed(h < 10 ? 1 : 0)} h` : `${(h / 24).toFixed(1)} d`;
};
const REASON: Record<string, string> = { goal: "Goal reached", liquidated: "Liquidated", busted: "Busted", stopped: "Stopped by admin" };

/** v3.2: every open trade of the run (several since 25 Nov 2026; older views carry only `open`). */
const opensOf = (cur: any): any[] => (cur?.opens?.length ? cur.opens : cur?.open ? [cur.open] : []);
const pendingsOf = (cur: any): any[] => (cur?.pendings?.length ? cur.pendings : cur?.pending ? [cur.pending] : []);

type LiveTrade = { px: number | null; pnl: number | null; roi: number | null };
/** Live balance (cash + every open trade's value + waiting orders) and each trade's live P/L (prices ≤ 2 updates/s). */
function useLiveRun(cur: any) {
  const { tickers } = useLive();
  const first = opensOf(cur)[0];
  const t = useTickerThrottled(first?.symbol, 1000);
  if (!cur) return { px: null, balance: null as number | null, pnl: null as number | null, roi: null as number | null, by: {} as Record<string, LiveTrade> };
  const by: Record<string, LiveTrade> = {};
  let value = 0, known = true;
  for (const o of opensOf(cur)) {
    const p = o.id === first?.id && isNum(t?.last) ? t!.last : tickers[o.symbol]?.last;
    const px = isNum(p) ? p : null;
    if (px == null) { known = false; by[o.id] = { px: null, pnl: null, roi: null }; value += o.qty_open * o.coll; continue; }
    const upnl = o.side * o.qty_open * (px - o.entry);
    value += Math.max(0, o.qty_open * o.coll + upnl);
    const pnl = (o.realized ?? 0) + upnl;
    by[o.id] = { px, pnl, roi: o.margin ? (pnl / o.margin) * 100 : null };
  }
  const reserved = pendingsOf(cur).reduce((a, o) => a + (o.reserved ?? 0), 0);
  const balance = opensOf(cur).length ? cur.cash + value + reserved : isNum(cur.balance) ? cur.balance : cur.cash;
  const f = first ? by[first.id] : null;
  return { px: f?.px ?? null, balance: known || !isNum(cur.balance) ? balance : cur.balance, pnl: f?.pnl ?? null, roi: f?.roi ?? null, by };
}

function Tile({ k, v, sub, cls = "" }: { k: string; v: string; sub?: string; cls?: string }) {
  return (
    <div className="min-w-0 px-4 py-3">
      <div className="text-xs text-mute">{k}</div>
      <div className={`num mt-1 text-lg font-semibold leading-tight tracking-tight sm:text-xl ${cls}`}>{v}</div>
      {sub && <div className="mt-0.5 truncate text-xs text-mute">{sub}</div>}
    </div>
  );
}

function Progress({ bal, start, goal }: { bal: number | null; start: number; goal: number }) {
  const p = progressOf(bal, start, goal);
  return (
    <div>
      <div className="h-3 overflow-hidden rounded-full bg-glass/[0.08]" role="progressbar" aria-label="Progress to the milestone"
        aria-valuemin={start} aria-valuemax={goal} aria-valuenow={isNum(bal) ? Math.round(bal) : start}>
        <div className="h-full rounded-full bg-gradient-to-r from-accent/70 to-accent shadow-[0_0_14px_rgb(var(--accent)/0.6)] transition-[width] duration-700"
          style={{ width: `${Math.max(p > 0 ? 2 : 0, p * 100)}%` }} />
      </div>
      <div className="num mt-1.5 flex justify-between text-xs text-mute">
        <span>{usd(start, 0)}</span><span className="font-semibold text-text">{Math.round(p * 100)}%</span><span>{usd(goal, 0)}</span>
      </div>
    </div>
  );
}

function Level({ k, v, cls = "" }: { k: string; v: string; cls?: string }) {
  return <div className="min-w-0"><div className="label">{k}</div><div className={`num mt-0.5 truncate text-sm font-semibold ${cls}`}>{v}</div></div>;
}

// ---- Stage 3 (2 Dec 2026): challenge trades in plain words (facts from the engine; the sentences are fixed templates) ----
const up = (o: any) => o.side > 0;
const tfUp = (tf: unknown) => String(tf ?? "").toUpperCase();
const whyText = (o: any) => `The challenge copied a fresh grade-A ${up(o) ? "long" : "short"} signal on ${coinName(o.symbol)} (${tfUp(o.timeframe)}): the technical picture and the AI models agreed on the ${up(o) ? "up" : "down"} side.`;

function openView(o: any, live: LiveTrade, title: string): TradeView {
  const hits = Number(o.tp_hit ?? 0), tg: number[] = (o.targets ?? []).filter(isNum), run = isNum(o.run_target) ? o.run_target : null;
  const px = live.px, safe = isNum(o.stop) && o.side * (o.stop - o.entry) >= 0;
  const atStop = isNum(o.stop) ? o.qty_open * Math.abs(o.entry - o.stop) : null;
  const next = run
    ? hits < tg.length ? `Nothing closes on the way. At target ${hits + 1} (${fmtPrice(tg[hits])}) the stop moves up; the whole trade closes at the final target ${fmtPrice(run)}.` : `The whole trade closes at the final target ${fmtPrice(run)}, or at the raised stop.`
    : hits === 0 ? `At target 1 (${fmtPrice(tg[0])}) half is closed and the stop moves to the entry. If the stop (${fmtPrice(o.stop)}) is reached first, the trade closes at a loss.`
    : hits < tg.length ? `${hits === 1 ? "Half" : "Three quarters"} of the trade is already closed in profit. Next is target ${hits + 1} (${fmtPrice(tg[hits])}); if price returns to the stop (${fmtPrice(o.stop)}), the rest closes there.`
    : "Every target was reached; the last part is closing.";
  return {
    id: String(o.id), symbol: o.symbol, timeframe: o.timeframe, side: o.side, leverage: o.leverage, grade: "A", state: "running",
    status: hits > 0 ? `Running · target ${hits} reached` : "Running",
    pnl: live.pnl, roi: live.roi, allocated: o.margin, size: o.qty_open * (px ?? o.entry),
    entry: o.entry, mark: px, stop: o.stop, stop0: o.stop0 ?? o.stop, targets: tg, hits, finalTarget: run,
    stopNote: hits >= 2 ? "moved to target 1" : hits === 1 || (safe && isNum(o.stop0) && o.stop !== o.stop0) ? "moved to the entry" : "where the trade is wrong",
    opened_at: o.opened_at, why: whyText(o), next,
    risk: safe ? "The stop is at the entry or better, so what is left can no longer turn into a loss (fees aside)."
      : atStop != null ? `If the stop is reached, this trade loses about ${cents(atStop)}${isNum(o.risk_pct) && o.risk_pct > 0 ? `, which is ${o.risk_pct}% of the run's balance` : ""}.` : null,
    source: `${title} · copies a grade-A AI signal`,
    facts: [
      ["All targets", tg.map((x) => fmtPrice(x)).join(" · ") || "—"], ...(run ? [["Final target (let it run)", fmtPrice(run)] as [string, string]] : []),
      ["First stop", isNum(o.stop0) ? fmtPrice(o.stop0) : fmtPrice(o.stop)], ["Liquidation price", isNum(o.liq) && o.liq > 0 ? fmtPrice(o.liq) : "—"],
      ["Leverage", `${Math.round(o.leverage)}x`], ["Profit already booked", signedUsd(o.realized ?? 0)],
      ["Time limit", isNum(o.horizon_bars) ? `${o.horizon_bars} candles of ${tfUp(o.timeframe)}` : "—"], ["Opened", fmtDate(o.opened_at)],
    ],
  };
}

function pendingView(p: any, px: number | null, title: string): TradeView {
  return {
    id: `p-${p.id ?? p.symbol}`, symbol: p.symbol, timeframe: p.timeframe, side: p.side, leverage: p.leverage, grade: "A", state: "waiting",
    status: "Waiting for the entry price", allocated: p.reserved, entry: p.limit, mark: px, stop: p.stop, stopNote: "where the trade would be wrong",
    opened_at: p.placed_at, why: whyText(p),
    next: `It opens only if the price ${p.side > 0 ? "comes down" : "comes up"} to ${fmtPrice(p.limit)}${isNum(p.expires_at) ? ` before ${fmtDate(p.expires_at)}` : ""}. If it does not, the order is cancelled and the money returns to the balance.`,
    source: `${title} · copies a grade-A AI signal`,
    facts: [["Entry price wanted", fmtPrice(p.limit)], ["Leverage", `${Math.round(p.leverage)}x`], ["Money set aside", cents(p.reserved)], ["Placed", fmtDate(p.placed_at)]],
  };
}

const EXIT_WORDS: [RegExp, string, string][] = [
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

function closedView(t: any, title: string): TradeView {
  const w = EXIT_WORDS.find(([re]) => re.test(String(t.exit_reason ?? "")));
  return {
    id: String(t.id), symbol: t.symbol, timeframe: t.timeframe, side: t.side, leverage: t.leverage, grade: "A", state: "closed",
    status: w ? w[1] : `Closed · ${t.exit_reason ?? "—"}`, pnl: t.pnl, roi: t.roi_pct, allocated: t.margin,
    size: isNum(t.margin) && isNum(t.leverage) ? t.margin * t.leverage : null, entry: t.entry, mark: t.exit, hits: Number(t.tp_hit ?? 0),
    opened_at: t.opened_at, closed_at: t.closed_at, why: whyText(t), next: w ? w[2] : null,
    sub: `Run #${t.run} · ${tfUp(t.timeframe)}`, source: `${title} · run #${t.run}`,
    facts: [
      ["Run", `#${t.run}`], ["Balance before → after", `${usd(t.balance_before)} → ${usd(t.balance_after)}`], ["Leverage", `${Math.round(t.leverage)}x`],
      ...(isNum(t.fees) ? [["Fees paid", cents(t.fees)] as [string, string]] : []), ...(isNum(t.funding) ? [["Funding", cents(t.funding)] as [string, string]] : []),
      ["How it closed", String(t.exit_reason ?? "—")], ["Closed", fmtDate(t.closed_at)],
    ],
  };
}

function OpenTrade({ o, live: run, extra, title = "Hesper Challenge" }: { o: any; live: ReturnType<typeof useLiveRun>; extra?: React.ReactNode; title?: string }) {
  const live = run.by?.[o.id] ?? { px: run.px, pnl: run.pnl, roi: run.roi };
  return <TradeCard t={openView(o, live, title)} extra={extra ? <div className="tcd-extra">{extra}</div> : undefined} />;
}

function SlotsLine({ cur }: { cur: any }) {
  if (!isNum(cur?.slots)) return null;
  const n = opensOf(cur).length + pendingsOf(cur).length;
  const rest = isNum(cur.pause_until) && cur.pause_until > Date.now();
  return (
    <p className="text-xs text-mute">
      {n} of {cur.slots} trades open · each risks {cur.risk_pct}% of the balance at its stop
      {rest ? <span className="text-warn"> · resting after 2 losses in a row until {new Date(cur.pause_until).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span> : null}
    </p>
  );
}

function Trades({ cur, live, empty, liq = false, close, title = "Hesper Challenge" }: { cur: any; live: ReturnType<typeof useLiveRun>; empty: string; liq?: boolean; close?: (o: any) => React.ReactNode; title?: string }) {
  const opens = opensOf(cur), pend = pendingsOf(cur);
  const { tickers } = useLive();
  if (!opens.length && !pend.length) return <div className="rounded-xl border border-dashed border-glass/15 p-3.5 text-sm text-mute">{empty}</div>;
  return (
    <div className="grid items-start gap-3 lg:grid-cols-2">
      {opens.map((o) => (
        <OpenTrade key={o.id} o={o} live={live} title={title} extra={!liq && !close ? undefined : <>
          {liq && <div className="mt-3"><LiqMeter o={o} px={live.by?.[o.id]?.px ?? null} /></div>}
          {close && <div className="mt-3">{close(o)}</div>}
        </>} />
      ))}
      {pend.map((p) => (
        <TradeCard key={p.id ?? p.symbol} t={pendingView(p, tickers[p.symbol]?.last ?? null, title)}
          extra={close ? <div className="tcd-extra">{close({ ...p, pending: true })}</div> : undefined} />
      ))}
    </div>
  );
}

function RunCard({ v, live }: { v: any; live: ReturnType<typeof useLiveRun> }) {
  const cur = v.current;
  const start = v.start ?? 100, goal = v.goal ?? 1000;
  const st = v.score?.streak;
  return (
    <section className="panel panel-hero p-4 sm:p-6" aria-label="Current run">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="font-display text-sm font-semibold text-accent">Run #{cur.run}</div>
        <div className="text-xs text-mute">started {fmtDate(cur.started_at)} · {cur.trades} trades{st?.n ? ` · streak ${st.n}${st.kind === "win" ? "W" : "L"}` : ""}</div>
      </div>
      <div className="mt-2 flex flex-wrap items-end gap-x-6 gap-y-1">
        <div className={`num text-4xl font-bold tracking-tight sm:text-5xl ${isNum(live.balance) && live.balance < start ? "text-bear" : "text-accent"} drop-shadow-[0_0_18px_rgb(var(--accent)/0.35)]`}>{usd(live.balance)}</div>
        <div className="num pb-1 text-sm text-mute">peak <span className="font-semibold text-text">{usd(isNum(live.balance) && isNum(cur.peak) ? Math.max(cur.peak, live.balance) : cur.peak)}</span></div>
      </div>
      <div className="mx-auto mt-3 max-w-4xl"><AscentJourney start={start} goal={goal} balance={live.balance} reached={!!cur.goal_reached_at} /></div>
      <div className="mt-2"><Progress bal={live.balance} start={start} goal={goal} /></div>
      {cur.goal_reached_at && (
        <div className="mt-2 inline-flex items-center gap-1.5 rounded-full border border-bull/40 bg-bull/10 px-2.5 py-0.5 text-xs font-semibold text-bull">
          ✓ {usd(goal, 0)} reached {fmtDate(cur.goal_reached_at)}{isNum(live.balance) ? ` · ${(live.balance / start).toFixed(1)}x` : ""}
        </div>
      )}
      <div className="mt-4 space-y-2">
        <SlotsLine cur={cur} />
        <Trades cur={cur} live={live} empty="Waiting for a fresh grade-A call." />
      </div>
    </section>
  );
}

/** Balance curve of one run (realised balance after each trade), log scale from $1 to above $1,000, with the $100
 *  start and $1,000 goal lines (a log scale shows a $100 -> $30 drop and a $300 -> $900 climb at their true weight). */
function BalanceCurve({ pts, start, goal, liveBal, floor = 1 }: { pts: number[][]; start: number; goal?: number; liveBal?: number | null; floor?: number }) {
  const ys = [...pts.map((p) => p[1]), ...(isNum(liveBal) ? [liveBal] : [])];
  if (ys.length < 2) return <p className="py-10 text-center text-sm text-mute">No trades in this run yet.</p>;
  const L = (q: number) => Math.log10(Math.max(floor, q));
  const w = 600, h = 180, top = Math.max(goal ? L(goal) + 0.12 : L(start) + 0.3, ...ys.map((q) => L(q) + (goal ? 0 : 0.08))), bot = Math.min(L(start) - (goal ? 0.6 : 0.2), ...ys.map(L)) - 0.05;
  const x = (i: number) => (i / (ys.length - 1)) * w, y = (q: number) => h - ((L(q) - bot) / (top - bot)) * h;
  const d = ys.map((q, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(q).toFixed(1)}`).join("");
  const mark = (q: number, cls: string, label: string) => (
    <span className={`num pointer-events-none absolute right-1 text-xs ${cls}`} style={{ top: `calc(${(y(q) / h) * 100}% - 14px)` }}>{label}</span>
  );
  return (
    <div className="relative">
      <svg viewBox={`0 0 ${w} ${h}`} className="h-44 w-full sm:h-52" preserveAspectRatio="none" role="img" aria-label="Balance curve of the run">
        <defs><PnlGradients id="rich" y0={y(start)} top={0} bottom={h} /></defs>
        {goal ? <line x1="0" x2={w} y1={y(goal)} y2={y(goal)} stroke="rgb(var(--accent))" strokeOpacity="0.5" strokeDasharray="5 5" vectorEffect="non-scaling-stroke" /> : null}
        <line x1="0" x2={w} y1={y(start)} y2={y(start)} stroke="currentColor" className="text-glass/25" strokeDasharray="3 5" vectorEffect="non-scaling-stroke" />
        <path d={`${d}L${w},${y(start).toFixed(1)}L0,${y(start).toFixed(1)}Z`} fill="url(#rich-f)" />
        <path d={d} fill="none" stroke="url(#rich-s)" strokeWidth="2.8" vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
      </svg>
      {goal ? mark(goal, "text-accent", usd(goal, 0)) : null}
      {mark(start, "text-mute", usd(start, start < 100 ? 2 : 0))}
    </div>
  );
}

function ResultTag({ r }: { r: any }) {
  const cls = r.result === "SUCCESS" ? "bg-bull/15 text-bull" : r.result === "FAIL" ? "bg-bear/15 text-bear"
    : r.result === "STOPPED" ? "bg-glass/[0.08] text-text" : "bg-accent/15 text-accent";
  const txt = r.result === "SUCCESS" ? "Success" : r.result === "FAIL" ? (REASON[r.reason] ?? "Fail")
    : r.result === "STOPPED" ? `Stopped · ${isNum(r.end_balance) && isNum(r.start_balance) && r.start_balance ? `${(r.end_balance / r.start_balance).toFixed(1)}x` : ""}` : "Running";
  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      <span className={`whitespace-nowrap rounded px-1.5 py-0.5 text-xs font-semibold ${cls}`}>{txt}</span>
      {r.goal_reached_at && r.result !== "SUCCESS" && <span className="whitespace-nowrap rounded bg-bull/15 px-1.5 py-0.5 text-xs font-semibold text-bull" title="Reached 10x its start">10x ✓</span>}
    </span>
  );
}

const esc = (t: string) => t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const coinName = (s: unknown) => (String(s ?? "").startsWith("PAXG") ? "GOLD" : base(String(s ?? "")));
const NOTE = "Demo on our public grade-A calls, up to 5 trades at once. Virtual money, no real orders. Not financial advice.";

/** Share image: a 1080 x 1080 picture drawn in the browser. Download it, or (v2.63) post it to the Telegram channel. */
function ShareSheet({ label, file, kind, caption, draw, onClose }: {
  label: string; file: string; kind: string; caption: string; draw: (cv: HTMLCanvasElement) => Promise<void>; onClose: () => void;
}) {
  const [busy, setBusy] = useState(true);
  const [msg, setMsg] = useState<string | null>(null);
  const [sent, setSent] = useState(false);
  const cv = useRef<HTMLCanvasElement>(null);
  const ref = useFocusTrap(true, onClose);
  useEffect(() => { let on = true; (async () => { await new Promise((r) => setTimeout(r, 0)); if (cv.current) await draw(cv.current); if (on) setBusy(false); })(); return () => { on = false; }; }, [draw]);
  const post = async () => {
    if (!cv.current) return;
    setBusy(true); setMsg("Posting on the next engine run (within 5 min)…");
    try { await postToTelegram(cv.current, caption, kind); setMsg("Posted to the Telegram channel."); setSent(true); }
    catch (e: any) { setMsg(`Not posted: ${e?.message ?? e}`); }
    setBusy(false);
  };
  return createPortal(
    <div className="fixed inset-0 z-[70] flex items-end justify-center bg-black/70 p-0 backdrop-blur-sm sm:items-center sm:p-4" onClick={onClose}>
      <div ref={ref} role="dialog" aria-modal="true" aria-label={label} onClick={(e) => e.stopPropagation()}
        className="panel popover animate-in max-h-[100dvh] w-full max-w-lg overflow-y-auto rounded-b-none p-4 pb-[calc(1rem+env(safe-area-inset-bottom))] sm:rounded-2xl">
        <canvas ref={cv} data-hesper-card className="aspect-square w-full rounded-xl border border-glass/10" aria-label={label} />
        <p className="mt-2 text-xs text-mute" role="status">{msg ?? "Nothing is posted until you press Post to Telegram."}</p>
        <div className="mt-3 flex flex-wrap justify-end gap-2">
          <button type="button" className="btn btn-sm" onClick={onClose}>Close</button>
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => cv.current && download(cv.current, file)}>Download PNG</button>
          <button type="button" className="btn btn-sm btn-primary" disabled={busy || sent} onClick={() => void post()}>{sent ? "Posted" : "Post to Telegram"}</button>
        </div>
      </div>
    </div>, document.body);
}

type ShareReq = { label: string; file: string; kind: string; caption: string; draw: (cv: HTMLCanvasElement) => Promise<void> };

/** A closed trade -> share request. */
function tradeShare(title: string, t: any): ShareReq {
  const side = t.side > 0 ? "LONG" : "SHORT";
  const cap = `<b>${esc(title)} · run #${t.run}</b>\n${esc(coinName(t.symbol))} ${side} ${Math.round(t.leverage)}x closed ${esc(signedUsd(t.pnl))} (${esc(pct(t.roi_pct, 0))} on margin, ${esc(String(t.exit_reason ?? ""))}).\nBalance ${esc(usd(t.balance_before))} → ${esc(usd(t.balance_after))}.\n<i>${NOTE}</i>`;
  return { label: `${title} trade image`, file: `${title.toLowerCase().replace(/\s+/g, "-")}-run-${t.run}-${coinName(t.symbol).toLowerCase()}.png`, kind: "challenge_trade",
    caption: cap, draw: (cv) => drawTradeCard(cv, title, t) };
}

/** A run (finished or running) -> share request. */
function runShare(title: string, r: any, curve: number[][], liveBal?: number | null): ShareReq {
  const start = r.start_balance ?? 100;
  const end = r.result === "RUNNING" ? liveBal : r.end_balance;
  const how = r.result === "RUNNING" ? "still running" : (REASON[r.reason] ?? r.result ?? "").toLowerCase();
  const cap = `<b>${esc(title)} · run #${r.run}</b> (${esc(how)})\nStart ${esc(money(start))} · peak ${esc(money(r.peak))}${isNum(end) ? ` · ${r.result === "RUNNING" ? "now" : "end"} ${esc(money(end))}` : ""}\n${r.trades} trades, ${r.wins ?? 0} wins, lasted ${esc(lasted((r.ended_at ?? Date.now()) - r.started_at))}.\n<i>${NOTE}</i>`;
  return { label: `${title} run image`, file: `${title.toLowerCase().replace(/\s+/g, "-")}-run-${r.run}.png`, kind: "challenge_run", caption: cap,
    draw: (cv) => drawRunCard(cv, title, { ...r, end_balance: end }, curve) };
}

function ShareBtn({ req, small = false }: { req: () => ShareReq; small?: boolean }) {
  const [open, setOpen] = useState<ShareReq | null>(null);
  return (
    <>
      <button type="button" className={small ? "tap-h rounded px-1.5 text-xs text-accent hover:underline" : "btn btn-sm"} onClick={() => setOpen(req())}
        aria-label={small ? "Share" : undefined}>Share</button>
      {open && <ShareSheet {...open} onClose={() => setOpen(null)} />}
    </>
  );
}

function Share({ v, balance }: { v: any; balance: number | null }) {
  return <ShareBtn req={() => {
    const cur = v.current ?? {};
    const start = cur.start_balance ?? v.start ?? 100;
    const cap = `<b>Hesper Challenge · run #${cur.run}</b>\nBalance ${esc(usd(balance ?? cur.balance))} from ${esc(usd(start, 0))} after ${cur.trades ?? 0} trades.\n<i>${NOTE}</i>`;
    return { label: "Hesper Challenge share image", file: `hesper-challenge-run-${cur.run ?? 0}.png`, kind: "challenge_hesper", caption: cap,
      draw: (cv) => drawHesperCard(cv, v, balance) };
  }} />;
}

/** Admin switch: the challenge for the admin only, or view-only for active members too (never public). Asks first. */
/** Admin: stop the current run now (open trade closed at the engine's price); the record is kept. Asks first. */
function StopRun({ run, onDone, job = "hesper_new_run", label = "Stop run" }: { run: number; onDone: () => void; job?: string; label?: string }) {
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const ref = useFocusTrap(ask, () => setAsk(false));
  const go = async () => {
    setAsk(false); setBusy(true); setMsg("Stopping…");
    try {
      const j = await queueJob(job, { run });
      const r: any = await j.done;
      setMsg(r?.stopped_run ? `Run #${r.stopped_run} stopped at ${usd(r.final_balance)} (${Number(r.multiple).toFixed(1)}x).` : "Stopped.");
      onDone();
    } catch (e: any) { setMsg(`Not stopped: ${e?.message ?? e}`); }
    setBusy(false);
  };
  return (
    <div className="flex flex-wrap items-center gap-2">
      <button type="button" className="btn btn-sm" disabled={busy} onClick={() => setAsk(true)}>{label}</button>
      {msg && <span className="text-xs text-mute" role="status">{msg}</span>}
      {ask && createPortal(
        <div className="fixed inset-0 z-[70] flex items-end justify-center bg-black/70 p-0 backdrop-blur-sm sm:items-center sm:p-4" onClick={() => setAsk(false)}>
          <div ref={ref} role="alertdialog" aria-modal="true" aria-label="Stop this run" onClick={(e) => e.stopPropagation()}
            className="panel popover animate-in w-full max-w-md rounded-b-none p-5 pb-[calc(1.25rem+env(safe-area-inset-bottom))] sm:rounded-2xl sm:pb-5">
            <h2 className="text-base font-semibold">{label} #{run}?</h2>
            <p className="mt-2 text-sm text-mute">An open trade closes at the engine's price. The run and its record are kept.</p>
            <div className="mt-4 flex justify-end gap-2">
              <button type="button" className="btn btn-sm" onClick={() => setAsk(false)}>Cancel</button>
              <button type="button" className="btn btn-sm btn-primary" onClick={() => void go()}>{label}</button>
            </div>
          </div>
        </div>, document.body)}
    </div>
  );
}

/** Admin: start the next run with a chosen amount (USDT, virtual). */
function StartRun({ onDone, last, job = "hesper_start_run", min = 10, label = "Start new run" }: { onDone: () => void; last?: number; job?: string; min?: number; label?: string }) {
  const [amount, setAmount] = useState(String(last ?? 100));
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const n = Number(amount);
  const ok = isNum(n) && n >= min && n <= 1_000_000;
  const go = async () => {
    setBusy(true); setMsg("Starting…");
    try {
      const j = await queueJob(job, { amount: n });
      const r: any = await j.done;
      setMsg(r?.run ? `Run #${r.run} started with ${money(r.start_balance)}.` : "Started.");
      onDone();
    } catch (e: any) { setMsg(`Not started: ${e?.message ?? e}`); }
    setBusy(false);
  };
  return (
    <div className="flex flex-wrap items-end gap-2">
      <label className="text-sm text-mute">Starting amount (USDT)
        <input className="input mt-1 block w-36" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} aria-label="Starting amount in USDT" />
      </label>
      <button type="button" className="btn btn-primary" disabled={busy || !ok} onClick={() => void go()}>{label}</button>
      {msg && <span className="text-xs text-mute" role="status">{msg}</span>}
    </div>
  );
}

function Visibility() {
  const vis = useHesperVisibility();
  const [ask, setAsk] = useState<"admin" | "members" | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const ref = useFocusTrap(!!ask, () => setAsk(null));
  const save = async (to: "admin" | "members") => {
    setMsg(null);
    try { await setHesperVisibility(to); setMsg(to === "members" ? "Members can see it now." : "Only you can see it now."); }
    catch (e: any) { setMsg(`Not saved: ${e?.message ?? e}`); }
  };
  return (
    <div className="flex flex-wrap items-center gap-2" data-hesper-visibility={vis}>
      <span className="text-xs text-mute">Who can see it</span>
      <span className="inline-flex rounded-xl border border-glass/10 p-1" role="radiogroup" aria-label="Who can see the Hesper challenge">
        {(["admin", "members"] as const).map((k) => (
          <button key={k} type="button" role="radio" aria-checked={vis === k} onClick={() => vis !== k && setAsk(k)}
            className={`tap-h rounded-lg px-3 py-1 text-sm ${vis === k ? "bg-accent font-semibold text-ink" : "text-mute hover:text-text"}`}>{k === "admin" ? "Admin only" : "Members too"}</button>
        ))}
      </span>
      {msg && <span className="text-xs text-mute" role="status">{msg}</span>}
      {ask && createPortal(
        <div className="fixed inset-0 z-[70] flex items-end justify-center bg-black/70 p-0 backdrop-blur-sm sm:items-center sm:p-4" onClick={() => setAsk(null)}>
          <div ref={ref} role="alertdialog" aria-modal="true" aria-label="Who can see it" onClick={(e) => e.stopPropagation()}
            className="panel popover animate-in w-full max-w-md rounded-b-none p-5 pb-[calc(1.25rem+env(safe-area-inset-bottom))] sm:rounded-2xl sm:pb-5">
            <h2 className="text-base font-semibold">{ask === "members" ? "Show the Hesper challenge to members?" : "Hide it from members?"}</h2>
            <p className="mt-2 text-sm text-mute">{ask === "members"
              ? "Active members see it view-only on Results as “Hesper Challenge”. No share button, no admin controls."
              : "Only you will see it. Members lose access at once."}</p>
            <div className="mt-4 flex justify-end gap-2">
              <button type="button" className="btn btn-sm" onClick={() => setAsk(null)}>Cancel</button>
              <button type="button" className="btn btn-sm btn-primary" onClick={() => { const to = ask; setAsk(null); void save(to); }}>{ask === "members" ? "Show to members" : "Admin only"}</button>
            </div>
          </div>
        </div>, document.body)}
    </div>
  );
}

/** Closed trades of a run, newest first (25, then "Show all"). Admin: a Share link per trade. */
function TradesSection({ trades, sc, share, title = "Hesper Challenge" }: { trades: any[]; sc: any; share?: (t: any) => ShareReq; title?: string }) {
  const rows = useMemo(() => trades.map((t) => closedView(t, title)), [trades, title]);
  const byId = useMemo(() => new Map(trades.map((t) => [String(t.id), t])), [trades]);
  return (
    <TradeList rows={rows} title="Completed trades" right={`${sc.trades ?? trades.length} total · ${sc.wins ?? 0} won`} empty="No closed trades yet."
      rowExtra={share ? (r) => <div className="tcd-extra flex justify-end"><ShareBtn req={() => share(byId.get(r.id))} /></div> : undefined} />
  );
}

// ---- v2.63 Last Stand: a second all-in run inside the Hesper Challenge, any start, admin close, until liquidation ----

/** Admin: close the Last Stand trade now at the engine's price, all of it or half. Only this run's trade: the call, the
 *  main run and everyone else's trades are untouched. Asks first. */
function CloseTrade({ open, pending, onDone }: { open: any; pending: any; onDone: () => void }) {
  const [ask, setAsk] = useState<0.5 | 1 | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const ref = useFocusTrap(ask != null, () => setAsk(null));
  const go = async (f: 0.5 | 1) => {
    setAsk(null); setBusy(true); setMsg("Closing on the next engine run (within 5 min)…");
    try {
      const j = await queueJob("laststand_close", open?.all ? { fraction: 1 } : { fraction: f, id: (open ?? pending)?.id });
      const r: any = await j.done;
      setMsg(r?.cancelled_order ? "Entry order cancelled." : r?.closed === "half" ? `Half closed, ${signedUsd(r.pnl)}. The rest stays open.`
        : r?.closed ? `Closed, ${signedUsd(r.pnl)}. Balance ${usd(r.balance)}.` : "Done.");
      onDone();
    } catch (e: any) { setMsg(`Not closed: ${e?.message ?? e}`); }
    setBusy(false);
  };
  const what = open?.all ? "every open trade" : open ? `${coinName(open.symbol)} ${sideTxt(open.side)}` : pending ? `${coinName(pending.symbol)} entry order` : "";
  return (
    <div className="flex flex-wrap items-center gap-2">
      {open && !open.all && <button type="button" className="btn btn-sm" disabled={busy} onClick={() => setAsk(0.5)}>Close 50%</button>}
      <button type="button" className="btn btn-sm btn-danger" disabled={busy} onClick={() => setAsk(1)}>{open?.all ? "Close all trades" : open ? "Close" : "Cancel order"}</button>
      {msg && <span className="text-xs text-mute" role="status">{msg}</span>}
      {ask != null && createPortal(
        <div className="fixed inset-0 z-[70] flex items-end justify-center bg-black/70 p-0 backdrop-blur-sm sm:items-center sm:p-4" onClick={() => setAsk(null)}>
          <div ref={ref} role="alertdialog" aria-modal="true" aria-label="Close the Last Stand trade" onClick={(e) => e.stopPropagation()}
            className="panel popover animate-in w-full max-w-md rounded-b-none p-5 pb-[calc(1.25rem+env(safe-area-inset-bottom))] sm:rounded-2xl sm:pb-5">
            <h2 className="text-base font-semibold">{!open ? `Cancel the ${what}?` : open.all ? "Close every open trade?" : ask === 1 ? `Close all of ${what}?` : `Close half of ${what}?`}</h2>
            <p className="mt-2 text-sm text-mute">{!open ? "The money goes back to the balance and the run waits for the next call."
              : ask === 1 ? "The trade closes at the engine's price. The run goes on with the next grade-A call."
              : "Half of what is still open closes at the engine's price. The rest keeps its stop and targets."} Only this Last Stand trade changes.</p>
            <div className="mt-4 flex justify-end gap-2">
              <button type="button" className="btn btn-sm" onClick={() => setAsk(null)}>Keep it</button>
              <button type="button" className="btn btn-sm btn-primary" onClick={() => void go(ask)}>{!open ? "Cancel order" : open.all ? "Close all trades" : ask === 1 ? "Close" : "Close 50%"}</button>
            </div>
          </div>
        </div>, document.body)}
    </div>
  );
}

/** How far the price is from the liquidation price: the number a run lives or dies by. */
function LiqMeter({ o, px }: { o: any; px: number | null }) {
  const d = liqDistance(o, px);
  if (d == null) return null;
  const p = Math.max(0, Math.min(1, d / 10));
  const cls = d < 2 ? "bg-bear" : d < 5 ? "bg-accent" : "bg-bull";
  return (
    <div className="ls-liq" aria-label={`Liquidation ${d.toFixed(1)}% away`}>
      <div className="flex items-baseline justify-between gap-3 text-xs">
        <span className="text-mute">Distance to liquidation</span>
        <span className={`num text-sm font-semibold ${d < 2 ? "text-bear" : "text-text"}`}>{d.toFixed(1)}%</span>
      </div>
      <div className="mt-1.5 h-2 overflow-hidden rounded-full bg-glass/[0.08]" role="meter" aria-valuemin={0} aria-valuemax={10} aria-valuenow={Math.round(d * 10) / 10}>
        <div className={`h-full rounded-full ${cls} transition-[width] duration-700`} style={{ width: `${Math.max(2, p * 100)}%` }} />
      </div>
      <div className="num mt-1 flex justify-between text-xs text-mute"><span>liquidation {fmtPrice(o.liq)}</span><span>price {fmtPrice(px)}</span></div>
    </div>
  );
}

function LastStandPanel({ v, owner, reload }: { v: any; owner: boolean; reload: () => void }) {
  const cur = v.current;
  const live = useLiveRun(cur);
  const runs: any[] = v.runs ?? [];
  const trades: any[] = v.trades ?? [];
  const sc = v.score ?? {};
  const [pick, setPick] = useState<number | null>(null);
  const shown = pick ?? cur?.run ?? runs[0]?.run;
  const curve = useMemo(() => (v.curves ?? {})[String(shown)] ?? [], [v, shown]);
  const start = cur?.start_balance ?? v.start ?? 10;
  const mult = isNum(live.balance) && start ? live.balance / start : null;
  const last = runs.find((r) => r.result !== "RUNNING");
  const longest = runs.reduce<any>((a, r) => { const ms = (r.ended_at ?? Date.now()) - r.started_at; return !a || ms > a.ms ? { run: r.run, ms } : a; }, null);
  const bestMult = runs.reduce<any>((a, r) => { const m = r.start_balance ? r.peak / r.start_balance : 0; return !a || m > a.m ? { run: r.run, m } : a; }, null);
  const bestTrade = trades.reduce<any>((a, t) => (!a || t.pnl > a.pnl ? t : a), null);
  const lsShare = (): ShareReq => ({
    label: "Last Stand share image", file: `last-stand-run-${cur?.run ?? 0}.png`, kind: "challenge_laststand",
    caption: `<b>Last Stand · run #${cur?.run}</b>\nFrom ${esc(cents(start))}, up to 5 trades at once. Now ${esc(cents(live.balance))}${mult != null ? ` (${mult.toFixed(2)}x)` : ""} after ${cur?.trades ?? 0} trades, alive ${esc(lasted(Date.now() - (cur?.started_at ?? Date.now())))}.\n<i>${NOTE}</i>`,
    draw: (cv) => drawLastStandCard(cv, v, live.balance, live.px),
  });
  return (
    <div className="space-y-4">
      {!cur && (
        <section className="panel panel-hero p-4 sm:p-6" aria-label="Last Stand">
          <div className="font-display text-lg font-semibold">Last Stand</div>
          <p className="mt-1 max-w-2xl text-sm text-mute">One account on every fresh grade-A call: up to 5 trades at once, each risking a fixed share of the balance at its stop. It starts from any amount and keeps going until it is wiped out.</p>
          {last && (
            <p className="num mt-3 text-sm">
              Run #{last.run} <span className={last.result === "FAIL" ? "text-bear" : "text-text"}>{(REASON[last.reason] ?? last.result).toLowerCase()}</span> at {cents(last.end_balance)} after {last.trades} trades
              · peak {cents(last.peak)} · lasted {dur((last.ended_at ?? 0) - last.started_at)}
            </p>
          )}
          {owner ? <div className="mt-4"><StartRun onDone={reload} last={v.start ?? 10} job="laststand_start" min={v.min_start ?? 5} label={last ? "Start next run" : "Start Last Stand"} /></div>
            : <p className="mt-3 text-sm text-mute">{last ? "The next run starts soon." : "Not started yet."}</p>}
        </section>
      )}
      {cur && (
        <section className="panel panel-hero ls-hero p-4 sm:p-6" aria-label="Current Last Stand run">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <div className="font-display text-sm font-semibold text-accent">Last Stand · run #{cur.run}</div>
            <div className="text-xs text-mute">started {fmtDate(cur.started_at)} · {cur.trades} trades · alive {lasted(Date.now() - cur.started_at)}</div>
          </div>
          <div className="mt-2 flex flex-wrap items-end gap-x-6 gap-y-1">
            <div className={`num text-4xl font-bold tracking-tight sm:text-5xl ${isNum(live.balance) && live.balance < start ? "text-bear" : "text-accent"}`}>{cents(live.balance)}</div>
            <div className="num pb-1 text-sm text-mute">
              <span className={`font-semibold ${mult != null && mult < 1 ? "text-bear" : "text-text"}`}>{mult != null ? `${mult.toFixed(mult < 10 ? 2 : 1)}x` : "—"}</span> the {cents(start)} start
              · peak <span className="font-semibold text-text">{cents(isNum(live.balance) && isNum(cur.peak) ? Math.max(cur.peak, live.balance) : cur.peak)}</span>
            </div>
          </div>
          <div className="mx-auto mt-3 max-w-4xl"><SingularityJourney start={start} goal={start * 10} balance={live.balance} /></div>
          <div className="mt-4 space-y-2">
            <SlotsLine cur={cur} />
            <Trades cur={cur} live={live} liq title="Last Stand" empty="Flat. The next fresh grade-A call is taken." close={owner ? (o) => <CloseTrade open={o.pending ? null : o} pending={o.pending ? o : null} onDone={reload} /> : undefined} />
          </div>
          {owner && (
            <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
              {opensOf(cur).length > 1 ? <CloseTrade open={{ all: true }} pending={null} onDone={reload} /> : <span />}
              <div className="flex flex-wrap items-center gap-2">
                <ShareBtn req={lsShare} />
                <StopRun run={cur.run} onDone={reload} job="laststand_stop" label="End run" />
              </div>
            </div>
          )}
        </section>
      )}
      {(cur || runs.length > 0) && (
        <>
          <div className="panel rich-facts grid grid-cols-2 p-0 sm:grid-cols-3 lg:grid-cols-6">
            <Tile k="Runs" v={String(sc.runs ?? 0)} sub={cur ? `now #${cur.run}` : "none running"} />
            <Tile k="Liquidated" v={String(sc.liquidations ?? 0)} cls="text-bear" sub={`${sc.busted ?? 0} busted · ${sc.stopped ?? 0} ended`} />
            <Tile k="Best peak" v={bestMult ? `${bestMult.m.toFixed(bestMult.m < 10 ? 2 : 1)}x` : "—"} cls="text-accent" sub={bestMult ? `run #${bestMult.run}` : undefined} />
            <Tile k="Longest alive" v={longest ? lasted(longest.ms) : "—"} sub={longest ? `run #${longest.run}` : undefined} />
            <Tile k="Trades" v={String(sc.trades ?? 0)} sub={`${sc.wins ?? 0} wins`} />
            <Tile k="Best trade" v={bestTrade ? signedUsd(bestTrade.pnl) : "—"} cls={tone(bestTrade?.pnl)} sub={bestTrade ? `${coinName(bestTrade.symbol)} · run #${bestTrade.run}` : undefined} />
          </div>

          <section className="panel p-4" aria-label="Balance curve">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <h2 className="label">Balance</h2>
              <select className="input h-8 !w-auto py-0 pr-8 text-sm" value={shown} onChange={(e) => setPick(Number(e.target.value))} aria-label="Run">
                {runs.filter((r) => (v.curves ?? {})[String(r.run)]).map((r) => (
                  <option key={r.run} value={r.run}>Run #{r.run}{r.run === cur?.run ? " (now)" : ` · ${(REASON[r.reason] ?? r.result).toLowerCase()}`}</option>
                ))}
              </select>
            </div>
            <BalanceCurve pts={curve} start={(runs.find((r) => r.run === shown) ?? {}).start_balance ?? start} floor={0.01}
              liveBal={shown === cur?.run ? live.balance : null} />
          </section>

          <section className="panel p-0" aria-label="Runs">
            <h2 className="label px-4 pt-4">Runs</h2>
            <div className="relative mt-2 overflow-x-auto">
              <table className="w-full text-sm">
                <thead><tr className="text-left text-xs text-mute">
                  <th className="py-2 pl-4 pr-2 font-semibold">Run</th><th className="px-2 py-2 font-semibold">Result</th>
                  <th className="px-2 py-2 text-right font-semibold">Start</th><th className="px-2 py-2 text-right font-semibold">Peak</th>
                  <th className="py-2 pl-2 pr-4 text-right font-semibold sm:pr-2">End</th>
                  <th className="hidden px-2 py-2 text-right font-semibold sm:table-cell">Trades</th>
                  <th className="hidden px-4 py-2 text-right font-semibold sm:table-cell">Lasted</th>
                  {owner && <th className="py-2 pr-3"><span className="sr-only">Share</span></th>}
                </tr></thead>
                <tbody>
                  {runs.map((r) => (
                    <tr key={r.run} className="border-t border-glass/[0.06]">
                      <td className="num py-2 pl-4 pr-2 font-semibold">#{r.run}</td>
                      <td className="px-2 py-2"><ResultTag r={r} /></td>
                      <td className="num px-2 py-2 text-right">{cents(r.start_balance)}</td>
                      <td className="num px-2 py-2 text-right text-accent">{cents(r.peak)}</td>
                      <td className="num py-2 pl-2 pr-4 text-right sm:pr-2">{cents(r.result === "RUNNING" ? (r.run === cur?.run ? live.balance : null) : r.end_balance)}</td>
                      <td className="num hidden px-2 py-2 text-right sm:table-cell">{r.trades}</td>
                      <td className="num hidden px-4 py-2 text-right text-mute sm:table-cell">{lasted((r.ended_at ?? Date.now()) - r.started_at)}</td>
                      {owner && <td className="py-2 pr-3 text-right"><ShareBtn small req={() => runShare("Last Stand", r, (v.curves ?? {})[String(r.run)] ?? [], r.run === cur?.run ? live.balance : null)} /></td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <TradesSection title="Last Stand" trades={trades} sc={sc} share={owner ? (t) => tradeShare("Last Stand", t) : undefined} />
        </>
      )}
    </div>
  );
}

/** Admin: "Hesper Challenge" page with the visibility switch and Share. Members (Results tab, when the admin allows it):
 *  the same figures view-only as "Hesper Challenge". */
export default function Rich({ embedded = false }: { embedded?: boolean }) {
  const admin = useIsAdmin();
  const q = useApi<any>("/hesper");
  const v = q.data;
  const live = useLiveRun(v?.current);
  const runs: any[] = v?.runs ?? [];
  const curRun = v?.current?.run;
  const [pick, setPick] = useState<number | null>(null);
  const shown = pick ?? curRun ?? runs[0]?.run;
  const curve = useMemo(() => (v?.curves ?? {})[String(shown)] ?? [], [v, shown]);
  const sc = v?.score ?? {};
  const trades: any[] = v?.trades ?? [];
  const owner = admin && !embedded;
  const [params, setParams] = useSearchParams();
  const which: "hesper" | "laststand" = params.get("c") === "laststand" ? "laststand" : "hesper";
  const pickChallenge = (k: "hesper" | "laststand") => {
    const p = new URLSearchParams(params);
    if (k === "laststand") p.set("c", k); else p.delete("c");
    setParams(p, { replace: true });
  };
  const ls = v?.laststand;
  return (
    <div className="space-y-4">
      {owner ? (
        <PageHeader title="Hesper Challenge"
          actions={<><Visibility />{which === "hesper" && v?.current && <StopRun run={v.current.run} onDone={q.reload} />}{which === "hesper" && v?.current && <Share v={v} balance={live.balance} />}</>} />
      ) : embedded ? null : (
        <h2 className="text-lg font-semibold"><span className="text-accent">Hesper Challenge</span></h2>
      )}
      {(owner || ls?.started || ls?.runs?.length) && (
        <Segmented label="Challenge" value={which} onChange={pickChallenge} strong
          options={[["hesper", "Main run"], ["laststand", "Last Stand"]] as const} />
      )}
      {q.error && !v && <ErrorBox error={q.error} retry={q.reload} />}
      {!v && !q.error && <div className="skeleton h-64 rounded-xl" />}
      {v && which === "laststand" && <LastStandPanel v={ls ?? {}} owner={owner} reload={q.reload} />}
      {v && which === "hesper" && !v.current && (
        <section className="panel panel-hero flex flex-wrap items-end justify-between gap-4 p-4 sm:p-5" aria-label="No run in progress">
          <div>
            <div className="font-display text-base font-semibold">{v.idle ? "Stopped" : "Not started"}</div>
            <div className="text-sm text-mute">{v.idle ? "No run in progress." : "Starts with the next engine cycle."}</div>
          </div>
          {admin && !embedded && v.idle && <StartRun onDone={q.reload} last={v.start} />}
        </section>
      )}
      {v && which === "hesper" && (
        <>
          {v.current && <RunCard v={v} live={live} />}
          <div className="panel rich-facts grid grid-cols-2 p-0 sm:grid-cols-3 lg:grid-cols-6">
            <Tile k="Reached 10x" v={String(sc.milestones ?? sc.successes ?? 0)} cls="text-bull" />
            <Tile k="Failures" v={String(sc.failures ?? 0)} cls="text-bear" sub={`${sc.liquidations ?? 0} liquidated · ${sc.busted ?? 0} busted`} />
            <Tile k="Runs" v={String(sc.runs ?? 0)} sub={`${curRun ? `now #${curRun}` : "none running"}${sc.stopped ? ` · ${sc.stopped} stopped` : ""}`} />
            <Tile k="Best peak" v={usd(sc.best_peak?.peak, 0)} cls="text-accent" sub={sc.best_peak ? `run #${sc.best_peak.run}` : undefined} />
            <Tile k="Avg trades / run" v={isNum(sc.avg_trades_per_run) ? sc.avg_trades_per_run.toFixed(1) : "—"} sub="finished runs" />
            <Tile k="Fastest success" v={sc.fastest_success ? dur(sc.fastest_success.ms) : "—"} sub={sc.fastest_success ? `run #${sc.fastest_success.run} · ${sc.fastest_success.trades} trades` : "none yet"} />
          </div>

          <section className="panel p-4" aria-label="Balance curve">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <h2 className="label">Balance</h2>
              <select className="input h-8 !w-auto py-0 pr-8 text-sm" value={shown} onChange={(e) => setPick(Number(e.target.value))} aria-label="Run">
                {runs.filter((r) => (v.curves ?? {})[String(r.run)]).map((r) => (
                  <option key={r.run} value={r.run}>Run #{r.run}{r.run === curRun ? " (now)" : r.result === "SUCCESS" ? " · success" : r.result === "STOPPED" ? " · stopped" : " · fail"}</option>
                ))}
              </select>
            </div>
            <BalanceCurve pts={curve} start={v.start ?? 100} goal={v.goal ?? 1000} liveBal={shown === curRun ? live.balance : null} />
          </section>

          <section className="panel p-0" aria-label="Runs">
            <h2 className="label px-4 pt-4">Runs</h2>
            <div className="relative mt-2 overflow-x-auto">
              <table className="w-full text-sm">
                <thead><tr className="text-left text-xs text-mute">
                  <th className="py-2 pl-4 pr-2 font-semibold">Run</th><th className="px-2 py-2 font-semibold">Result</th>
                  <th className="px-2 py-2 text-right font-semibold">Trades</th><th className="px-2 py-2 text-right font-semibold">Peak</th>
                  <th className="py-2 pl-2 pr-4 text-right font-semibold sm:pr-2">End</th><th className="hidden px-2 py-2 font-semibold sm:table-cell">Best trade</th>
                  <th className="hidden px-4 py-2 text-right font-semibold sm:table-cell">Time</th>
                  {owner && <th className="py-2 pr-3"><span className="sr-only">Share</span></th>}
                </tr></thead>
                <tbody>
                  {runs.map((r) => (
                    <tr key={r.run} className="border-t border-glass/[0.06]">
                      <td className="num py-2 pl-4 pr-2 font-semibold">#{r.run}</td>
                      <td className="px-2 py-2"><ResultTag r={r} /></td>
                      <td className="num px-2 py-2 text-right">{r.trades}</td>
                      <td className="num px-2 py-2 text-right text-accent">{usd(r.peak, 0)}</td>
                      <td className="num py-2 pl-2 pr-4 text-right sm:pr-2">{money(r.result === "RUNNING" ? (r.run === curRun ? live.balance : null) : r.end_balance)}</td>
                      <td className="hidden px-2 py-2 sm:table-cell">{r.best_trade ? <span className="num"><span className="font-medium">{base(r.best_trade.symbol)}</span> <span className={tone(r.best_trade.pnl)}>{signedUsd(r.best_trade.pnl)}</span></span> : <span className="text-mute">—</span>}</td>
                      <td className="num hidden px-4 py-2 text-right text-mute sm:table-cell">{dur((r.ended_at ?? Date.now()) - r.started_at)}</td>
                      {owner && <td className="py-2 pr-3 text-right"><ShareBtn small req={() => runShare("Hesper Challenge", r, (v.curves ?? {})[String(r.run)] ?? [], r.run === curRun ? live.balance : null)} /></td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <TradesSection trades={trades} sc={sc} share={owner ? (t) => tradeShare("Hesper Challenge", t) : undefined} />
        </>
      )}
    </div>
  );
}
