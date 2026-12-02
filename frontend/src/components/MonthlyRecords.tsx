// Stage 2 (owner brief, 2 Dec 2026): monthly performance records. Data = `monthly` inside views/track_record and
// views/public_record (services/monthly_records.py): calendar months in Dubai time, signals that CLOSED in the month,
// after fees. A finished month is saved once by the engine and never recalculated ("Final"); the running month is
// "In progress". Open signals are never inside these figures. Public fields only.
import { useState } from "react";
import { base, isNum } from "../lib/format";

const pct = (v: unknown, d = 2) => (isNum(v) ? `${v > 0 ? "+" : ""}${v.toFixed(d)}%` : "—");
const tone = (v: unknown) => (isNum(v) ? (v > 0 ? "text-bull" : v < 0 ? "text-bear" : "") : "text-mute");
const monthName = (k: string) => new Date(`${k}-01T00:00:00Z`).toLocaleDateString(undefined, { month: "long", year: "numeric", timeZone: "UTC" });
const dayName = (ms: number) => new Date(ms + 4 * 3_600_000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const hours = (h: unknown) => (!isNum(h) ? "—" : h < 48 ? `${h.toFixed(h < 10 ? 1 : 0)} h` : `${(h / 24).toFixed(1)} days`);
const trade = (t: any) => (t ? `${base(t.symbol)} ${t.side} ${String(t.timeframe).toUpperCase()}` : "");

function Line({ pts, id }: { pts: { day: string; cum: number }[]; id: string }) {
  if (!pts || pts.length < 2) return null;
  const W = 600, H = 96, all = [0, ...pts.map((p) => p.cum)], lo = Math.min(...all), hi = Math.max(...all);
  const x = (i: number) => (i / (pts.length - 1)) * W, y = (v: number) => H - 6 - ((v - lo) / (hi - lo || 1)) * (H - 12);
  const d = pts.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(p.cum).toFixed(1)}`).join(" ");
  const last = pts[pts.length - 1].cum, c = last >= 0 ? "rgb(var(--bull))" : "rgb(var(--bear))";
  return (
    <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="mr-line" role="img" aria-label={`Running total of the month, ending at ${pct(last)}`}>
      <defs><linearGradient id={id} x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor={c} stopOpacity="0.22" /><stop offset="1" stopColor={c} stopOpacity="0" /></linearGradient></defs>
      <line x1="0" x2={W} y1={y(0)} y2={y(0)} stroke="rgb(var(--glass) / 0.25)" strokeDasharray="4 5" vectorEffect="non-scaling-stroke" />
      <path d={`${d} L${W} ${y(lo)} L0 ${y(lo)} Z`} fill={`url(#${id})`} />
      <path d={d} fill="none" stroke={c} strokeWidth="2" vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
    </svg>
  );
}

function Fact({ k, v, sub, cls = "" }: { k: string; v: string; sub?: string; cls?: string }) {
  return <div className="mr-fact"><dt>{k}</dt><dd className={`num ${cls}`}>{v}</dd>{sub ? <span>{sub}</span> : null}</div>;
}

