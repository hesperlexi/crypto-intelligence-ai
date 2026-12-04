// Stage 3 trading cards (owner's pick, 2 Dec 2026: design A for one trade, design C wherever many are listed).
// One shape for every trade on the site (`TradeView`): challenge trades first, then signals, bots and practice trades.
//  - `TradeCard` (A): profit first with ROI on the allocated amount, a labelled grid, the progress line from the stop to
//    the last target, one "Why" sentence and what happens next; "Details" keeps TRADE FACTS apart from the AI COMMENT.
//  - `TradeList` (C): one row per trade (coin, side, entry -> now, ROI, progress, status); a row opens the same detail.
// Only shows what it is given: no figure is worked out here except the place of the price on the progress line.
import { ReactNode, useState } from "react";
import { Link } from "react-router-dom";
import { base, fmtPrice, isNum, slug } from "../lib/format";
import { CoinAvatar } from "./Polish";

export interface TradeView {
  id: string;
  symbol: string;
  timeframe?: string | null;
  side: number;                              // > 0 long, < 0 short
  leverage?: number | null;
  grade?: string | null;
  state: "running" | "waiting" | "closed";
  status: string;                            // "Running · target 1 reached", "Closed · stop-loss"
  pnl?: number | null;                       // USDT, after fees where the source has them
  roi?: number | null;                       // % of the allocated amount
  allocated?: number | null;                 // margin put into this trade (USDT)
  size?: number | null;                      // position size (USDT)
  entry: number;
  mark?: number | null;                      // current price (open) or exit price (closed)
  stop?: number | null;                      // stop in force
  stopNote?: string | null;
  stop0?: number | null;                     // the stop the trade started with (the left end of the progress line)
  targets?: number[];                        // TP1..TP3
  hits?: number;                             // targets reached
  finalTarget?: number | null;               // "let it run" target
  opened_at?: number | null;
  closed_at?: number | null;
  why?: string | null;                       // plain words: why it was opened
  next?: string | null;                      // plain words: what has to happen next
  risk?: string | null;                      // plain words: what is at risk now
  source?: string | null;                    // "Hesper Challenge · copies a grade-A signal"
  facts?: [string, string][];                // TRADE FACTS (details fold)
  comment?: string | null;                   // AI COMMENT (details fold), never mixed with the facts
  sub?: string | null;                       // small line under the coin in a list row
}

const usd = (v: unknown, d?: number) => (isNum(v) ? `$${Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: d ?? (Math.abs(v) < 100 ? 2 : 0), maximumFractionDigits: d ?? (Math.abs(v) < 100 ? 2 : 0) })}` : "—");
const signedUsd = (v: unknown) => (isNum(v) ? `${v > 0 ? "+" : v < 0 ? "−" : ""}${usd(v)}` : "—");
const pct = (v: unknown, d = 2) => (isNum(v) ? `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(d)}%` : "—");
const tone = (v: unknown) => (isNum(v) ? (v > 0 ? "text-bull" : v < 0 ? "text-bear" : "") : "text-mute");
const when = (ms: unknown) => (isNum(ms) ? new Date(ms).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "—");
export function duration(from: unknown, to: unknown = Date.now()) {
  if (!isNum(from) || !isNum(to) || to < from) return "—";
  const m = Math.round((to - from) / 60_000);
  if (m < 60) return `${Math.max(1, m)} min`;
  const h = Math.floor(m / 60);
  return h < 48 ? `${h} h ${String(m % 60).padStart(2, "0")} min` : `${Math.floor(h / 24)} d ${h % 24} h`;
}
/** Risk / reward to the last target, from the entry and the first stop: "1 : 1.9". */
export function riskReward(t: TradeView) {
  const last = t.finalTarget ?? t.targets?.[t.targets.length - 1], s0 = t.stop0 ?? t.stop;
  if (!isNum(last) || !isNum(s0) || !isNum(t.entry) || s0 === t.entry) return null;
  const rr = Math.abs(last - t.entry) / Math.abs(t.entry - s0);
  return isFinite(rr) && rr > 0 ? `1 : ${rr.toFixed(1)}` : null;
}

