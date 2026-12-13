"use client";

// Sign in, one conversation over text and voice, confirmation and request cards, and the
// router call trail. Step 5 adds the account dashboard and evidence views.

import { useCallback, useEffect, useRef, useState } from "react";
import {
  Conversation,
  type AgentState,
  type CallRecord,
  type CardEvent,
  type ChatMessage,
  type Proposal,
  type ServiceRequest,
} from "@/lib/conversation";
import { ProposalCard, RequestCard } from "./cards";

// The conversation is a list of messages and cards, in arrival order.
type Entry =
  | { kind: "message"; id: string; m: ChatMessage }
  | { kind: "proposal"; id: string; proposal: Proposal; status: string; busy?: boolean; error?: string | null }
  | { kind: "request"; id: string; request: ServiceRequest; created: boolean | null; refreshing?: boolean };

type ProposalEntry = Extract<Entry, { kind: "proposal" }>;
const FINAL_PROPOSAL = new Set(["submitted", "cancelled", "expired", "superseded"]);

function patchProposal(entries: Entry[], proposalId: string, patch: Partial<ProposalEntry>): Entry[] {
  return entries.map((e) => {
    if (e.kind !== "proposal" || e.proposal.proposal_id !== proposalId) return e;
    // Never move a proposal back from a final state (a late response must not undo "Filed").
    const keep = patch.status !== undefined && FINAL_PROPOSAL.has(e.status);
    return { ...e, ...patch, status: keep ? e.status : (patch.status ?? e.status) };
  });
}

function upsertEntry(entries: Entry[], entry: Entry): Entry[] {
  const i = entries.findIndex((x) => x.id === entry.id);
  if (i === -1) return [...entries, entry];
  const next = entries.slice();
  next[i] = entry;
  return next;
}

function applyCard(entries: Entry[], card: CardEvent): Entry[] {
  switch (card.type) {
    case "dispute_proposal": {
      // The service keeps one pending proposal per session; a new one replaces the last.
      const older = entries.map((e) =>
        e.kind === "proposal" && e.status === "pending" && e.proposal.proposal_id !== card.proposal.proposal_id
          ? { ...e, status: "superseded" }
          : e,
      );
      return upsertEntry(older, {
        kind: "proposal",
        id: `proposal_${card.proposal.proposal_id}`,
        proposal: card.proposal,
        status: "pending",
      });
    }
    case "service_request": {
      const filed = entries.map((e) =>
        e.kind === "proposal" &&
        e.proposal.subject_id === card.request.subject_id &&
        (e.status === "pending" || e.status === "confirmed")
          ? { ...e, status: "submitted", busy: false }
          : e,
      );
      const existing = filed.find((e) => e.id === `request_${card.request.request_id}`);
      return upsertEntry(filed, {
        kind: "request",
        id: `request_${card.request.request_id}`,
        request: card.request,
        created: existing?.kind === "request" && existing.created !== null ? existing.created : card.created,
      });
    }
    case "proposal_status":
      return patchProposal(entries, card.proposal_id, {
        status: card.status.replace(/^proposal_/, ""),
        busy: false,
      });
  }
}

const DECISION_ERRORS: Record<string, { status?: string; message: string }> = {
  proposal_expired: { status: "expired", message: "This confirmation expired. Ask the assistant to prepare it again." },
  proposal_submitted: { status: "submitted", message: "This dispute was already filed." },
  proposal_cancelled: { status: "cancelled", message: "This dispute was already cancelled." },
  "this session is not permitted to file requests": { message: "Filing requests isn't available for this account." },
};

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

// What the typing indicator says while a system is being consulted.
const ACTIVITY: Record<string, string> = {
  crm_mcp: "Checking your profile",
  loan_mcp: "Checking your loan",
  policy_mcp: "Checking the policy",
  payment_mcp: "Checking your payments",
  service_mcp: "Preparing your request",
  card_mcp: "Checking your card",
};
const PENDING_TIMEOUT_MS = 45_000;

