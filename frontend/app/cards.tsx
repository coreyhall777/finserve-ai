"use client";

// Structured result cards shown in the conversation. Every figure comes from a verified
// tool result, never from the model's text, and every card names its sources.

import type { Evidence, Proposal, ResultCard, ResultItem, ServiceRequest } from "@/lib/conversation";

// -- formatting --------------------------------------------------------------------------

export function rupees(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  return Number(value).toLocaleString("en-IN", { style: "currency", currency: "INR" });
}

export function shortDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso);
  return d.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}

function pct(value: string | number): string {
  return `${Number(value).toFixed(2)}%`;
}

const SOURCE_NAMES: Record<string, string> = {
  loans: "Loan schedule",
  payments: "Payment ledger",
  policy: "Policy",
  cards: "Card account",
  crm: "Customer profile",
  service: "Service requests",
  loan_payment: "Loan payment",
  card_transaction: "Card transaction",
};

function sourceLabel(e: Evidence): string {
  const name = SOURCE_NAMES[e.source] ?? e.source;
  if (e.source === "policy") return `${name} ${e.id} v${e.version ?? "—"} (effective ${shortDate(e.as_of)})`;
  if (e.source === "loans" && e.version) return `${name} v${e.version}, as of ${shortDate(e.as_of)}`;
  return `${name}, as of ${shortDate(e.as_of)}`;
}

export function Sources({ evidence }: { evidence: Evidence[] }) {
  const unique = Array.from(new Map(evidence.map((e) => [sourceLabel(e), e])).keys());
  if (!unique.length) return null;
  return (
    <div className="mt-3 border-t border-slate-100 pt-2 text-[11px] text-slate-500">
      <span className="font-medium text-slate-600">Sources: </span>
      {unique.join(" · ")}
    </div>
  );
}

function Frame({
  title,
  tone = "slate",
  badge,
  children,
}: {
  title: string;
  tone?: "slate" | "amber" | "emerald";
  badge?: React.ReactNode;
  children: React.ReactNode;
}) {
  const border = { slate: "border-slate-200", amber: "border-amber-200", emerald: "border-emerald-200" }[tone];
  return (
    <div className={`max-w-[92%] rounded-xl border ${border} bg-white p-4 text-sm shadow-sm`}>
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="font-semibold text-slate-900">{title}</div>
        {badge}
      </div>
      {children}
    </div>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex justify-between gap-4 py-1">
      <dt className="text-slate-500">{label}</dt>
      <dd className="text-right font-medium text-slate-900">{children}</dd>
    </div>
  );
}

function Badge({ tone, children }: { tone: "green" | "amber" | "red" | "slate" | "sky"; children: React.ReactNode }) {
  const cls = {
    green: "bg-emerald-50 text-emerald-700",
    amber: "bg-amber-50 text-amber-700",
    red: "bg-red-50 text-red-700",
    slate: "bg-slate-100 text-slate-600",
    sky: "bg-sky-50 text-sky-700",
  }[tone];
  return <span className={`whitespace-nowrap rounded-full px-2 py-0.5 text-xs ${cls}`}>{children}</span>;
}

// -- result cards ------------------------------------------------------------------------

function EmiChangeCard({ card }: { card: ResultCard }) {
  const changed = card.items.filter((c) => c.difference && Number(c.difference) !== 0);
  const unchanged = card.items.filter((c) => !c.difference || Number(c.difference) === 0);
  return (
    <Frame title="EMI comparison">
      {changed.map((c) => (
        <div key={c.product_id} className="mb-2">
          <div className="mb-1 font-medium">{c.product_label}</div>
          <div className="grid grid-cols-3 gap-2 rounded-lg bg-slate-50 p-2 text-center">
            <div>
              <div className="text-[11px] text-slate-500">Installment {c.previous?.installment_no}</div>
              <div className="font-semibold">{rupees(c.previous?.scheduled_emi)}</div>
              <div className="text-[11px] text-slate-500">{shortDate(c.previous?.due_date)}</div>
            </div>
            <div className="self-center text-slate-400">→</div>
            <div>
              <div className="text-[11px] text-slate-500">Installment {c.current?.installment_no}</div>
              <div className="font-semibold">{rupees(c.current?.scheduled_emi)}</div>
              <div className="text-[11px] text-slate-500">{shortDate(c.current?.due_date)}</div>
            </div>
          </div>
          <dl className="mt-1">
            <Row label="Change">+{rupees(c.difference)}</Row>
            {c.cause && (
              <>
                <Row label="Rate">
                  {pct(c.cause.old_rate)} → {pct(c.cause.new_rate)} from {shortDate(c.cause.effective_date)}
                </Row>
              </>
            )}
          </dl>
          {c.cause?.reason && <p className="mt-1 text-xs text-slate-600">{c.cause.reason}</p>}
          {!c.cause && (
            <p className="mt-1 text-xs text-amber-700">No documented cause was found for this difference.</p>
          )}
        </div>
      ))}
      {unchanged.length > 0 && (
        <p className="text-xs text-slate-500">
          No change: {unchanged.map((c) => c.product_label).join(", ")}
        </p>
      )}
      <Sources evidence={card.evidence} />
    </Frame>
  );
}

