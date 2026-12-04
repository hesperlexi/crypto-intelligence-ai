// One clear answer per coin: go long, go short, buy, sell or wait, at which prices, with what risk.
import { duration } from "./TradeCards";
import { SizeCalcButton } from "./SizeCalc";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { DASH, ago, base, fmtPctRaw, fmtPrice, fmtProb, isNum, slug, isGoldSignal } from "../lib/format";
import { useLive } from "../lib/live";
import { CoinAvatar } from "./Polish";
import { AiNote, CallStatusRow, RiskBadge } from "./SignalExtras";
import { AiTag } from "./ui";
import { Badge, Tile } from "./kit";
import { AdjustButton, AdjustHistory, adjustedPlan, UpdatedBadge } from "./SignalAdjust";
import { Explain, PLAIN, useIsPro } from "../lib/mode";
import { useIsAdmin } from "../lib/session";
import { TradeProgress, WhyChips } from "./Premium";
import SetupScore from "./SetupScore";
import ShareSignal from "./ShareSignal";
import WhySignal from "./WhySignal";

export type Market = "spot" | "futures";
type Tone = "bull" | "bear" | "wait";

interface Verdict { label: string; tone: Tone; headline: string }

/** Signal strength: A = strong (trend, AI and track record agree), B = moderate (AI-led, proven out-of-sample edge). */
/** v2.17: members see the grade, never a confidence % (the next-candle hit rate overstates). */
export const gradeWord = (g?: string | null) => (g === "A" ? "A · strong" : g === "B" ? "B · moderate" : g ?? "");

export function GradeBadge({ grade, small = false }: { grade?: string | null; small?: boolean }) {
  if (grade !== "A" && grade !== "B") return null;
  const a = grade === "A";
  return (
    <Badge tone={a ? "accent" : "text"} className={small ? "" : "px-2.5"}
      title={a ? "Strong signal: trend, AI models and their track record all agree" : "Moderate signal: AI-led call where the model's out-of-sample record shows an edge"}>
      {a ? "A · strong" : "B · moderate"}
    </Badge>
  );
}

export function verdictOf(r: any, market: Market): Verdict {
  const p = r?.plan;
  // v2.69 watch-only coin (silver): the engine's call is shown for study, never traded or counted (`side` stays 0)
  const w = r?.watch;
  if (w && p?.valid && (market === "futures" || w.side > 0)) {
    const long = w.side > 0;
    return { label: "WATCH", tone: long ? "bull" : "bear",   // the ▲ / ▼ arrow gives the side (a longer pill overlaps the price on phones)
      headline: `Watch only: the AI would go ${w.action === "LONG ON PULLBACK" ? "long after a small dip" : long ? "long" : "short"}` };
  }
  if (market === "futures") {
    if (r?.side > 0 && p?.valid) return r.action === "LONG ON PULLBACK"
      ? { label: "LONG ON PULLBACK", tone: "bull", headline: "Wait for a small dip, then open a LONG" }
      : { label: "GO LONG", tone: "bull", headline: "Open a LONG position" };
    if (r?.side < 0 && p?.valid) return { label: "GO SHORT", tone: "bear", headline: "Open a SHORT position" };
    return { label: "WAIT", tone: "wait", headline: "No trade right now" };
  }
  const d = r?.decision ?? "";
  if (d === "BUY") return { label: "BUY", tone: "bull", headline: "Buy now, inside the entry zone" };
  if (d === "BUY ON PULLBACK") return { label: "BUY ON DIP", tone: "bull", headline: "Wait for a small dip, then buy" };
  if (d === "SELL") return { label: "SELL / STAY OUT", tone: "bear", headline: "Take profit or stay out — no new buys" };
  return { label: "WAIT", tone: "wait", headline: "No trade right now" };
}

const TONE = {
  bull: { pill: "bg-bull text-ink", ring: "border-bull/45", soft: "bg-bull/10", text: "text-bull" },
  bear: { pill: "bg-bear text-white", ring: "border-bear/45", soft: "bg-bear/10", text: "text-bear" },
  wait: { pill: "bg-glass/15 text-text", ring: "border-glass/15", soft: "bg-glass/[0.04]", text: "text-mute" },
} as const;

