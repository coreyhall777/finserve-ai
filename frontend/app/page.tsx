"use client";

// Step 1 client: sign in, one conversation over text and voice, and the router call trail.
// Step 5 replaces this with the full dashboard (account overview, cards, evidence).

import { useCallback, useEffect, useRef, useState } from "react";
import { Conversation, type CallRecord, type ChatMessage } from "@/lib/conversation";

type Dashboard = {
  customer: { display_name: string; city: string };
  products: { id: string; product_type: string; display_label: string }[];
  profile: string;
};

const ACCOUNTS = [
  { key: "priya", label: "Priya Raman", note: "Two personal loans" },
  { key: "arjun", label: "Arjun Mehta", note: "Loan and credit card" },
  { key: "neha", label: "Neha Iyer", note: "Restricted: policy only" },
] as const;

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/${path}`, {
    ...init,
    headers: { "content-type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail ?? res.statusText);
  return res.json() as Promise<T>;
}

export default function Home() {
  const [dash, setDash] = useState<Dashboard | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [calls, setCalls] = useState<CallRecord[]>([]);
  const [agentReady, setAgentReady] = useState(false);
  const [voice, setVoice] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const [latencies, setLatencies] = useState<number[]>([]);
  const conv = useRef<Conversation | null>(null);

  const upsert = useCallback((m: ChatMessage) => {
    setMessages((prev) => {
      const i = prev.findIndex((x) => x.id === m.id);
      if (i === -1) return [...prev, m];
      const next = prev.slice();
      next[i] = m;
      return next;
    });
  }, []);

  const start = useCallback(async () => {
    const d = await api<Dashboard>("dashboard");
    setDash(d);
    const s = await api<{ server_url: string; participant_token: string }>("sessions", {
      method: "POST",
    });
    const c = new Conversation({
      onMessage: upsert,
      onCall: (r) => setCalls((prev) => [...prev, r]),
      onTurn: () => setCalls([]),
      onFirstToken: (ms) => setLatencies((prev) => [...prev, ms]),
      onAgentReady: setAgentReady,
    });
    conv.current = c;
    await c.connect(s.server_url, s.participant_token);
  }, [upsert]);

  useEffect(() => {
    api<Dashboard>("dashboard")
      .then(() => start())
      .catch(() => setDash(null));
    return () => void conv.current?.disconnect();
  }, [start]);

  async function login(account: string) {
    setNotice(null);
    try {
      await api("demo/login", { method: "POST", body: JSON.stringify({ account }) });
      await start();
    } catch (e) {
      setNotice(String(e instanceof Error ? e.message : e));
    }
  }

  async function logout() {
    await conv.current?.disconnect();
    conv.current = null;
    await api("logout", { method: "POST" });
    setDash(null);
    setMessages([]);
    setCalls([]);
    setVoice(false);
  }

  async function send(e: React.FormEvent) {
    e.preventDefault();
    const text = input.trim();
    if (!text || !conv.current) return;
    setInput("");
    const id = await conv.current.sendText(text);
    upsert({ id, role: "customer", text, final: true, channel: "text" });
  }

  async function toggleVoice() {
    if (!conv.current) return;
    const result = await conv.current.setVoice(!voice);
    setVoice(result.voice);
    setNotice(result.error ?? null);
  }

  if (!dash) {
    return (
      <main className="mx-auto flex max-w-md flex-col gap-4 p-10">
        <h1 className="text-2xl font-semibold">FinServe</h1>
        <p className="text-sm text-slate-600">Choose a fictional demo customer.</p>
        {ACCOUNTS.map((a) => (
          <button
            key={a.key}
            onClick={() => login(a.key)}
            className="rounded-lg border border-slate-200 bg-white p-4 text-left shadow-sm hover:border-slate-400"
          >
            <div className="font-medium">{a.label}</div>
            <div className="text-sm text-slate-500">{a.note}</div>
          </button>
        ))}
        {notice && <p className="text-sm text-red-600">{notice}</p>}
      </main>
    );
  }

  const p50 = latencies.length
    ? [...latencies].sort((a, b) => a - b)[Math.floor(latencies.length / 2)]
    : null;

  return (
    <main className="mx-auto grid max-w-6xl gap-6 p-6 lg:grid-cols-[1fr_340px]">
      <section className="flex h-[85vh] flex-col rounded-xl border border-slate-200 bg-white shadow-sm">
        <header className="flex items-center justify-between border-b border-slate-100 p-4">
          <div>
            <div className="font-semibold">{dash.customer.display_name}</div>
            <div className="text-xs text-slate-500">
              {dash.products.map((p) => p.display_label).join(" · ")}
            </div>
          </div>
          <div className="flex items-center gap-3">
            <span className={`text-xs ${agentReady ? "text-emerald-600" : "text-slate-400"}`}>
              {agentReady ? "Assistant connected" : "Connecting…"}
            </span>
            <button
              onClick={toggleVoice}
              disabled={!agentReady}
              className={`rounded-full px-4 py-1.5 text-sm font-medium ${
                voice ? "bg-red-600 text-white" : "bg-slate-900 text-white"
              } disabled:opacity-40`}
            >
              {voice ? "Stop voice" : "Start voice"}
            </button>
            <button onClick={logout} className="text-sm text-slate-500 hover:text-slate-900">
              Sign out
            </button>
          </div>
        </header>
        <div className="flex-1 space-y-3 overflow-y-auto p-4">
          {messages.map((m) => (
            <div key={m.id} className={m.role === "customer" ? "text-right" : ""}>
              <div
                className={`inline-block max-w-[80%] whitespace-pre-wrap rounded-2xl px-4 py-2 text-sm ${
                  m.role === "customer" ? "bg-slate-900 text-white" : "bg-slate-100"
                } ${m.final ? "" : "opacity-70"}`}
              >
                {m.text}
              </div>
              {m.channel === "voice" && <div className="mt-0.5 text-[10px] text-slate-400">voice</div>}
            </div>
          ))}
        </div>
        {notice && <p className="px-4 text-sm text-amber-700">{notice}</p>}
        <form onSubmit={send} className="flex gap-2 border-t border-slate-100 p-4">
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Ask about your loans or payments…"
            className="flex-1 rounded-lg border border-slate-200 px-3 py-2 text-sm outline-none focus:border-slate-400"
          />
          <button className="rounded-lg bg-slate-900 px-4 text-sm font-medium text-white" disabled={!agentReady}>
            Send
          </button>
        </form>
      </section>

      <aside className="space-y-4">
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <h2 className="mb-2 text-sm font-semibold">Systems used this turn</h2>
          {calls.length === 0 && <p className="text-xs text-slate-500">No lookups yet.</p>}
          <ul className="space-y-1.5">
            {calls.map((c, i) => (
              <li key={i} className="flex justify-between font-mono text-xs">
                <span>
                  {c.router}.{c.operation ?? c.action}
                  {c.attempt > 1 ? ` (retry)` : ""}
                </span>
                <span className={c.outcome === "ok" || c.outcome === "empty" ? "text-emerald-700" : "text-red-600"}>
                  {c.outcome} · {c.duration_ms}ms
                </span>
              </li>
            ))}
          </ul>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4 text-xs text-slate-600 shadow-sm">
          <div className="font-semibold text-slate-900">Text responsiveness</div>
          <div>Send → first answer token, this session</div>
          <div className="mt-1 font-mono">
            n={latencies.length} {p50 !== null ? `p50=${p50}ms` : ""}
          </div>
        </div>
      </aside>
    </main>
  );
}
