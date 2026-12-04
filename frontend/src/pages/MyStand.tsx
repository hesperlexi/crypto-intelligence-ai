// My Last Stand (owner decisions, 2 Dec 2026): each active member's own Last Stand run with virtual money. One run at a
// time, Last Stand rules only. Data: views/stand_u_<uid> (backend services/mystand.py); start / stop / close a trade go
// to the engine as jobs (stand_start / stand_stop / stand_close) and are answered at its next cycle.
import { useState } from "react";
import { Link } from "react-router-dom";
import { SingularityJourney } from "../components/Journeys";
import { PageHeader } from "../components/kit";
import { TradeCard, TradeList } from "../components/TradeCards";
import { ErrorBox, isNotReady } from "../components/ui";
import { queueJob, useApi } from "../lib/api";
import { fmtDate, isNum } from "../lib/format";
import { lasted, usd } from "../lib/hesperCard";
import { useLive } from "../lib/live";
import { myUid } from "../lib/session";
import { closedTradeView, copiedWhy, openTradeView } from "../lib/tradeViews";

const DAY = 86_400_000;
const cents = (v: unknown) => usd(v, isNum(v) && Math.abs(v) < 1000 ? 2 : 0);
const REASON: Record<string, string> = { liquidated: "Liquidated", busted: "Balance used up", stopped: "Stopped by you" };
const SOURCE = "My Last Stand · copies a grade-A AI signal";
const WARNING = "Virtual money. Last Stand is all-or-nothing by design: most runs end in liquidation. Not a trading plan.";
const WAIT = "The engine answers at its next round (a few minutes). You can leave this page.";
const whyText = (o: any) => copiedWhy(o, "Your run").replace("copied a grade-A", "copied a fresh grade-A");

type Live = { px: number | null; pnl: number | null; roi: number | null };

/** Live balance (cash + every open trade's value, never below zero per trade) and each trade's live P/L. */
function useLiveRun(cur: any): { balance: number | null; by: Record<string, Live> } {
  const { tickers } = useLive();
  const by: Record<string, Live> = {};
  if (!cur) return { balance: null, by };
  let value = 0;
  for (const o of cur.positions ?? []) {
    const p = tickers[o.symbol]?.last;
    const px = isNum(p) ? p : null;
    const coll = o.entry / (o.lev || 1);
    const upnl = px == null ? 0 : o.side * o.qty_open * (px - o.entry);
    value += Math.max(0, o.qty_open * coll + upnl);
    const pnl = px == null ? null : (o.realized ?? 0) + upnl;
    by[o.id] = { px, pnl, roi: pnl != null && o.margin ? (pnl / o.margin) * 100 : null };
  }
  return { balance: cur.cash + value, by };
}

function Tile({ k, v, sub, cls = "" }: { k: string; v: string; sub?: string; cls?: string }) {
  return (
    <div className="px-4 py-3">
      <div className="label">{k}</div>
      <div className={`num mt-0.5 text-xl font-semibold ${cls}`}>{v}</div>
      {sub && <div className="num text-xs text-mute">{sub}</div>}
    </div>
  );
}

/** One engine request with its status line; `confirm` asks once more before sending. */
function useJob(done: () => void) {
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const send = async (type: string, params: Record<string, any>, ok: (r: any) => string) => {
    setBusy(true); setMsg(`Sent. ${WAIT}`);
    try {
      const j = await queueJob(type, { ...params, uid: myUid() });
      setMsg(ok(await j.done));
      done();
    } catch (e: any) { setMsg(`Not done: ${e?.message ?? e}`); }
    setBusy(false);
  };
  return { busy, msg, send };
}