const pct = (a: number, b: number) => (isNum(a) && isNum(b) && b ? (a / b - 1) * 100 : null);

function entryStatus(side: "LONG" | "SHORT", px: number, zone: [number, number]) {
  const [lo, hi] = [Math.min(zone[0], zone[1]), Math.max(zone[0], zone[1])];
  if (!isNum(px)) return null;
  if (px >= lo && px <= hi) return { ok: true, text: "Price is inside the entry zone now" };
  if (side === "LONG") return px > hi ? { ok: false, text: `Price is above the zone: wait for ${fmtPrice(hi)} or lower` } : { ok: false, text: `Price dipped below the zone: wait for it to recover to ${fmtPrice(lo)}` };
  return px < lo ? { ok: false, text: `Price is below the zone: wait for ${fmtPrice(lo)} or higher` } : { ok: false, text: `Price rose above the zone: wait for it to fall back to ${fmtPrice(hi)}` };
}

/** Plain-text version of the plan, for copying into notes or an exchange. */
function planText(r: any, market: Market, v: Verdict, plan: any) {
  const parts = [`${r.symbol} ${market === "futures" ? "futures" : "spot"} · ${String(r.timeframe ?? "").toUpperCase()} · ${v.label}`];
  if (plan) {
    parts.push(`Entry ${fmtPrice(plan.entry_zone?.[0])}–${fmtPrice(plan.entry_zone?.[1])} (${plan.recorded ? "recorded" : "ideal"} ${fmtPrice(plan.entry)})`);
    parts.push(`Stop-loss ${fmtPrice(plan.stop)}`);
    parts.push((plan.targets ?? []).map((t: any) => `${t.name} ${fmtPrice(t.price)}`).join(", "));
    if (market === "futures" && plan.suggested_leverage) parts.push(plan.leverage_policy
      ? `Leverage ${plan.suggested_leverage}x, chosen by engine (10–50x; liquidation ${fmtPrice(plan.liquidation_at_suggested)})`
      : `Leverage ${plan.suggested_leverage}x (liquidation ${fmtPrice(plan.liquidation_at_suggested)})`);
  }
  parts.push(`${r.grade ? `Grade ${gradeWord(r.grade)} · ` : ""}Crypto Intelligence AI · not financial advice`);
  return parts.join("\n");
}

