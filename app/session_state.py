"""Verified references for one conversation.

Earlier tool calls are trimmed from the model's context at each turn, so facts the customer
may refer back to ("the September one", "that loan") are kept here instead. Entries come
only from successful tool results in this session, never from model text. They carry
references the model may pass to later calls; the servers still enforce ownership.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import date
from typing import Any

MAX_PAYMENTS = 12
MAX_TRANSACTIONS = 10
MAX_REQUESTS = 5
LOAN_OPERATIONS = {"compare_emi", "simulate_prepayment", "get_foreclosure_quote"}


def _bounded_put(store: OrderedDict, key: str, value: Any, limit: int) -> None:
    store.pop(key, None)
    store[key] = value
    while len(store) > limit:
        store.popitem(last=False)


def _rupees(value: Any) -> str:
    try:
        return f"₹{float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value)


class SessionReferences:
    def __init__(self, today: date, unavailable: list[str] | None = None) -> None:
        self.today = today
        self.unavailable = unavailable or []
        self.products: dict[str, str] = {}
        self.payments: OrderedDict[str, str] = OrderedDict()
        self.transactions: OrderedDict[str, str] = OrderedDict()
        self.requests: OrderedDict[str, str] = OrderedDict()
        self.proposal: str | None = None
        self._proposal_subject: str | None = None
        # The pending proposal as returned by prepare_dispute, and the turn it was shown in.
        # A spoken or typed decision only applies in the turn right after it was shown.
        self.pending: dict[str, Any] | None = None
        self.turn_seq = 0
        self.loan_in_focus: str | None = None

    # -- observation ---------------------------------------------------------------------

    def observe(self, router: str, operation: str, arguments: dict[str, Any], data: Any,
                evidence: list[dict[str, Any]] | None = None) -> None:
        """Record references from one successful call result."""
        if operation in LOAN_OPERATIONS:
            if isinstance(arguments.get("product_id"), str):
                self.loan_in_focus = arguments["product_id"]
            elif isinstance(data, list):
                # Customer-level comparison: the loan whose EMI changed is the one discussed.
                changed = [d for d in data if isinstance(d, dict)
                           and d.get("difference") not in (None, "0.00")]
                if len(changed) == 1:
                    self.loan_in_focus = changed[0].get("product_id")
        for item in _walk(data):
            self._observe_item(item)

    def _observe_item(self, d: dict[str, Any]) -> None:
        if "payment_id" in d and "amount" in d and "status" in d:
            label = d.get("product_label", d.get("product_id", ""))
            reason = f": {d['reason_text']}" if d.get("reason_text") else ""
            _bounded_put(self.payments, d["payment_id"],
                         f"{label}, due {d.get('due_date')}, {_rupees(d['amount'])}, "
                         f"{d['status']}{reason}", MAX_PAYMENTS)
        if "transaction_id" in d and "merchant" in d:
            _bounded_put(self.transactions, d["transaction_id"],
                         f"{_rupees(d.get('amount'))} at {d['merchant']} on "
                         f"{str(d.get('posted_at', ''))[:10]} ({d.get('product_label', '')})",
                         MAX_TRANSACTIONS)
        if "product_id" in d and ("display_label" in d or "product_label" in d):
            label = d.get("display_label") or d.get("product_label")
            extra = f", {d['rate_type']} rate" if d.get("rate_type") else ""
            kind = d.get("product_type", "")
            self.products[d["product_id"]] = f"{label}{extra}" + (f" ({kind})" if kind else "")
        if "proposal_id" in d and d.get("requires_confirmation"):
            self.proposal = (f"{d['proposal_id']}: dispute of {d.get('description', d.get('subject_id'))}, "
                             "awaiting the customer's confirmation")
            self._proposal_subject = d.get("subject_id")
            self.pending = {**d, "turn_seq": self.turn_seq}
        if "request_id" in d and "status" in d:
            _bounded_put(self.requests, d["request_id"],
                         f"{d.get('request_type', 'request')}, status {d['status']}", MAX_REQUESTS)
            if self.proposal and d.get("subject_id") == self._proposal_subject:
                self.clear_proposal()

    def clear_proposal(self) -> None:
        self.proposal = None
        self._proposal_subject = None
        self.pending = None

    def awaiting_decision(self) -> dict[str, Any] | None:
        """The proposal a short yes or no now refers to: one shown in the previous turn."""
        if self.pending and self.pending["turn_seq"] == self.turn_seq - 1:
            return self.pending
        return None

    # -- rendering -----------------------------------------------------------------------

    def render(self) -> str:
        lines = [f"Today's date is {self.today.isoformat()}."]
        if self.unavailable:
            lines.append("Not available to this customer in this session: "
                         + "; ".join(self.unavailable) + ". If asked for these, say so "
                         "plainly without calling any tool.")
        if not (self.products or self.payments or self.transactions or self.requests or self.proposal):
            return "\n".join(lines)
        lines.append("Verified references from this conversation (from earlier tool results; "
                     "use them as arguments instead of looking them up again, but refresh "
                     "figures that may have changed):")
        if self.products:
            lines.append("- Products: " + "; ".join(f"{k} = {v}" for k, v in self.products.items()))
        if self.loan_in_focus:
            label = self.products.get(self.loan_in_focus, "")
            lines.append(f"- Loan the customer is currently discussing: {self.loan_in_focus} "
                         f"{label}. Use it only to resolve \"it\", \"that loan\" or \"this loan\", or a "
                         "question that needs one loan and names none (such as a prepayment amount). "
                         "Questions about the customer in general (\"am I eligible\", \"what are my "
                         "options\", \"my loans\") cover all their loans: omit product_id.")
        if self.payments:
            lines.append("- Payments seen: " + "; ".join(f"{k} = {v}" for k, v in self.payments.items()))
        if self.transactions:
            lines.append("- Card transactions seen: "
                         + "; ".join(f"{k} = {v}" for k, v in self.transactions.items()))
        if self.proposal:
            lines.append(f"- Pending proposal: {self.proposal}")
        if self.requests:
            lines.append("- Service requests: " + "; ".join(f"{k} = {v}" for k, v in self.requests.items()))
        return "\n".join(lines)


def _walk(data: Any):
    if isinstance(data, dict):
        yield data
        for value in data.values():
            yield from _walk(value)
    elif isinstance(data, list):
        for value in data:
            yield from _walk(value)