/** Where a price sits on the line: first stop 0 %, entry 25 %, TP1 50 %, TP2 72 %, last target 100 %. */
function railPoints(t: TradeView) {
  const s0 = t.stop0 ?? t.stop, tg = (t.targets ?? []).filter(isNum);
  if (!isNum(s0) || !tg.length || s0 === t.entry) return null;
  const at = tg.length === 1 ? [100] : tg.length === 2 ? [55, 100] : [50, 72, 100];
  const pts: { price: number; x: number; kind: string; label: string }[] = [
    { price: s0, x: 0, kind: "stop", label: "Stop" }, { price: t.entry, x: 25, kind: "entry", label: "Entry" },
    ...tg.slice(0, 3).map((p, i) => ({ price: p, x: at[i], kind: i < (t.hits ?? 0) ? "hit" : "tp", label: `TP${i + 1}` })),
  ];
  const place = (px: number) => {
    const d = t.side > 0 ? 1 : -1;
    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i], b = pts[i + 1];
      if (d * (px - a.price) >= 0 && d * (px - b.price) <= 0) return a.x + ((px - a.price) / (b.price - a.price || 1)) * (b.x - a.x);
    }
    return d * (px - pts[0].price) < 0 ? 0 : 100;
  };
  return { pts, place };
}

export function TradeRail({ t, labels = true }: { t: TradeView; labels?: boolean }) {
  const r = railPoints(t);
  if (!r) return null;
  const now = isNum(t.mark) ? r.place(t.mark) : null;
  const stopX = isNum(t.stop) ? r.place(t.stop) : 0;
  return (
    <div className={`tcd-rail ${labels ? "" : "tcd-rail-mini"}`} role="img"
      aria-label={`Progress from the stop to the last target${now != null ? `: price at ${Math.round(now)}% of the way` : ""}`}>
      <span className="tcd-line" />
      <span className="tcd-risk" style={{ width: "25%" }} />
      {now != null && now > 25 && <span className="tcd-fill" style={{ left: "25%", width: `${now - 25}%` }} />}
      {now != null && now < 25 && <span className="tcd-loss" style={{ left: `${now}%`, width: `${25 - now}%` }} />}
      {r.pts.map((p) => (
        <span key={p.label} className={`tcd-mk tcd-${p.kind}`} style={{ left: `${p.x}%` }}>
          {labels && <i className={p.x === 0 ? "is-first" : p.x === 100 ? "is-last" : ""}>{p.label}</i>}
        </span>
      ))}
      {labels && stopX > 1 && t.state !== "closed" && <span className="tcd-mk tcd-stopnow" style={{ left: `${stopX}%` }} title="Stop in force now" />}
      {now != null && <span className={`tcd-now ${t.state === "closed" ? "is-closed" : ""}`} style={{ left: `${now}%` }} />}
    </div>
  );
}

function SidePill({ t }: { t: TradeView }) {
  const long = t.side > 0;
  return <span className={`tcd-pill ${long ? "tcd-long" : "tcd-short"}`}>{long ? "▲ Long" : "▼ Short"}{isNum(t.leverage) && t.leverage > 1 ? ` ${Math.round(t.leverage)}x` : ""}</span>;
}

function Cell({ k, v, sub, cls = "" }: { k: string; v: ReactNode; sub?: ReactNode; cls?: string }) {
  return <div className="tcd-cell"><dt>{k}</dt><dd className={`num ${cls}`}>{v}</dd>{sub ? <small>{sub}</small> : null}</div>;
}

const GRADE_NOTE = "A grade is a quality mark for the setup: the technical picture and the AI models agree. It is not a chance of winning.";

