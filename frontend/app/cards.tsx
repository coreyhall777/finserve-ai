"use client";

// Structured result cards shown in the conversation: the dispute confirmation and the
// service request it creates. Figures come from tool results, never from the model's text.

import type { Proposal, ServiceRequest } from "@/lib/conversation";

export function rupees(value: string | number): string {
  return Number(value).toLocaleString("en-IN", { style: "currency", currency: "INR" });
}

function shortDate(iso: string): string {
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso);
  return d.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}

const REQUEST_TYPES: Record<string, string> = {
  loan_payment_dispute: "Loan payment dispute",
  card_transaction_dispute: "Card transaction dispute",
};

const PROPOSAL_STATUS: Record<string, { label: string; tone: string }> = {
  confirmed: { label: "Confirmed · filing…", tone: "bg-sky-50 text-sky-700" },
  submitted: { label: "Filed", tone: "bg-emerald-50 text-emerald-700" },
  cancelled: { label: "Cancelled · nothing filed", tone: "bg-slate-100 text-slate-600" },
  expired: { label: "Expired · nothing filed", tone: "bg-amber-50 text-amber-700" },
  superseded: { label: "Replaced by a newer request", tone: "bg-slate-100 text-slate-500" },
};

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex justify-between gap-4 py-1">
      <dt className="text-slate-500">{label}</dt>
      <dd className="text-right font-medium text-slate-900">{children}</dd>
    </div>
  );
}

export function ProposalCard({
  proposal,
  status,
  busy,
  error,
  onDecide,
}: {
  proposal: Proposal;
  status: string;
  busy?: boolean;
  error?: string | null;
  onDecide: (decision: "confirm" | "cancel") => void;
}) {
  const kind = proposal.subject_type === "card_transaction" ? "card transaction" : "loan debit";
  const badge = PROPOSAL_STATUS[status];
  return (
    <div className="max-w-[85%] rounded-xl border border-amber-200 bg-white p-4 text-sm shadow-sm">
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="font-semibold text-slate-900">Confirm dispute</div>
        {badge && <span className={`rounded-full px-2 py-0.5 text-xs ${badge.tone}`}>{badge.label}</span>}
      </div>
      <p className="mb-2 text-xs text-slate-500">
        Nothing is filed until you confirm. Review the {kind} below.
      </p>
      <dl className="divide-y divide-slate-100">
        <Row label="Account">{proposal.product_label}</Row>
        <Row label="Item">{proposal.description}</Row>
        <Row label="Amount">{rupees(proposal.amount)}</Row>
        <Row label="Date">{shortDate(proposal.occurred_on)}</Row>
        <Row label="Your reason">{proposal.reason}</Row>
      </dl>
      {proposal.resolution && <p className="mt-2 text-xs text-slate-500">{proposal.resolution}</p>}
      {status === "pending" && (
        <div className="mt-3 flex items-center gap-2">
          <button
            onClick={() => onDecide("confirm")}
            disabled={busy}
            className="rounded-lg bg-slate-900 px-4 py-1.5 text-sm font-medium text-white disabled:opacity-50"
          >
            {busy ? "Saving…" : "Confirm and file"}
          </button>
          <button
            onClick={() => onDecide("cancel")}
            disabled={busy}
            className="rounded-lg border border-slate-200 px-4 py-1.5 text-sm text-slate-700 disabled:opacity-50"
          >
            Cancel
          </button>
          <span className="ml-auto text-xs text-slate-400">
            Expires {new Date(proposal.expires_at).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}
          </span>
        </div>
      )}
      {error && <p className="mt-2 text-xs text-red-600">{error}</p>}
    </div>
  );
}

export function RequestCard({
  request,
  created,
  refreshing,
  onRefresh,
}: {
  request: ServiceRequest;
  created: boolean | null;
  refreshing?: boolean;
  onRefresh: () => void;
}) {
  const title = created === false ? "Existing request" : created ? "Request filed" : "Service request";
  return (
    <div className="max-w-[85%] rounded-xl border border-emerald-200 bg-white p-4 text-sm shadow-sm">
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="font-semibold text-slate-900">{title}</div>
        <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-xs capitalize text-emerald-700">
          {request.status.replace(/_/g, " ")}
        </span>
      </div>
      <div className="mb-2 font-mono text-lg tracking-wide text-slate-900">{request.request_id}</div>
      <dl className="divide-y divide-slate-100">
        <Row label="Type">{REQUEST_TYPES[request.request_type] ?? request.request_type}</Row>
        <Row label="Amount">{rupees(request.amount)}</Row>
        <Row label="Opened">{shortDate(request.created_at)}</Row>
      </dl>
      <button
        onClick={onRefresh}
        disabled={refreshing}
        className="mt-3 text-xs text-slate-500 underline-offset-2 hover:text-slate-900 hover:underline disabled:opacity-50"
      >
        {refreshing ? "Checking…" : "Refresh status"}
      </button>
    </div>
  );
}