function Rules({ r }: { r: any }) {
  return (
    <ul className="ms-rules">
      <li><b>Copies our signals.</b> Your run takes every fresh grade-A signal, up to {r.slots ?? 5} trades at once, one per coin.</li>
      <li><b>Big risk on purpose.</b> Each trade is sized so its stop costs {r.risk_pct ?? 15}% of your balance, with up to {r.max_leverage ?? 50}x leverage.</li>
      <li><b>Managed for you.</b> Half closes at target 1, a quarter each at targets 2 and 3; the stop moves up as targets are reached.</li>
      <li><b>It rests.</b> After {r.pause_after ?? 2} losses in a row it takes nothing new for {r.pause_h ?? 4} hours.</li>
      <li><b>It ends</b> when the balance is used up, or when you stop it. One run at a time, {r.starts_per_day ?? 3} starts a day.</li>
    </ul>
  );
}

function Start({ v, reload }: { v: any; reload: () => void }) {
  const r = v?.rules ?? {};
  const min = r.min_start ?? 5, max = r.max_start ?? 100_000, perDay = r.starts_per_day ?? 3;
  const last = v?.last;
  const [amount, setAmount] = useState(String(last?.start_balance ?? 100));
  const job = useJob(reload);
  const n = Number(amount);
  const ok = isNum(n) && n >= min && n <= max;
  const today = Math.floor(Date.now() / DAY);
  const left = Math.max(0, perDay - ((v?.starts ?? []) as number[]).filter((t) => Math.floor(t / DAY) === today).length);
  return (
    <section className="panel panel-hero p-4 sm:p-6" aria-label="Start my Last Stand">
      <div className="font-display text-lg font-semibold">Start your own Last Stand</div>
      <p className="mt-1 max-w-2xl text-sm text-mute">A challenge run of your own with virtual money: how far can a small amount go on our grade-A signals before it is wiped out?</p>
      {last && (
        <p className="num mt-3 text-sm">
          Your last run: <span className={last.result === "FAIL" ? "text-bear" : "text-text"}>{(REASON[last.reason] ?? last.result).toLowerCase()}</span> at {cents(last.end_balance)}
          {last.start_balance ? ` (${(last.end_balance / last.start_balance).toFixed(2)}x the ${cents(last.start_balance)} start)` : ""}
        </p>
      )}
      <div className="mt-4 grid gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,20rem)]">
        <Rules r={r} />
        <div className="ms-start">
          <label className="text-sm text-mute" htmlFor="ms-amount">Starting amount (virtual USDT)</label>
          <input id="ms-amount" className="input mt-1 block w-full" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} />
          <div className="mt-2 flex flex-wrap gap-2">
            {[10, 100, 1000].map((a) => <button key={a} type="button" className="chip" aria-pressed={n === a} onClick={() => setAmount(String(a))}>${a.toLocaleString("en-US")}</button>)}
          </div>
          <button type="button" className="btn btn-primary mt-3 w-full" disabled={job.busy || !ok || left <= 0}
            onClick={() => void job.send("stand_start", { amount: n }, (x) => (x?.run ? `Run #${x.run} started with ${cents(x.start_balance)}.` : "Started."))}>
            Start my run
          </button>
          <p className="mt-2 text-xs text-mute" role="status">
            {job.msg ?? (!ok ? `Between ${cents(min)} and ${usd(max, 0)}.` : left > 0 ? `${left} of ${perDay} starts left today.` : "No starts left today. Come back after midnight UTC.")}
          </p>
        </div>
      </div>
    </section>
  );
}

/** Two-tap button: the first tap asks, the second sends. */
function Confirm({ label, sure, cls = "", disabled, onGo }: { label: string; sure: string; cls?: string; disabled?: boolean; onGo: () => void }) {
  const [ask, setAsk] = useState(false);
  if (!ask) return <button type="button" className={`btn btn-sm ${cls}`} disabled={disabled} onClick={() => setAsk(true)}>{label}</button>;
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <span className="text-xs text-mute">{sure}</span>
      <button type="button" className="btn btn-sm btn-primary" disabled={disabled} onClick={() => { setAsk(false); onGo(); }}>Yes</button>
      <button type="button" className="btn btn-sm" onClick={() => setAsk(false)}>No</button>
    </span>
  );
}