export default function TradeCall({ r, market, m, compact = false }: { r: any; market: Market; m?: any; compact?: boolean }) {
  const { tickers } = useLive();
  const nav = useNavigate();
  const pro = useIsPro();
  const admin = useIsAdmin();
  const [copied, setCopied] = useState(false);
  const [more, setMore] = useState(() => { try { return localStorage.getItem("cia-sc-details") === "1"; } catch { return false; } });
  const flipMore = () => setMore((v) => { try { localStorage.setItem("cia-sc-details", v ? "0" : "1"); } catch { /* ignore */ } return !v; });
  if (!r) return null;
  const px = tickers[r.symbol]?.last ?? r.price;
  const v = verdictOf(r, market);
  const t = TONE[v.tone];
  // an open call the admin adjusted: the card shows the stop / TP1 now in force (history below the status)
  const call = r.call;
  const raw = adjustedPlan(r.plan, call);
  // spot never shorts: a short plan has no spot meaning
  const plan = raw && (market === "futures" || raw.side === "LONG") ? raw : null;
  const active = v.tone !== "wait" && !!plan && (market === "futures" || v.tone === "bull");
  const side: "LONG" | "SHORT" = plan?.side === "SHORT" ? "SHORT" : "LONG";
  const status = active && plan?.entry_zone ? entryStatus(side, px, plan.entry_zone) : null;
  const funding = m?.funding_rate ?? r.funding_rate;
  const upPct = Math.round((r.p_up ?? 0) * 100), downPct = Math.round((r.p_down ?? 0) * 100);

  // price ladder: every level sorted top to bottom, with the live price slotted in
  const levels: { k: string; price: number; cls: string; note?: string }[] = [];
  if (plan) {
    const run = plan.runner?.on ? plan.runner : null;
    const SPLIT = run ? ["stop → break-even", "stop → TP1", "stop → TP2"] : ["close 50%", "close 25%", "close 25%"];
    for (const [i, tg] of [...(plan.targets ?? [])].entries()) levels.push({ k: `Take-profit ${tg.name.replace("TP", "")} · 1:${isNum(tg.rr) ? (Math.round(tg.rr * 100) / 100).toString() : "?"}`, price: tg.price, cls: "text-bull",
      note: [SPLIT[i], isNum(tg.probability) ? `${fmtProb(tg.probability)} hit before stop` : null].filter(Boolean).join(" · ") });
    if (run && isNum(run.target)) levels.push({ k: `Runner target · 1:${run.rr}`, price: run.target, cls: "text-bull", note: "AI: let it run · closes 100%" });
    levels.push({ k: plan.recorded ? "Entry (recorded)" : "Entry (ideal)", price: plan.entry, cls: "text-accent", note: plan.entry_zone ? `zone ${fmtPrice(Math.min(...plan.entry_zone))} – ${fmtPrice(Math.max(...plan.entry_zone))}` : undefined });
    levels.push({ k: "Stop-loss", price: plan.stop, cls: "text-bear", note: isNum(plan.risk_pct) ? `risk ${fmtPctRaw(plan.risk_pct, 1, false)}` : undefined });
    if (market === "futures" && isNum(plan.liquidation_at_suggested)) levels.push({ k: `Liquidation at ${plan.suggested_leverage}x`, price: plan.liquidation_at_suggested, cls: "text-warn" });
    if (isNum(px)) levels.push({ k: "Price now", price: px, cls: "text-text", note: "live" });
    levels.sort((a, b) => b.price - a.price);
  }

  // price move to a level, plus the return on margin at the suggested leverage (how exchanges show ROI)
  const roiSub = (level: number | undefined) => {
    const m = level == null ? null : pct(level, plan?.entry);
    if (m == null) return undefined;
    const lev = market === "futures" && isNum(plan?.suggested_leverage) && plan.suggested_leverage > 1 ? plan.suggested_leverage : null;
    const gain = side === "SHORT" ? -m : m;              // profit on the trade (a short gains when price falls)
    return lev ? `${fmtPctRaw(m, 1)} move · ${fmtPctRaw(gain * lev, 1)} ROI` : fmtPctRaw(m, 1);
  };

  const paper = () => {
    const q = new URLSearchParams({ market, symbol: r.symbol, side: market === "spot" ? "LONG" : side,
      ...(market === "futures" && plan?.suggested_leverage ? { lev: String(plan.suggested_leverage) } : {}),
      ...(plan?.stop ? { sl: String(plan.stop) } : {}), ...(plan?.targets?.[1]?.price ? { tp: String(plan.targets[1].price) } : {}) });
    nav(`/paper?${q}`);
  };
  const copy = async () => {
    try { await navigator.clipboard.writeText(planText(r, market, v, plan)); setCopied(true); window.setTimeout(() => setCopied(false), 1500); } catch { /* ignore */ }
  };

  if (r.status && r.status !== "OK") {
    return (
      <section className="panel p-4">
        <div className="flex items-center gap-3"><CoinAvatar symbol={r.symbol} /><span className="font-semibold">{r.symbol}</span></div>
        <p className="mt-3 text-sm text-mute">{r.reason ?? "Signals arrive within about 30 minutes."}</p>
      </section>
    );
  }

  // the next target not reached yet (an open call that hit TP1 shows target 2)
  const nextT = Math.min(Math.max(0, (plan?.targets?.length ?? 1) - 1), call?.status === "OPEN" ? (isNum(call?.tp_hits) ? call.tp_hits : (call?.tp1_hit ? 1 : 0) + (call?.tp2_hit ? 1 : 0)) : 0);
  const tfLabel = String(r.timeframe ?? "").toUpperCase();
  const lev = market === "futures" && isNum(plan?.suggested_leverage) ? plan.suggested_leverage : null;
  // context lines (quiet section): only what applies to this card
  const notes = [
    r.record_status === "already_open" && <p key="open">Already in the record (open call).</p>,
    pro && v.tone !== "wait" && isNum(r.filter_score) && <p key="filter" className="text-bull" title="A second model trained on which past setups actually reached their targets before the stop">✓ Passed the trade filter ({Math.round(r.filter_score * 100)}% vs a {Math.round((r.filter_threshold ?? 0) * 100)}% bar)</p>,
    isGoldSignal(r.symbol) && <p key="gold"><span className="font-semibold text-accent">Gold (XAU/USD).</span> Levels are in PAXG (tracks gold). On forex.com, use the same % distances.</p>,
    market === "spot" && v.tone === "bear" && <p key="spot">The trend points down. If you hold {base(r.symbol)}, consider taking profit or protecting it with a stop; avoid new buys for now.</p>,
  ].filter(Boolean);

  return (
    <section className={`panel panel-hero signal-card overflow-hidden sc-${v.tone}`}>
      {/* header row: coin · timeframe · market | grade · side */}
      <header className="sc-head">
        <Link to={`/asset/${slug(r.symbol)}`} className="flex min-w-0 items-center gap-3 hover:text-accent">
          <CoinAvatar symbol={r.symbol} size={compact ? 32 : 38} />
          <div className="min-w-0">
            <div className="flex items-baseline gap-1.5"><span className="font-display text-xl font-semibold leading-tight tracking-tight">{base(r.symbol)}</span><span className="text-xs text-mute">/USDT</span></div>
            <div className="mt-0.5 flex items-center gap-1.5 text-xs text-mute">
              <span className="sc-chip">{tfLabel}</span><span className="sc-chip">{market}</span><span className="num sc-px">{fmtPrice(px)}</span>
              {isNum(call?.created_at) && <span className="hidden sm:inline" title="When this call was published">· {ago(call.created_at)}</span>}
            </div>
          </div>
        </Link>
        <div className="flex shrink-0 flex-col items-end gap-1.5 sm:flex-row sm:items-center sm:gap-2">
          {v.tone !== "wait" && <GradeBadge grade={r.grade ?? r.watch?.grade} small />}
          <span className={`sc-side sc-side-${v.tone}`}>{v.tone === "bull" ? "▲ " : v.tone === "bear" ? "▼ " : ""}{v.label}</span>
        </div>
      </header>

      <div className="space-y-3.5 p-4 sm:p-5">
        {r.watch && v.tone !== "wait" && (
          <div className="sc-alert sc-alert-warn" role="note">Watch only, for study: the bots and auto-trade don't take it, and it isn't counted in the results.</div>
        )}
        {r.stale === true && (
          <div className="sc-alert sc-alert-warn font-semibold" role="status">Data delayed — no trade</div>
        )}
        {/* decision */}
        <div>
          <h3 className={`sc-headline ${v.tone === "wait" ? "" : t.text}`}>{v.headline}</h3>
          {active && plan && (
            <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-mute">
              <RiskBadge entry={plan.entry} stop={plan.stop} leverage={market === "futures" ? plan.suggested_leverage : 1} />
              {lev != null && <span className="num">{lev}x {plan.leverage_policy ? "by engine" : "suggested"}</span>}
              {status && <span className={`flex items-center gap-1.5 ${status.ok ? "text-bull" : "text-warn"}`}><span aria-hidden="true">{status.ok ? "●" : "◐"}</span>{status.text}</span>}
            </div>
          )}
          {active && plan && (
            <div className="mt-3 space-y-2">
              <WhyChips r={r} />
              {r.decision_basis && <p className="sc-reason"><span className="ai-tag mr-1.5 inline-flex rounded px-1.5 py-0.5 text-xs font-semibold">AI</span>{r.decision_basis}</p>}
              {!compact && <WhySignal r={r} plan={plan} px={px} />}
              {isNum(plan.entry) && isNum(plan.stop) && (plan.targets?.length ?? 0) > 0 && (
                <TradeProgress side={side} entry={plan.entry} stop={plan.stop} targets={(plan.targets ?? []).map((t: any) => t.price)} px={px}
                  hits={({ TP1: 1, TP2: 2, TP3: 3 } as Record<string, number>)[call?.status === "OPEN" ? "" : String(call?.status ?? "")] ?? (isNum(call?.tp_hits) ? call.tp_hits : 0)} />
              )}
            </div>
          )}
          {!compact && (r.opportunity || r.strategy_fit) && <div className="mt-3"><SetupScore op={r.opportunity} fit={r.strategy_fit} /></div>}
          {v.tone === "wait" && (
            <p className="mt-1.5 text-sm text-mute">
              Models lean <span className={r.lean === "LONG" ? "text-bull" : r.lean === "SHORT" ? "text-bear" : ""}>{r.lean ?? "neither way"}</span> ({upPct}% up · {downPct}% down){r.decision_reason ? `, but ${r.decision_reason}` : ""}.
            </p>
          )}
          <div className="mt-2.5 empty:hidden"><CallStatusRow call={r.call} px={px} /></div>
          {(call?.adjustments?.length || call?.status === "OPEN") && (
            <div className="mt-2 flex flex-wrap items-center gap-1.5 empty:hidden">
              <UpdatedBadge adj={call?.adjustments} />
              <AdjustButton call={call} symbol={r.symbol} timeframe={r.timeframe} />
            </div>
          )}
        </div>

        {r.news_risk && (
          <div className="sc-alert sc-alert-bear">⚠ Major US data ({r.news_risk.title}) {r.news_risk.when}: new entries pause until 30 min after the release.</div>
        )}

        {/* the numbers that matter: one aligned strip */}
        {active && plan && (
          <div>
            {/* Stage 3 (2 Dec 2026): the same labelled grid as every trade card - eight facts, most important first */}
            <dl className="tcd-grid sc-grid">
              <GridCell k={market === "futures" ? (side === "LONG" ? "Long entry" : "Short entry") : "Buy at"} v={fmtPrice(plan.entry)} cls="text-accent" sub={plan.entry_zone ? `zone ${fmtPrice(Math.min(...plan.entry_zone))} – ${fmtPrice(Math.max(...plan.entry_zone))}` : undefined} />
              <GridCell k="Current price" v={fmtPrice(px)} sub={pct(px, plan.entry) != null ? `${fmtPctRaw(pct(px, plan.entry)!, 2)} from the entry` : undefined} />
              <GridCell k="Stop-loss" v={fmtPrice(plan.stop)} cls="text-bear" sub={pct(plan.stop, plan.entry) != null ? `${fmtPctRaw(pct(plan.stop, plan.entry)!, 1)} from the entry` : undefined} />
              {plan.runner?.on
                ? <GridCell k={`Final target · 1:${plan.runner.rr}`} v={fmtPrice(plan.runner.target)} cls="text-bull" sub={roiSub(plan.runner.target)} />
                : <GridCell k={`Target ${nextT + 1} of ${(plan.targets ?? []).length}${nextT === 0 ? " · closes half" : ""}`} v={fmtPrice(plan.targets?.[nextT]?.price)} cls="text-bull" sub={roiSub(plan.targets?.[nextT]?.price)} />}
              {market === "futures"
                ? (plan.leverage_policy   // v2.14: 15m only - the engine's 10-50x; other timeframes as before (v2.13)
                    ? <GridCell k="Leverage" v={plan.suggested_leverage ? `${plan.suggested_leverage}x` : DASH} sub={plan.suggested_leverage ? "10–50x · chosen by engine" : "stop too wide for 10x"} />
                    : <GridCell k="Leverage (suggested)" v={`${plan.suggested_leverage}x`} sub={`liquidation ${fmtPrice(plan.liquidation_at_suggested)}`} />)
                : <GridCell k="Market" v="Spot" sub="no leverage" />}
              <GridCell k="Risk / reward" v={isNum(plan.risk_reward) ? `1 : ${plan.risk_reward.toFixed(1)}` : DASH} sub="half at target 1, a quarter at 2 and 3" />
              <GridCell k="Published" v={isNum(call?.created_at) ? new Date(call.created_at).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "Not yet"} sub={isNum(call?.created_at) ? undefined : "appears when the call is recorded"} />
              <GridCell k="Open for" v={call?.status === "OPEN" && call?.fill_status !== "PENDING" ? duration(call.filled_at ?? call.created_at) : DASH} sub={call?.status === "OPEN" ? (call?.fill_status === "PENDING" ? "waiting for the entry price" : undefined) : "not running"} />
            </dl>
            {lev != null && lev > 1 && <p className="mt-1.5 text-xs text-warn">ROI at {lev}x. Leverage magnifies losses.</p>}
          </div>
        )}
        {active && plan && (
          <Explain className="space-y-0.5">
            <span className="block">{PLAIN.entry}</span>
            <span className="block">{PLAIN.stop}</span>
            <span className="block">{PLAIN.targets}</span>
            {market === "futures" && <span className="block">{PLAIN.leverage}</span>}
          </Explain>
        )}

        {/* v2.59 (owner: shorter cards): the full price list, context, admin changes and the AI view fold under one
            "Details" switch (remembered on this device); the decision, track and key numbers stay up front */}
        {!compact && (plan || notes.length > 0 || call?.adjustments?.length > 0 || r.ai?.rationale || pro) && (
          <button type="button" className="sc-more" aria-expanded={more} onClick={flipMore}>
            <span>{more ? "Hide details" : "Details"}</span>
            <span className="text-xs font-normal text-mute">{["price levels", notes.length ? "context" : null, (r.ai?.rationale || pro) ? "AI view" : null].filter(Boolean).join(" · ")}</span>
            <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" className={`ml-auto transition-transform ${more ? "rotate-180" : ""}`}><path d="M6 9l6 6 6-6" /></svg>
          </button>
        )}
        {(more || compact) && (<div className="sc-details space-y-3.5">
        {/* full ladder */}
        {!compact && plan && levels.length > 0 && (
          <div className={`sc-section ${active ? "" : "opacity-70"}`}>
            <div className="sc-label">{active ? "Price levels" : `Watching a possible ${plan.side} — not valid yet${plan.reason ? `: ${plan.reason}` : ""}`}</div>
            <ul className="sc-ladder">
              {levels.map((l) => (
                <li key={l.k} className={l.k === "Price now" ? "is-now" : ""}>
                  <span className="min-w-0"><span className={`font-medium ${l.cls}`}>{l.k}</span>{l.note && <span className="ml-2 hidden text-xs text-mute sm:inline">{l.note}</span>}</span>
                  <span className="num shrink-0 text-right"><span className={l.cls}>{fmtPrice(l.price)}</span>{l.k !== "Price now" && isNum(px) && <span className="ml-2 inline-block w-12 text-xs text-mute">{fmtPctRaw(pct(l.price, px)!, 1)}</span>}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
        {compact && active && plan && (
          <div className="num flex flex-wrap gap-x-4 gap-y-1 text-xs text-mute">
            {(plan.targets ?? []).slice(1).map((tg: any) => <span key={tg.name}>{tg.name} <span className="text-bull">{fmtPrice(tg.price)}</span></span>)}
            {isNum(plan.risk_reward) && <span>R:R {plan.risk_reward.toFixed(1)}</span>}
          </div>
        )}

        {/* secondary: admin changes and context, quiet */}
        {call?.adjustments?.length > 0 && (
          <div className="sc-section"><AdjustHistory adj={call.adjustments} /></div>
        )}
        {notes.length > 0 && (
          <div className="sc-section space-y-1 text-xs leading-relaxed text-mute">
            <div className="sc-label">Context</div>
            {notes}
          </div>
        )}

        {/* AI: advisor note + AI view (advanced numbers: Pro view only). v2.17: no confidence % for members; the
            admin still sees the model's next-candle hit rate, labelled as such */}
        {(r.ai?.rationale || pro) && (
          <div className="sc-section space-y-2">
            <AiNote ai={r.ai} />
            {pro && <div className="ai-block px-3 py-2">
              <div className="mb-1.5"><AiTag label="AI view" /></div>
              <div className="grid grid-cols-3 gap-3 text-xs">
                {admin
                  ? <div title="Admin only: how often the model's direction was right on the next candle in comparable out-of-sample calls"><div className="text-mute">Model hit rate (next candle)</div><div className="num mt-0.5 text-base font-semibold">{fmtProb(r.confidence)}</div></div>
                  : <div title="Grade A: trend, AI models and their record agree. Grade B: AI-led call with an out-of-sample edge."><div className="text-mute">Grade</div><div className="mt-0.5 text-base font-semibold">{r.grade && v.tone !== "wait" ? gradeWord(r.grade) : DASH}</div></div>}
                <div><div className="text-mute">Up / down</div><div className="num mt-0.5 text-base font-semibold"><span className="text-bull">{upPct}%</span> / <span className="text-bear">{downPct}%</span></div></div>
                {market === "futures"
                  ? <div><div className="text-mute">Funding 8h</div><div className="num mt-0.5 text-base font-semibold">{isNum(funding) ? fmtPctRaw(funding * 100, 3) : "0.010%"}</div></div>
                  : <div><div className="text-mute">Trend</div><div className="mt-0.5 text-base font-semibold">{r.regime ?? DASH}</div></div>}
              </div>
            </div>}
          </div>
        )}
        </div>)}
        {!pro && v.tone !== "wait" && r.grade && <Explain>{PLAIN.grade}</Explain>}

        {/* v2.76: with "Size it" there are five buttons - in a narrow card (coin page side, phones) the main one takes its own row */}
        <div className={`sc-actions grid gap-2 pt-1 ${active && plan ? "sc-actions-5" : "grid-cols-[1fr_auto_auto_auto]"}`}>
          <button className={`btn sc-main ${active ? "btn-primary" : ""}`} onClick={paper}>{active ? "Practise this trade" : "Paper trade"}</button>
          {active && plan && <SizeCalcButton seed={{ symbol: r.symbol, side, entry: plan.entry, stop: plan.stop, targets: (plan.targets ?? []).map((t: any) => t.price), lev: market === "futures" ? plan.suggested_leverage : 1 }} />}
          <Link className="btn px-3" to={`/alerts?symbol=${encodeURIComponent(r.symbol)}&timeframe=${r.timeframe ?? "4h"}&market=${market}`} aria-label="Set an alert" title="Alert me when a setup appears">
            <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M18 8a6 6 0 10-12 0c0 7-3 9-3 9h18s-3-2-3-9" /><path d="M13.7 21a2 2 0 01-3.4 0" /></svg>
          </Link>
          <button className="btn px-3" onClick={copy} aria-label="Copy the plan" title="Copy the plan as text">{copied ? "Copied" : "Copy"}</button>
          <ShareSignal r={r} market={market} plan={active ? plan : null} label={v.label} />
        </div>
        {!compact && <p className="text-xs text-mute">Always use the stop-loss.</p>}
      </div>
    </section>
  );
}

/** One cell of the key-numbers strip: small label, big tabular value, quiet sub line. */
function GridCell({ k, v, sub, cls = "" }: { k: string; v: string; sub?: string; cls?: string }) {
  return <div className="tcd-cell"><dt>{k}</dt><dd className={`num ${cls}`}>{v}</dd>{sub ? <small>{sub}</small> : null}</div>;
}

function Metric({ k, v, sub, cls = "" }: { k: string; v: string; sub?: string; cls?: string }) {
  return <Tile variant="strip" label={k} value={v} valueClass={cls} sub={sub || undefined} />;
}