function Month({ m, open, toggle }: { m: any; open: boolean; toggle: () => void }) {
  const none = !(m.closed > 0);
  return (
    <li className={`mr-month ${open ? "is-open" : ""}`}>
      <button type="button" className="mr-head" aria-expanded={open} onClick={toggle}>
        <span className="mr-name">
          <b>{monthName(m.month)}</b>
          <em className={m.frozen ? "mr-tag mr-final" : "mr-tag mr-live"}>{m.frozen ? "Final" : "In progress"}</em>
        </span>
        <span className="mr-cell"><i>Closed</i><b className="num">{m.closed ?? 0}</b></span>
        <span className="mr-cell"><i>Won / lost</i><b className="num"><span className="text-bull">{m.wins ?? 0}</span> / <span className="text-bear">{m.losses ?? 0}</span></b></span>
        <span className="mr-cell"><i>Win rate</i><b className="num">{isNum(m.win_rate) ? `${Math.round(m.win_rate * 100)}%` : "—"}</b></span>
        <span className="mr-cell mr-net"><i>Net result</i><b className={`num ${tone(m.total_net_pct)}`}>{pct(m.total_net_pct)}</b></span>
        <svg className="mr-chev" aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M6 9l6 6 6-6" /></svg>
      </button>
      {open && (
        <div className="mr-body">
          {none ? <p className="text-sm text-mute">No signal closed in this month.</p> : (<>
            <dl className="mr-facts">
              <Fact k="Average per signal" v={pct(m.avg_net_pct)} cls={tone(m.avg_net_pct)} sub="after fees, no leverage" />
              <Fact k="Average ROI" v={pct(m.avg_roi_pct)} cls={tone(m.avg_roi_pct)} sub="on the margin of each trade" />
              <Fact k="Best trade" v={pct(m.best?.net_pct)} cls={tone(m.best?.net_pct)} sub={trade(m.best)} />
              <Fact k="Worst trade" v={pct(m.worst?.net_pct)} cls={tone(m.worst?.net_pct)} sub={trade(m.worst)} />
              <Fact k="Largest drop" v={isNum(m.max_drawdown_pct) ? `−${m.max_drawdown_pct.toFixed(2)}%` : "—"} sub="of the running total" />
              <Fact k="Average duration" v={hours(m.avg_hours)} sub="entry to close" />
              <Fact k="Before fees" v={pct(m.total_gross_pct)} sub="sum of price results" />
              <Fact k="Fees and funding" v={isNum(m.fees_total_pct) ? `−${(m.fees_total_pct + (m.funding_total_pct ?? 0)).toFixed(2)}%` : "—"} sub={isNum(m.fees_avg_pct) ? `${m.fees_avg_pct.toFixed(2)}% fees per trade (incl. slippage)` : ""} />
            </dl>
            <div className="mr-split">
              <div>
                <h4>By timeframe</h4>
                <ul className="mr-rows">
                  {Object.entries<any>(m.by_timeframe ?? {}).map(([tf, x]) => (
                    <li key={tf}><b>{tf.toUpperCase()}</b><span>{x.closed} closed</span><span>{x.wins} won · {x.losses} lost</span><span className={`num ${tone(x.total_net_pct)}`}>{pct(x.total_net_pct)}</span></li>
                  ))}
                  {Object.entries<any>(m.by_side ?? {}).map(([sd, x]) => (
                    <li key={sd}><b>{sd === "LONG" ? "Long" : "Short"}</b><span>{x.closed} closed</span><span>{x.wins} won · {x.losses} lost</span><span className={`num ${tone(x.total_net_pct)}`}>{pct(x.total_net_pct)}</span></li>
                  ))}
                </ul>
              </div>
              <div>
                <h4>Running total in the month</h4>
                {m.daily?.length > 1 ? <Line pts={m.daily} id={`mr-${m.month}`} /> : <p className="text-sm text-mute">Needs two or more days with closed signals.</p>}
              </div>
            </div>
          </>)}
          <p className="mr-foot">
            {m.partial_start ? `Counted from ${dayName(m.from)} (start of the record). ` : ""}
            {m.frozen ? `Final: saved${isNum(m.frozen_at) ? ` on ${dayName(m.frozen_at)}` : ""} and not recalculated.` : "In progress: these figures change as signals close. Open signals are not counted."}
          </p>
        </div>
      )}
    </li>
  );
}

export default function MonthlyRecords({ data, className = "" }: { data: any; className?: string }) {
  const months: any[] = data?.months ?? [];
  const [open, setOpen] = useState<string | null>(months[0]?.month ?? null);
  const [how, setHow] = useState(false);
  if (!months.length) return null;
  return (
    <section className={`panel mr ${className}`} aria-label="Monthly records">
      <div className="mr-top">
        <div><h3>Monthly records</h3><p>Signals that closed in each month, after fees. Realised results only.</p></div>
        <button type="button" className="mr-how" aria-expanded={how} onClick={() => setHow((v) => !v)}>ⓘ How it is calculated</button>
      </div>
      {how && <p className="mr-method">{data.method} Months and days are in {data.timezone ?? "Dubai time"}.</p>}
      <ul className="mr-list">
        {months.map((m) => <Month key={m.month} m={m} open={open === m.month} toggle={() => setOpen(open === m.month ? null : m.month)} />)}
      </ul>
    </section>
  );
}