const VOICE_STATE: Partial<Record<AgentState, { label: string; dot: string }>> = {
  listening: { label: "Listening", dot: "bg-emerald-500" },
  thinking: { label: "Thinking", dot: "bg-amber-500" },
  speaking: { label: "Speaking", dot: "bg-sky-500" },
};

function TypingIndicator({ label }: { label: string }) {
  return (
    <div role="status" aria-live="polite" className="flex items-center gap-2">
      <div className="inline-flex items-center gap-1 rounded-2xl bg-slate-100 px-4 py-3">
        {[0, 150, 300].map((delay) => (
          <span
            key={delay}
            className="h-2 w-2 animate-bounce rounded-full bg-slate-400"
            style={{ animationDelay: `${delay}ms` }}
          />
        ))}
      </div>
      <span className="text-xs text-slate-500">{label}…</span>
    </div>
  );
}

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
  const [entries, setEntries] = useState<Entry[]>([]);
  const [calls, setCalls] = useState<CallRecord[]>([]);
  const [agentReady, setAgentReady] = useState(false);
  const [voice, setVoice] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const [latencies, setLatencies] = useState<number[]>([]);
  const [agentState, setAgentState] = useState<AgentState>("initializing");
  const [pending, setPending] = useState(false);
  const [voiceBusy, setVoiceBusy] = useState(false);
  const conv = useRef<Conversation | null>(null);
  const pendingTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const bottom = useRef<HTMLDivElement | null>(null);

  const setWaiting = useCallback((waiting: boolean) => {
    if (pendingTimer.current) clearTimeout(pendingTimer.current);
    pendingTimer.current = waiting ? setTimeout(() => setPending(false), PENDING_TIMEOUT_MS) : null;
    setPending(waiting);
  }, []);

  const upsert = useCallback((m: ChatMessage) => {
    if (m.role === "assistant" && m.text) setWaiting(false);
    setEntries((prev) => upsertEntry(prev, { kind: "message", id: m.id, m }));
  }, [setWaiting]);

  const onCard = useCallback((card: CardEvent) => setEntries((prev) => applyCard(prev, card)), []);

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
      onAgentState: setAgentState,
      onCard,
    });
    conv.current = c;
    await c.connect(s.server_url, s.participant_token);
  }, [upsert, onCard]);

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
    setEntries([]);
    setCalls([]);
    setVoice(false);
    setWaiting(false);
    setAgentState("initializing");
  }

  async function send(e: React.FormEvent) {
    e.preventDefault();
    const text = input.trim();
    if (!text || !conv.current) return;
    setInput("");
    setNotice(null);
    setCalls([]);
    setWaiting(true);
    try {
      const id = await conv.current.sendText(text);
      upsert({ id, role: "customer", text, final: true, channel: "text" });
    } catch (err) {
      setWaiting(false);
      setNotice(`Message not sent: ${err instanceof Error ? err.message : String(err)}`);
    }
  }

  async function decide(proposalId: string, decision: "confirm" | "cancel") {
    setEntries((prev) => patchProposal(prev, proposalId, { busy: true, error: null }));
    try {
      const r = await api<{ status: string; notified: boolean; changed: boolean }>(`proposals/${proposalId}/decision`, {
        method: "POST",
        body: JSON.stringify({ decision }),
      });
      setEntries((prev) => patchProposal(prev, proposalId, { busy: false, status: r.status }));
      if (r.notified) setWaiting(true);
      else if (r.changed) setNotice("Your decision is saved, but the assistant didn't get the update. Ask it to file the dispute.");
    } catch (e) {
      const detail = e instanceof Error ? e.message : String(e);
      const known = DECISION_ERRORS[detail];
      setEntries((prev) =>
        patchProposal(prev, proposalId, {
          busy: false,
          error: known?.message ?? `Could not save your decision (${detail}). Try again.`,
          ...(known?.status ? { status: known.status } : {}),
        }),
      );
    }
  }

  async function refreshRequest(requestId: string) {
    const id = `request_${requestId}`;
    const patch = (p: Partial<Extract<Entry, { kind: "request" }>>) =>
      setEntries((prev) => prev.map((e) => (e.id === id && e.kind === "request" ? { ...e, ...p } : e)));
    patch({ refreshing: true });
    try {
      patch({ request: await api<ServiceRequest>(`requests/${requestId}`), refreshing: false });
    } catch {
      patch({ refreshing: false });
      setNotice("Couldn't refresh the request status. Try again shortly.");
    }
  }

  async function toggleVoice() {
    if (!conv.current || voiceBusy) return;
    setVoiceBusy(true);
    try {
      const result = await conv.current.setVoice(!voice);
      setVoice(result.voice);
      setNotice(result.error ?? null);
    } finally {
      setVoiceBusy(false);
    }
  }

  // Keep the newest message and the typing indicator in view.
  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [entries, pending, agentState]);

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

  const lastEntry = entries[entries.length - 1];
  const last = lastEntry?.kind === "message" ? lastEntry.m : undefined;
  const streaming = last?.role === "assistant" && !last.final;
  // Typed turns: from send until the first answer token. Voice turns (and tool steps after a
  // partial answer): whenever the agent reports it is thinking and nothing is streaming.
  const showTyping = !streaming && (pending || agentState === "thinking");
  const lastCall = calls[calls.length - 1];
  const activity = (lastCall && ACTIVITY[lastCall.router]) ?? "Thinking";
  const voiceState = voice ? VOICE_STATE[agentState] : undefined;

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
            {voiceState ? (
              <span className="flex items-center gap-1.5 text-xs text-slate-600">
                <span className="relative flex h-2 w-2">
                  <span className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 ${voiceState.dot}`} />
                  <span className={`relative inline-flex h-2 w-2 rounded-full ${voiceState.dot}`} />
                </span>
                {voiceState.label}
              </span>
            ) : (
              <span className={`text-xs ${agentReady ? "text-emerald-600" : "text-slate-400"}`}>
                {agentReady ? "Assistant connected" : "Connecting…"}
              </span>
            )}
            <button
              onClick={toggleVoice}
              disabled={!agentReady || voiceBusy}
              className={`rounded-full px-4 py-1.5 text-sm font-medium ${
                voice ? "bg-red-600 text-white" : "bg-slate-900 text-white"
              } disabled:opacity-40`}
            >
              {voiceBusy ? (voice ? "Stopping…" : "Requesting microphone…") : voice ? "Stop voice" : "Start voice"}
            </button>
            <button onClick={logout} className="text-sm text-slate-500 hover:text-slate-900">
              Sign out
            </button>
          </div>
        </header>
        <div className="flex-1 space-y-3 overflow-y-auto p-4">
          {entries.map((e) => {
            if (e.kind === "proposal") {
              return (
                <ProposalCard
                  key={e.id}
                  proposal={e.proposal}
                  status={e.status}
                  busy={e.busy}
                  error={e.error}
                  onDecide={(d) => decide(e.proposal.proposal_id, d)}
                />
              );
            }
            if (e.kind === "request") {
              return (
                <RequestCard
                  key={e.id}
                  request={e.request}
                  created={e.created}
                  refreshing={e.refreshing}
                  onRefresh={() => refreshRequest(e.request.request_id)}
                />
              );
            }
            const m = e.m;
            return (
              <div key={e.id} className={m.role === "customer" ? "text-right" : ""}>
                <div
                  className={`inline-block max-w-[80%] whitespace-pre-wrap rounded-2xl px-4 py-2 text-sm ${
                    m.role === "customer" ? "bg-slate-900 text-white" : "bg-slate-100"
                  } ${m.final ? "" : "opacity-70"}`}
                >
                  {m.text}
                </div>
                {m.channel === "voice" && <div className="mt-0.5 text-[10px] text-slate-400">voice</div>}
              </div>
            );
          })}
          {showTyping && <TypingIndicator label={activity} />}
          <div ref={bottom} />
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
