// "Ask Cintel" (owner named it) for members: a small button bottom-right that opens a chat panel (bottom sheet on phones).
// v3.7 (owner: "make it look like a proper chat bot"): the answer appears as it is written, with a Stop button, a
// greeting, follow-up suggestions, simple formatting (bold, lists) and the conversation kept while the tab is open.
// It explains the app's figures and trading concepts; it never gives buy / sell advice.
import { FormEvent, ReactNode, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { askAIStream, CHAT_MEMBERS, chatReady, starters, Turn } from "../lib/chat";
import { useSession } from "../lib/session";

const bold = (t: string): ReactNode[] => t.split(/(\*\*[^*]+\*\*)/g).filter(Boolean)
  .map((p, i) => /^\*\*[^*]+\*\*$/.test(p) ? <strong key={i}>{p.slice(2, -2)}</strong> : <span key={i}>{p.replace(/\*\*/g, "")}</span>);

/** Paragraphs, bullet lists and numbered lists, in the order they were written. */
function Answer({ text, live }: { text: string; live?: boolean }) {
  const blocks: { kind: "p" | "ul" | "ol"; items: string[] }[] = [];
  for (const raw of text.split(/\n+/)) {
    const l = raw.trim();
    if (!l) continue;
    const kind = /^[-*•]\s+/.test(l) ? "ul" : /^\d+[.)]\s+/.test(l) ? "ol" : "p";
    const body = l.replace(/^([-*•]|\d+[.)])\s+/, "").replace(/^#+\s*/, "");
    const last = blocks[blocks.length - 1];
    if (kind !== "p" && last?.kind === kind) last.items.push(body); else blocks.push({ kind, items: [body] });
  }
  return (
    <div className="askai-answer">
      {blocks.map((b, i) => b.kind === "p" ? <p key={i}>{bold(b.items[0])}</p>
        : b.kind === "ul" ? <ul key={i}>{b.items.map((x, j) => <li key={j}>{bold(x)}</li>)}</ul>
        : <ol key={i}>{b.items.map((x, j) => <li key={j}>{bold(x)}</li>)}</ol>)}
      {live && <span className="askai-caret" aria-hidden="true" />}
    </div>
  );
}