function Running({ v, reload }: { v: any; reload: () => void }) {
  const cur = v.current, r = v.rules ?? {};
  const live = useLiveRun(cur);
  const job = useJob(reload);
  const start = cur.start;
  const mult = isNum(live.balance) && start ? live.balance / start : null;
  const opens: any[] = cur.positions ?? [];
  const rest = isNum(cur.pause_until) && cur.pause_until > Date.now();
  return (
    <section className="panel panel-hero ls-hero p-4 sm:p-6" aria-label="My current run">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="font-display text-sm font-semibold text-accent">My Last Stand · run #{cur.run}</div>
        <div className="text-xs text-mute">started {fmtDate(cur.started_at)} · {cur.trades} closed trades · alive {lasted(Date.now() - cur.started_at)}</div>
      </div>
      <div className="mt-2 flex flex-wrap items-end gap-x-6 gap-y-1">
        <div className={`num text-4xl font-bold tracking-tight sm:text-5xl ${isNum(live.balance) && live.balance < start ? "text-bear" : "text-accent"}`}>{cents(live.balance)}</div>
        <div className="num pb-1 text-sm text-mute">
          <span className={`font-semibold ${mult != null && mult < 1 ? "text-bear" : "text-text"}`}>{mult != null ? `${mult.toFixed(mult < 10 ? 2 : 1)}x` : "—"}</span> the {cents(start)} start
          · best balance <span className="font-semibold text-text">{cents(cur.peak)}</span>
        </div>
      </div>
      <div className="mx-auto mt-3 max-w-4xl"><SingularityJourney start={start} goal={cur.goal ?? start * 10} balance={live.balance} /></div>
      <p className="mt-4 text-xs text-mute">
        {opens.length} of {r.slots ?? 5} trades open · each risks {r.risk_pct ?? 15}% of the balance at its stop
        {rest ? <span className="text-warn"> · resting after {r.pause_after ?? 2} losses in a row until {new Date(cur.pause_until).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span> : null}
      </p>
      <div className="mt-2">
        {!opens.length ? <div className="rounded-xl border border-dashed border-glass/15 p-3.5 text-sm text-mute">{rest ? "No trade open. Your run is resting." : "No trade open. Your run takes the next fresh grade-A signal."}</div> : (
          <div className="grid items-start gap-3 lg:grid-cols-2">
            {opens.map((o) => {
              const l = live.by[o.id] ?? { px: null, pnl: null, roi: null };
              return (
                <TradeCard key={o.id} t={openTradeView({ ...o, risk_pct: r.risk_pct }, { ...l, why: whyText(o), source: SOURCE, riskOf: "your run's balance", grade: o.grade ?? "A" })}
                  extra={<div className="tcd-extra"><div className="mt-3">
                    <Confirm label="Close this trade" sure="Close it now at the current price?" disabled={job.busy}
                      onGo={() => void job.send("stand_close", { id: o.id }, (x) => `Closed. Balance ${cents(x?.balance)}.`)} />
                  </div></div>} />
              );
            })}
          </div>
        )}
      </div>
      <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs text-mute" role="status">{job.msg}</span>
        <Confirm label="Stop my run" sure="Every open trade closes at the current price and the run ends. Stop?" disabled={job.busy}
          onGo={() => void job.send("stand_stop", {}, (x) => (x?.stopped_run ? `Run #${x.stopped_run} stopped at ${cents(x.final_balance)} (${Number(x.multiple).toFixed(2)}x).` : x?.note ?? "Stopped."))} />
      </div>
    </section>
  );
}

function History({ v }: { v: any }) {
  const runs: any[] = v.runs ?? [], trades: any[] = v.trades ?? [];
  if (!runs.length) return null;
  const done = runs.filter((r) => r.result !== "RUNNING");
  const best = runs.reduce<any>((a, r) => { const m = r.start_balance ? r.peak / r.start_balance : 0; return !a || m > a.m ? { run: r.run, m } : a; }, null);
  const wins = runs.reduce((a, r) => a + (r.wins ?? 0), 0), n = runs.reduce((a, r) => a + (r.trades ?? 0), 0);
  return (
    <>
      <div className="panel rich-facts grid grid-cols-2 p-0 lg:grid-cols-4">
        <Tile k="Runs" v={String(runs.length)} sub={v.current ? `now #${v.current.run}` : "none running"} />
        <Tile k="Wiped out" v={String(done.filter((r) => r.result === "FAIL").length)} cls="text-bear" sub={`${done.filter((r) => r.result === "STOPPED").length} stopped by you`} />
        <Tile k="Best balance" v={best ? `${best.m.toFixed(best.m < 10 ? 2 : 1)}x` : "—"} cls="text-accent" sub={best ? `run #${best.run}` : undefined} />
        <Tile k="Closed trades" v={String(n)} sub={`${wins} won`} />
      </div>
      <section className="panel p-4" aria-label="My closed trades">
        <h2 className="label mb-2">Closed trades{trades.length >= 30 ? " (latest 30)" : ""}</h2>
        {!trades.length ? <p className="text-sm text-mute">No closed trade yet.</p>
          : <TradeList rows={trades.map((t) => closedTradeView(t, { why: whyText(t), source: `My Last Stand · run #${t.run}`, sub: `Run #${t.run} · ${String(t.timeframe ?? "").toUpperCase()}`,
              extraFacts: [["Run", `#${t.run}`], ["Balance before → after", `${cents(t.balance_before)} → ${cents(t.balance_after)}`]] }))} />}
      </section>
      <section className="panel p-4" aria-label="My runs">
        <h2 className="label mb-2">Runs</h2>
        <ul className="ms-runs">
          {runs.map((r) => {
            const end = r.result === "RUNNING" ? null : r.end_balance;
            return (
              <li key={r.run}>
                <span className="num font-semibold">#{r.run}</span>
                <span className={r.result === "FAIL" ? "text-bear" : r.result === "RUNNING" ? "text-accent" : "text-mute"}>{r.result === "RUNNING" ? "Running" : REASON[r.reason] ?? r.result}</span>
                <span className="num text-mute">{cents(r.start_balance)} → {end == null ? "…" : cents(end)}</span>
                <span className="num text-mute">best {r.start_balance ? `${(r.peak / r.start_balance).toFixed(2)}x` : "—"}</span>
                <span className="num text-mute">{r.trades} trades · {lasted((r.ended_at ?? Date.now()) - r.started_at)}</span>
              </li>
            );
          })}
        </ul>
      </section>
    </>
  );
}

export default function MyStand() {
  const q = useApi<any>("/stand");
  const none = isNotReady(q.error);               // no document yet = never started
  const v = q.data ?? (none ? { rules: {}, runs: [], trades: [], starts: [] } : null);
  return (
    <div className="space-y-4">
      <PageHeader title="My Last Stand" sub="Your own all-in challenge run. Virtual money." />
      <p className="ms-warn" role="note">{WARNING}</p>
      {q.error && !none ? <ErrorBox error={q.error} retry={q.reload} /> : !v ? <div className="skeleton h-64 rounded-xl" /> : (
        <>
          {v.current ? <Running v={v} reload={q.reload} /> : <Start v={v} reload={q.reload} />}
          <History v={v} />
          <p className="text-xs text-mute">
            Results use our signals' real prices with trading fees taken off. Runs with a username appear on the{" "}
            <Link className="text-accent underline-offset-2 hover:underline" to="/community?tab=leaderboard">Community leaderboard</Link>.
          </p>
        </>
      )}
    </div>
  );
}