function PrepaymentCard({ card }: { card: ResultCard }) {
  const s = card.items[0];
  const charges = s.charges ?? {};
  if (!s.eligible) {
    return (
      <Frame title={`Prepayment of ${rupees(s.prepayment_amount)}`} badge={<Badge tone="red">Not eligible</Badge>}>
        <p className="text-slate-700">{s.product_label}: {charges.reason}</p>
        <Sources evidence={card.evidence} />
      </Frame>
    );
  }
  const fee = Number(s.fee_total ?? 0);
  return (
    <Frame title={`Prepayment of ${rupees(s.prepayment_amount)}`} badge={<Badge tone="slate">{s.product_label}</Badge>}>
      <dl>
        <Row label="Outstanding">
          {rupees(s.outstanding_before)} → {rupees(s.outstanding_after)}
        </Row>
        <Row label="Charge">{fee > 0 ? `${rupees(s.fee_total)} (${charges.reason})` : "None"}</Row>
      </dl>
      <div className="mt-2 grid grid-cols-2 gap-2">
        <div className="rounded-lg bg-slate-50 p-2">
          <div className="text-xs font-medium text-slate-600">Lower EMI, same end date</div>
          <div className="text-base font-semibold">{rupees(s.reduce_emi?.monthly_installment)}</div>
          <div className="text-[11px] text-slate-500">{rupees(s.reduce_emi?.emi_reduction)} less each month</div>
          <div className="mt-1 text-xs">
            {fee > 0 ? "Net saving" : "Interest saved"}{" "}
            <span className="font-semibold">{rupees(s.reduce_emi?.net_savings)}</span>
          </div>
        </div>
        <div className="rounded-lg bg-slate-50 p-2">
          <div className="text-xs font-medium text-slate-600">Same EMI, finish sooner</div>
          <div className="text-base font-semibold">{s.reduce_tenure?.months_saved} months sooner</div>
          <div className="text-[11px] text-slate-500">last due {shortDate(s.reduce_tenure?.last_due_date)}</div>
          <div className="mt-1 text-xs">
            {fee > 0 ? "Net saving" : "Interest saved"}{" "}
            <span className="font-semibold">{rupees(s.reduce_tenure?.net_savings)}</span>
          </div>
        </div>
      </div>
      {Array.isArray(s.assumptions) && (
        <details className="mt-2 text-xs text-slate-500">
          <summary className="cursor-pointer">Assumptions</summary>
          <ul className="ml-4 list-disc">
            {s.assumptions.map((a: string) => (
              <li key={a}>{a}</li>
            ))}
          </ul>
        </details>
      )}
      <Sources evidence={card.evidence} />
    </Frame>
  );
}

function ForeclosureCard({ card }: { card: ResultCard }) {
  return (
    <Frame title="Foreclosure quote">
      <div className="space-y-3">
        {card.items.map((q) => (
          <div key={q.product_id}>
            <div className="flex items-center justify-between gap-2">
              <div className="font-medium">{q.product_label}</div>
              {!q.eligible ? (
                <Badge tone="red">Not yet eligible</Badge>
              ) : q.charge_free ? (
                <Badge tone="green">No penalty</Badge>
              ) : (
                <Badge tone="amber">Charge applies</Badge>
              )}
            </div>
            <p className="text-xs text-slate-500">{q.reason}</p>
            {q.eligible && (
              <dl className="mt-1">
                <Row label="Outstanding principal">{rupees(q.outstanding_principal)}</Row>
                <Row label={`Interest since ${shortDate(q.accrued_since)}`}>{rupees(q.accrued_interest)}</Row>
                {Number(q.foreclosure_fee) > 0 && (
                  <Row label="Charge + GST">
                    {rupees(q.foreclosure_fee)} + {rupees(q.tax_on_fee)}
                  </Row>
                )}
                <Row label={`Payoff on ${shortDate(q.valid_on)}`}>
                  <span className="text-base">{rupees(q.total_payoff)}</span>
                </Row>
              </dl>
            )}
            {q.installments_until_charge_free ? (
              <p className="text-xs text-slate-500">
                Charge-free after {q.installments_until_charge_free} more installments.
              </p>
            ) : null}
          </div>
        ))}
      </div>
      <Sources evidence={card.evidence} />
    </Frame>
  );
}