const Spark = ({ size = 18 }: { size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M12 3l1.8 4.6L18 9l-4.2 1.6L12 15l-1.8-4.4L6 9l4.2-1.4z" /><path d="M19 15l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z" />
  </svg>
);

export default function AskAI() {
  const s = useSession();
  const loc = useLocation();
  const key = `cia-chat-${s?.uid ?? ""}`;
  const [open, setOpen] = useState(false);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState<string | null>(null);        // the answer being written
  const [q, setQ] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [left, setLeft] = useState<number | null>(null);
  const list = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const stop = useRef<AbortController | null>(null);
  const busy = draft !== null;

  useEffect(() => {                                                // the conversation survives a page change / reload of this tab
    if (!s?.uid) return;
    try { const v = JSON.parse(sessionStorage.getItem(key) ?? "[]"); if (Array.isArray(v)) setTurns(v.slice(-40)); } catch { /* fresh */ }
  }, [key, s?.uid]);
  useEffect(() => { if (s?.uid) try { sessionStorage.setItem(key, JSON.stringify(turns.slice(-40))); } catch { /* full / private mode */ } }, [turns, key, s?.uid]);
  useEffect(() => { const el = list.current; if (el) el.scrollTop = el.scrollHeight; }, [turns, draft, open, err]);
  useEffect(() => { if (open) window.setTimeout(() => input.current?.focus(), 60); }, [open]);
  useEffect(() => {                                                // the box grows with the text (up to 5 lines)
    const el = input.current; if (!el) return;
    el.style.height = "auto"; el.style.height = `${Math.min(el.scrollHeight, 132)}px`;
  }, [q, open]);
  useEffect(() => {
    if (!open) return;
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [open]);

  if (!s || !(s.role === "admin" || (s.role === "member" && CHAT_MEMBERS)) || !chatReady()) return null;

  const send = async (text: string) => {
    const question = text.trim();
    if (!question || busy) return;
    const history = turns;
    setErr(null); setQ(""); setDraft("");
    setTurns([...history, { role: "user", text: question }]);
    const ac = new AbortController(); stop.current = ac;
    let soFar = "";
    try {
      const r = await askAIStream(question, history, loc.pathname, loc.search, (t) => { soFar = t; setDraft(t); }, ac.signal);
      setTurns((t) => [...t, { role: "model", text: r.answer }]);
      if (r.left != null) setLeft(r.left);
    } catch (e: any) {
      if (e?.name === "AbortError") { if (soFar.trim()) setTurns((t) => [...t, { role: "model", text: soFar }]); }
      else { setErr(e?.message ?? "Something went wrong."); if (e?.left != null) setLeft(e.left); }
    } finally { setDraft(null); stop.current = null; }
  };
  const submit = (e: FormEvent) => { e.preventDefault(); send(q); };
  const asked = new Set(turns.filter((t) => t.role === "user").map((t) => t.text));
  const more = starters(loc.pathname).filter((t) => !asked.has(t)).slice(0, 2);
  const name = (s.username || s.name || "").split(" ")[0];

  return (
    <>
      {!open && (
        <button type="button" className="askai-fab" onClick={() => setOpen(true)} aria-label="Ask Cintel">
          <Spark /><span>Ask Cintel</span>
        </button>
      )}
      {open && (
        <div className="askai-wrap" role="dialog" aria-modal="false" aria-label="Ask Cintel">
          <section className="askai-panel">
            <header className="askai-head">
              <div className="flex min-w-0 items-center gap-2.5">
                <span className="askai-avatar" aria-hidden="true"><Spark size={16} /></span>
                <div className="min-w-0">
                  <div className="font-semibold leading-tight">Cintel</div>
                  <p className="truncate text-xs text-mute"><span className="askai-dot" aria-hidden="true" />{busy ? "Writing…" : "Online · explains, never advises"}</p>
                </div>
              </div>
              <div className="flex items-center gap-1">
                {turns.length > 0 && !busy && <button type="button" className="btn px-2.5 py-1 text-xs" onClick={() => { setTurns([]); setErr(null); }}>New chat</button>}
                <button type="button" className="askai-x tap" onClick={() => setOpen(false)} aria-label="Close">✕</button>
              </div>
            </header>
            <div ref={list} className="askai-list">
              <div className="askai-row">
                <span className="askai-avatar askai-avatar-sm" aria-hidden="true"><Spark size={12} /></span>
                <div className="askai-ai"><p>Hi{name ? ` ${name}` : ""}, I'm Cintel. Ask me about a signal, a level, your results, the news, or how anything in the app works.</p></div>
              </div>
              {turns.map((t, i) => t.role === "user" ? <div key={i} className="askai-me">{t.text}</div> : (
                <div key={i} className="askai-row">
                  <span className="askai-avatar askai-avatar-sm" aria-hidden="true"><Spark size={12} /></span>
                  <div className="askai-ai"><Answer text={t.text} /></div>
                </div>
              ))}
              {busy && (
                <div className="askai-row" aria-live="polite">
                  <span className="askai-avatar askai-avatar-sm" aria-hidden="true"><Spark size={12} /></span>
                  {draft ? <div className="askai-ai"><Answer text={draft} live /></div>
                    : <div className="askai-ai askai-typing" aria-label="Cintel is writing"><span /><span /><span /></div>}
                </div>
              )}
              {err && <div className="askai-err" role="alert">{err}</div>}
              {!busy && more.length > 0 && (
                <div className="askai-chips">
                  {more.map((t) => <button key={t} type="button" className="askai-starter" onClick={() => send(t)}>{t}</button>)}
                </div>
              )}
            </div>
            <form className="askai-form" onSubmit={submit}>
              <textarea ref={input} className="askai-input" rows={1} maxLength={600} value={q}
                placeholder="Message Cintel…" aria-label="Your question" onChange={(e) => setQ(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(q); } }} />
              {busy
                ? <button type="button" className="askai-send askai-stop" onClick={() => stop.current?.abort()} aria-label="Stop"><span /></button>
                : <button type="submit" className="askai-send" disabled={!q.trim()} aria-label="Send">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M12 19V5" /><path d="M6 11l6-6 6 6" /></svg>
                  </button>}
            </form>
            <p className="askai-foot">{left != null ? `${left} question${left === 1 ? "" : "s"} left today · ` : ""}Not financial advice</p>
          </section>
        </div>
      )}
    </>
  );
}
