"use client";

// Account overview: the same systems and permissions the assistant uses, read by the API.

import type { Evidence, ResultItem } from "@/lib/conversation";
import { requestTypeLabel, rupees, shortDate, Sources } from "./cards";

export type Section = { status: "ok" | "unavailable"; items: ResultItem[]; evidence: Evidence[] };
export type Overview = { loans?: Section; cards?: Section; requests?: Section };

function Panel({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <h2 className="mb-2 text-sm font-semibold">{title}</h2>
      {children}
    </div>
  );
}

function Unavailable({ what }: { what: string }) {
  return <p className="text-xs text-amber-700">{what} could not be loaded right now.</p>;
}

export function AccountOverview({
  overview,
  unavailable,
  onAsk,
}: {
  overview: Overview;
  unavailable: string[];
  onAsk: (text: string) => void;
}) {
  const { loans, cards, requests } = overview;
  return (
    <div className="space-y-4">
      {loans && (
        <Panel title="Loans">
          {loans.status !== "ok" ? (
            <Unavailable what="Loan details" />
          ) : (
            <div className="space-y-3">
              {loans.items.map((l) => (
                <div key={l.product_id} className="text-sm">
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="font-medium">{l.product_label}</span>
                    <span className="text-xs text-slate-500">
                      {Number(l.annual_rate).toFixed(2)}% {l.rate_type}
                    </span>
                  </div>
                  <div className="mt-1 grid grid-cols-2 gap-x-2 text-xs text-slate-600">
                    <span>EMI</span>
                    <span className="text-right font-medium text-slate-900">{rupees(l.emi)}</span>
                    <span>Next due</span>
                    <span className="text-right">{shortDate(l.next_due_date)}</span>
                    <span>Outstanding</span>
                    <span className="text-right">{rupees(l.outstanding_principal)}</span>
                    <span>Remaining</span>
                    <span className="text-right">{l.remaining_months} months</span>
                  </div>
                </div>
              ))}
              <div className="flex flex-wrap gap-1.5 pt-1">
                {["Why did my EMI change?", "Am I eligible for foreclosure without a penalty?",
                  "Show my failed payments"].map((q) => (
                  <button
                    key={q}
                    onClick={() => onAsk(q)}
                    className="rounded-full border border-slate-200 px-2.5 py-1 text-xs text-slate-600 hover:border-slate-400"
                  >
                    {q}
                  </button>
                ))}
              </div>
            </div>
          )}
          <Sources evidence={loans.evidence} />
        </Panel>
      )}

      {cards && (
        <Panel title="Credit card">
          {cards.status !== "ok" ? (
            <Unavailable what="Card details" />
          ) : (
            cards.items.map((c) => (
              <div key={c.product_id} className="text-sm">
                <div className="font-medium">{c.product_label}</div>
                <div className="mt-1 grid grid-cols-2 gap-x-2 text-xs text-slate-600">
                  <span>Balance</span>
                  <span className="text-right font-medium text-slate-900">{rupees(c.current_balance)}</span>
                  <span>Available</span>
                  <span className="text-right">{rupees(c.available_credit)}</span>
                  <span>Statement due</span>
                  <span className="text-right">
                    {rupees(c.statement_balance)} · {shortDate(c.payment_due_date)}
                  </span>
                </div>
                <button
                  onClick={() => onAsk("I don't recognise my latest card transaction.")}
                  className="mt-2 rounded-full border border-slate-200 px-2.5 py-1 text-xs text-slate-600 hover:border-slate-400"
                >
                  I don&apos;t recognise a transaction
                </button>
              </div>
            ))
          )}
          <Sources evidence={cards.evidence} />
        </Panel>
      )}

      {requests && (
        <Panel title="Service requests">
          {requests.status !== "ok" ? (
            <Unavailable what="Requests" />
          ) : requests.items.length === 0 ? (
            <p className="text-xs text-slate-500">No requests yet.</p>
          ) : (
            <ul className="space-y-2">
              {requests.items.map((r) => (
                <li key={r.request_id} className="text-xs">
                  <div className="flex justify-between gap-2">
                    <span className="font-mono font-medium text-slate-900">{r.request_id}</span>
                    <span
                      className={`rounded-full px-2 py-0.5 ${
                        r.status === "escalated" ? "bg-amber-50 text-amber-700" : "bg-emerald-50 text-emerald-700"
                      }`}
                    >
                      {String(r.status).replace(/_/g, " ")}
                    </span>
                  </div>
                  <div className="text-slate-500">
                    {requestTypeLabel(r.request_type)} · {rupees(r.amount)} · {shortDate(r.opened_on)}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      )}

      {unavailable.length > 0 && (
        <Panel title="Not available in this session">
          <ul className="ml-4 list-disc text-xs text-slate-600">
            {unavailable.map((u) => (
              <li key={u}>{u}</li>
            ))}
          </ul>
        </Panel>
      )}
    </div>
  );
}