function PaymentsCard({ card }: { card: ResultCard }) {
  const rows = card.items.slice(0, 12);
  const status = card.arguments?.status;
  const months = card.arguments?.months;
  const title =
    status === "failed" ? "Failed payments" : status === "success" ? "Successful payments" : "Payments";
  return (
    <Frame title={`${title}${months ? ` · last ${months} months` : ""}`}>
      <table className="w-full text-left text-xs">
        <thead className="text-slate-500">
          <tr>
            <th className="py-1 font-normal">Due</th>
            <th className="py-1 font-normal">Loan</th>
            <th className="py-1 text-right font-normal">Amount</th>
            <th className="py-1 pl-2 font-normal">What happened</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100 align-top">
          {rows.map((p) => (
            <tr key={p.payment_id}>
              <td className="py-1.5 whitespace-nowrap">{shortDate(p.due_date)}</td>
              <td className="py-1.5">{p.product_label}</td>
              <td className="py-1.5 text-right whitespace-nowrap">{rupees(p.amount)}</td>
              <td className="py-1.5 pl-2">
                {p.status === "failed" ? (
                  <>
                    <Badge tone="red">Failed</Badge>{" "}
                    <span className="text-slate-600">{String(p.reason_text ?? "").split(": ").pop()}</span>
                    {p.retry && (
                      <div className="text-slate-500">
                        Retried {shortDate(p.retry.attempted_at)}: {p.retry.status}
                      </div>
                    )}
                    {p.bounce_charge && (
                      <div className="text-slate-500">
                        {p.bounce_charge.applies
                          ? `Bounce charge ${rupees(p.bounce_charge.total)}`
                          : "No bounce charge"}
                      </div>
                    )}
                  </>
                ) : (
                  <Badge tone={p.status === "success" ? "green" : "slate"}>
                    {p.retry_of ? "Retry succeeded" : p.status}
                  </Badge>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {card.items.length > rows.length && (
        <p className="mt-1 text-[11px] text-slate-500">Showing {rows.length} of {card.items.length}.</p>
      )}
      <Sources evidence={card.evidence} />
    </Frame>
  );
}

function LoansCard({ card }: { card: ResultCard }) {
  return (
    <Frame title="Your loans">
      <div className="space-y-2">
        {card.items.map((l) => (
          <div key={l.product_id}>
            <div className="font-medium">{l.product_label}</div>
            <dl>
              <Row label="EMI">
                {rupees(l.emi)} · next due {shortDate(l.next_due_date)}
              </Row>
              <Row label="Outstanding">{rupees(l.outstanding_principal)}</Row>
              <Row label="Rate">
                {pct(l.annual_rate)} {l.rate_type} · {l.remaining_months} months left
              </Row>
            </dl>
          </div>
        ))}
      </div>
      <Sources evidence={card.evidence} />
    </Frame>
  );
}

function CardAccountCard({ card }: { card: ResultCard }) {
  return (
    <Frame title="Card account">
      {card.items.map((c) => (
        <dl key={c.product_id}>
          <Row label="Card">{c.product_label}</Row>
          <Row label="Balance">{rupees(c.current_balance)}</Row>
          <Row label="Available">{rupees(c.available_credit)} of {rupees(c.credit_limit)}</Row>
          <Row label="Statement">
            {rupees(c.statement_balance)} due {shortDate(c.payment_due_date)}
          </Row>
        </dl>
      ))}
      <Sources evidence={card.evidence} />
    </Frame>
  );
}

function TransactionsCard({ card }: { card: ResultCard }) {
  return (
    <Frame title="Card transactions">
      <table className="w-full text-left text-xs">
        <tbody className="divide-y divide-slate-100">
          {card.items.slice(0, 10).map((t) => (
            <tr key={t.transaction_id}>
              <td className="py-1.5 whitespace-nowrap">{shortDate(t.posted_at)}</td>
              <td className="py-1.5">{t.merchant}</td>
              <td className="py-1.5 text-right whitespace-nowrap">{rupees(t.amount)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <Sources evidence={card.evidence} />
    </Frame>
  );
}

function PolicyCard({ card }: { card: ResultCard }) {
  return (
    <Frame title="Policy">
      <div className="space-y-2">
        {card.items.slice(0, 3).map((p) => (
          <div key={`${p.policy_id}-${p.version}`}>
            <div className="text-xs font-medium text-slate-600">
              {p.title} · §{p.section}
            </div>
            <p className="text-xs text-slate-700">{p.clause}</p>
          </div>
        ))}
      </div>
      <Sources evidence={card.evidence} />
    </Frame>
  );
}

export function ResultCardView({ card }: { card: ResultCard }) {
  switch (card.type) {
    case "emi_change":
      return <EmiChangeCard card={card} />;
    case "prepayment":
      return <PrepaymentCard card={card} />;
    case "foreclosure":
      return <ForeclosureCard card={card} />;
    case "payments":
      return <PaymentsCard card={card} />;
    case "loans":
      return <LoansCard card={card} />;
    case "card_account":
      return <CardAccountCard card={card} />;
    case "card_transactions":
      return <TransactionsCard card={card} />;
    case "policy":
      return <PolicyCard card={card} />;
  }
}

// -- dispute and request cards -------------------------------------------------------------

const REQUEST_TYPES: Record<string, string> = {
  loan_payment_dispute: "Loan payment dispute",
  bounce_charge_dispute: "Bounce charge dispute",
  card_transaction_dispute: "Card transaction dispute",
};

export function requestTypeLabel(type: string): string {
  return REQUEST_TYPES[type] ?? type.replace(/_/g, " ");
}

const PROPOSAL_STATUS: Record<string, { label: string; tone: "sky" | "green" | "slate" | "amber" }> = {
  confirmed: { label: "Confirmed · filing…", tone: "sky" },
  submitted: { label: "Filed", tone: "green" },
  cancelled: { label: "Cancelled · nothing filed", tone: "slate" },
  expired: { label: "Expired · nothing filed", tone: "amber" },
  superseded: { label: "Replaced by a newer request", tone: "slate" },
};

const CONTESTED: Record<string, string> = {
  bounce_charge: "Bounce charge",
  debit: "Loan debit",
  card_transaction: "Card transaction",
};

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
  const badge = PROPOSAL_STATUS[status];
  const showItem = proposal.item_amount && proposal.item_amount !== proposal.amount;
  return (
    <Frame
      title="Confirm dispute"
      tone="amber"
      badge={badge ? <Badge tone={badge.tone}>{badge.label}</Badge> : undefined}
    >
      <p className="mb-2 text-xs text-slate-500">Nothing is filed until you confirm.</p>
      <dl className="divide-y divide-slate-100">
        <Row label="Account">{proposal.product_label}</Row>
        <Row label="Disputing">{proposal.description}</Row>
        <Row label={`${CONTESTED[proposal.contested] ?? "Amount"} disputed`}>{rupees(proposal.amount)}</Row>
        {showItem && (
          <Row label={proposal.subject_type === "card_transaction" ? "Transaction" : "Installment"}>
            {rupees(proposal.item_amount)} on {shortDate(proposal.occurred_on)}
          </Row>
        )}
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
            Expires{" "}
            {new Date(proposal.expires_at).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}
          </span>
        </div>
      )}
      {error && <p className="mt-2 text-xs text-red-600">{error}</p>}
    </Frame>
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
  const escalated = request.status === "escalated";
  const title = escalated
    ? "Request escalated"
    : created === false
      ? "Existing request"
      : created
        ? "Request filed"
        : "Service request";
  return (
    <Frame
      title={title}
      tone="emerald"
      badge={<Badge tone={escalated ? "amber" : "green"}>{request.status.replace(/_/g, " ")}</Badge>}
    >
      <div className="mb-2 font-mono text-lg tracking-wide text-slate-900">{request.request_id}</div>
      <dl className="divide-y divide-slate-100">
        <Row label="Type">{requestTypeLabel(request.request_type)}</Row>
        <Row label="Amount disputed">{rupees(request.amount)}</Row>
        <Row label="Opened">{shortDate(request.opened_on ?? request.created_at)}</Row>
        {request.escalated_on && <Row label="Escalated">{shortDate(request.escalated_on)}</Row>}
      </dl>
      <button
        onClick={onRefresh}
        disabled={refreshing}
        className="mt-3 text-xs text-slate-500 underline-offset-2 hover:text-slate-900 hover:underline disabled:opacity-50"
      >
        {refreshing ? "Checking…" : "Refresh status"}
      </button>
    </Frame>
  );
}