/** The body both designs share: the labelled grid, the progress line, why / next / risk, and the details fold. */
function Body({ t, extra, startOpen = false }: { t: TradeView; extra?: ReactNode; startOpen?: boolean }) {
  const [open, setOpen] = useState(startOpen);
  const closed = t.state === "closed", next = (t.targets ?? [])[t.hits ?? 0], nT = (t.targets ?? []).length;
  const rr = riskReward(t);
  const bare = closed && !isNum(t.stop) && !nT;
  return (
    <>
      <dl className="tcd-grid">
        <Cell k="Entry price" v={fmtPrice(t.entry)} />
        <Cell k={closed ? "Exit price" : t.state === "waiting" ? "Price now" : "Current price"} v={isNum(t.mark) ? fmtPrice(t.mark) : "—"} />
        {bare ? <>
          {/* a finished trade whose levels are no longer stored: the facts it does have, still eight even cells */}
          <Cell k="Targets reached" v={String(t.hits ?? 0)} sub={(t.hits ?? 0) > 0 ? "profit was taken there" : "none before it closed"} />
          <Cell k="Leverage" v={isNum(t.leverage) ? `${Math.round(t.leverage)}x` : "—"} />
          <Cell k="Allocated" v={usd(t.allocated)} sub={isNum(t.size) ? `position ${usd(t.size, 0)}` : undefined} />
          <Cell k="Closed" v={when(t.closed_at)} />
        </> : <>
          <Cell k="Stop-loss" v={isNum(t.stop) ? fmtPrice(t.stop) : "—"} sub={t.stopNote} cls="text-bear" />
          {closed
            ? <Cell k="Targets reached" v={nT ? `${t.hits ?? 0} of ${nT}` : String(t.hits ?? 0)} sub={(t.hits ?? 0) > 0 ? "profit was taken there" : "none before it closed"} />
            : <Cell k="Next target" v={isNum(next) ? fmtPrice(next) : isNum(t.finalTarget) ? fmtPrice(t.finalTarget) : nT ? "all reached" : "—"}
                sub={isNum(next) ? `target ${(t.hits ?? 0) + 1} of ${nT}` : isNum(t.finalTarget) ? "final target" : undefined} cls="text-bull" />}
          <Cell k="Allocated" v={usd(t.allocated)} sub={isNum(t.size) ? `position ${usd(t.size, 0)}` : undefined} />
          <Cell k="Risk / reward" v={rr ?? "—"} sub={rr ? "to the last target" : undefined} />
        </>}
        <Cell k="Opened" v={when(t.opened_at)} />
        <Cell k={closed ? "Lasted" : "Open for"} v={duration(t.opened_at, closed ? t.closed_at : Date.now())} />
      </dl>
      <TradeRail t={t} />
      {(t.why || t.next || t.risk) && (
        <div className="tcd-words">
          {t.why && <p><b>Why</b>{t.why}</p>}
          {t.next && <p><b>{closed ? "What happened" : "What happens next"}</b>{t.next}</p>}
          {t.risk && <p><b>At risk now</b>{t.risk}</p>}
        </div>
      )}
      {extra}
      {open && (
        <div className="tcd-exp">
          <div>
            <h4>Trade facts</h4>
            <ul>{(t.facts ?? []).map(([k, v]) => <li key={k}><span>{k}</span><b className="num">{v}</b></li>)}</ul>
          </div>
          <div>
            {t.comment && <><h4 className="tcd-ai">AI comment</h4><p>{t.comment}</p></>}
            {t.grade && <><h4 className={t.comment ? "mt-3" : ""}>What grade {t.grade} means</h4><p>{GRADE_NOTE}</p></>}
            {!t.comment && !t.grade && <p className="text-mute">No extra notes for this trade.</p>}
          </div>
        </div>
      )}
      <div className="tcd-foot">
        <span>{t.source}</span>
        <button type="button" className="tap-h" aria-expanded={open} onClick={() => setOpen((v) => !v)}>{open ? "Hide details ▴" : "Details ▾"}</button>
      </div>
    </>
  );
}

