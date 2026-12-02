// Stage 3 (owner brief, 2 Dec 2026): the Hesper Challenge is easy to find from the Trade page. Shown only to people who
// may already see it: the admin, and active members while the admin's switch `config/hesper.visibility` is "members"
// (the same rule as the Firestore rules for views/hesper). Nothing here changes who can read what.
import { ReactNode } from "react";
import { Link, Navigate } from "react-router-dom";
import { useApi } from "../lib/api";
import { isNum } from "../lib/format";
import { useIsAdmin } from "../lib/session";

/** "yes" | "no" | "wait" (still loading the switch). */
export function useChallengeAccess(): "yes" | "no" | "wait" {
  const admin = useIsAdmin();
  const c = useApi<any>("/hesper/config");
  if (admin) return "yes";
  if (c.data?.visibility === "members") return "yes";
  return c.loading && !c.data && !c.error ? "wait" : "no";
}

const usd = (v: unknown) => (isNum(v) ? `$${v.toLocaleString("en-US", { maximumFractionDigits: v < 100 ? 2 : 0 })}` : "—");

function Facts() {
  const q = useApi<any>("/hesper");
  const cur = q.data?.current, sc = q.data?.score ?? {};
  if (!q.data) return null;
  const open = cur ? (cur.opens?.length ?? (cur.open ? 1 : 0)) : 0;
  return (
    <div className="hx-facts">
      <span>Status<b>{cur ? `Run #${cur.run} running` : q.data.idle ? "Stopped" : "Waiting to start"}</b></span>
      {cur && <span>Balance<b className="num">{usd(cur.balance ?? cur.cash)}</b></span>}
      {cur && <span>Open trades<b className="num">{open}</b></span>}
      <span>Completed<b className="num">{sc.trades ?? (q.data.trades?.length ?? 0)}</b></span>
    </div>
  );
}

export default function HesperEntry() {
  const access = useChallengeAccess();
  if (access !== "yes") return null;
  return (
    <section className="hx-entry" aria-label="Hesper Challenge">
      <div>
        <h3>Hesper Challenge</h3>
        <p>A demo account that copies our grade-A signals. Virtual money.</p>
      </div>
      <Facts />
      <Link to="/challenge" className="btn btn-primary">Open the challenge</Link>
    </section>
  );
}

/** Members' own Last Stand (2 Dec 2026): every active member and the admin may run one; entry card on the Trade page. */
export function MyStandEntry() {
  const q = useApi<any>("/stand");
  const cur = q.data?.current, runs: any[] = q.data?.runs ?? [];
  return (
    <section className="hx-entry" aria-label="My Last Stand">
      <div>
        <h3>My Last Stand</h3>
        <p>Your own all-in challenge run on our grade-A signals. Virtual money.</p>
      </div>
      <div className="hx-facts">
        <span>Status<b>{cur ? `Run #${cur.run} running` : runs.length ? "No run now" : "Not started"}</b></span>
        {cur && <span>Open trades<b className="num">{cur.positions?.length ?? 0}</b></span>}
        {cur && <span>Closed<b className="num">{cur.trades ?? 0}</b></span>}
      </div>
      <Link to="/laststand" className="btn btn-primary">{cur ? "Open my run" : "Start a run"}</Link>
    </section>
  );
}

/** Route guard for /challenge: the admin goes to the admin page, eligible members see the page, everyone else the Trade page. */
export function ChallengeGate({ children }: { children: ReactNode }) {
  const admin = useIsAdmin();
  const access = useChallengeAccess();
  if (admin) return <Navigate to="/rich" replace />;
  if (access === "wait") return <div className="skeleton h-64 rounded-xl" />;
  if (access === "no") return <Navigate to="/paper" replace />;
  return <>{children}</>;
}