/** Design A: one trade, everything a member needs in reading order. */
export function TradeCard({ t, extra, className = "" }: { t: TradeView; extra?: ReactNode; className?: string }) {
  const closed = t.state === "closed", waiting = t.state === "waiting";
  return (
    <article className={`tcd ${className}`} aria-label={`${base(t.symbol)} ${t.side > 0 ? "long" : "short"} trade`}>
      <header className="tcd-head">
        <CoinAvatar symbol={t.symbol} size={34} />
        <div className="tcd-name">
          <Link to={`/asset/${slug(t.symbol)}${t.timeframe ? `?tf=${t.timeframe}` : ""}`}>{base(t.symbol)}</Link>
          <span>{t.symbol} perpetual</span>
        </div>
        <SidePill t={t} />
        {t.timeframe && <span className="tcd-pill tcd-plain">{String(t.timeframe).toUpperCase()}</span>}
        {t.grade && <span className="tcd-pill tcd-grade" title={GRADE_NOTE}>Grade {t.grade}</span>}
        <span className="tcd-status"><i className={closed ? "is-off" : waiting ? "is-wait" : ""} />{t.status}</span>
      </header>
      <div className="tcd-lead">
        <div className="tcd-pnl">
          <span className="tcd-lab">{waiting ? "Not opened yet" : closed ? "Realised P&L" : "Unrealised P&L"}</span>
          <b className={`num ${tone(t.pnl)}`}>{waiting ? "—" : signedUsd(t.pnl)}</b>
          {!waiting && <span className={`num tcd-roi ${tone(t.roi)}`}>{pct(t.roi)} <em>{closed ? "realised" : "unrealised"} ROI{isNum(t.allocated) ? ` on ${usd(t.allocated)} allocated` : ""}</em></span>}
          {waiting && <span className="tcd-roi"><em>{isNum(t.allocated) ? `${usd(t.allocated)} set aside for it` : "waiting for the entry price"}</em></span>}
        </div>
      </div>
      <Body t={t} extra={extra} />
    </article>
  );
}

/** Design C: many trades. A row opens the same grid, progress line and words as the card. */
export function TradeList({ rows, title, right, empty = "No trades yet.", limit = 25, rowExtra, className = "" }: {
  rows: TradeView[]; title?: ReactNode; right?: ReactNode; empty?: string; limit?: number; rowExtra?: (t: TradeView) => ReactNode; className?: string;
}) {
  const [open, setOpen] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, limit);
  return (
    <section className={`panel tcl ${className}`}>
      {(title || right) && <div className="tcl-top"><h2 className="label">{title}</h2><span>{right}</span></div>}
      {!rows.length ? <p className="tcl-empty">{empty}</p> : (
        <>
          <div className="tcl-row tcl-headrow" aria-hidden="true"><span>Coin</span><span>Side</span><span>Price</span><span>ROI</span><span>Progress</span><span>Status</span><span /></div>
          <ul>
            {shown.map((t) => {
              const isOpen = open === t.id, closed = t.state === "closed";
              return (
                <li key={t.id} className={isOpen ? "is-open" : ""}>
                  <button type="button" className="tcl-row" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : t.id)}>
                    <span className="tcl-coin"><CoinAvatar symbol={t.symbol} size={30} /><span><b>{base(t.symbol)}</b><small>{t.sub ?? `${t.symbol}${t.timeframe ? ` · ${String(t.timeframe).toUpperCase()}` : ""}`}</small></span></span>
                    <span className="tcl-side"><SidePill t={t} /></span>
                    <span className="tcl-px num">{fmtPrice(t.entry)} → {isNum(t.mark) ? fmtPrice(t.mark) : "—"}<small>entry → {closed ? "exit" : "now"}</small></span>
                    <span className="tcl-roi"><b className={`num ${tone(t.roi)}`}>{pct(t.roi, 1)}</b><small className="num">{signedUsd(t.pnl)}{isNum(t.allocated) ? ` on ${usd(t.allocated, 0)}` : ""}</small></span>
                    <span className="tcl-prog"><TradeRail t={t} labels={false} /><small>{(t.hits ?? 0) > 0 ? `target ${t.hits} reached` : "no target reached"}</small></span>
                    <span className="tcl-st"><i className={closed ? "is-off" : t.state === "waiting" ? "is-wait" : ""} />{t.status}<small>{closed ? when(t.closed_at) : duration(t.opened_at)}</small></span>
                    <svg className="tcl-chev" aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M6 9l6 6 6-6" /></svg>
                  </button>
                  {isOpen && <div className="tcl-open"><Body t={t} extra={rowExtra?.(t)} /></div>}
                </li>
              );
            })}
          </ul>
          {rows.length > limit && <div className="tcl-more"><button type="button" className="tap-h" onClick={() => setAll((v) => !v)}>{all ? "Show fewer" : `Show all ${rows.length}`}</button></div>}
        </>
      )}
    </section>
  );
}
