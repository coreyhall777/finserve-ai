from __future__ import annotations

from datetime import date

from app.session_state import MAX_PAYMENTS, SessionReferences


def refs() -> SessionReferences:
    return SessionReferences(date(2026, 12, 10))


def test_empty_render_has_only_date():
    assert refs().render() == "Today's date is 2026-12-10."


def test_products_payments_and_focus():
    r = refs()
    r.observe("crm_mcp", "list_products", {}, [
        {"product_id": "ln_P4x8q2", "product_type": "personal_loan", "display_label": "Personal Loan ••4821"}])
    r.observe("payment_mcp", "list_payments", {}, [
        {"payment_id": "pay_1", "product_label": "Personal Loan ••4821", "due_date": "2026-09-05",
         "amount": "15653.41", "status": "failed", "reason_text": "insufficient funds"}])
    r.observe("loan_mcp", "compare_emi", {"product_id": "ln_P4x8q2"}, {"product_id": "ln_P4x8q2"})
    text = r.render()
    assert "ln_P4x8q2 = Personal Loan ••4821" in text
    assert "pay_1 = Personal Loan ••4821, due 2026-09-05, ₹15,653.41, failed: insufficient funds" in text
    assert "Loan the customer is currently discussing: ln_P4x8q2" in text


def test_proposal_cleared_when_request_filed():
    r = refs()
    r.observe("service_mcp", "prepare_dispute", {}, {"proposal": {
        "proposal_id": "prp_1", "requires_confirmation": True, "subject_id": "pay_1",
        "description": "Loan debit of ₹15,653.41"}, "existing_request": None})
    assert "Pending proposal: prp_1" in r.render()
    r.observe("service_mcp", "submit_dispute", {}, {"request": {
        "request_id": "SR-2026-ABC123", "status": "submitted", "subject_id": "pay_1",
        "request_type": "loan_payment_dispute"}, "created": True})
    text = r.render()
    assert "Pending proposal" not in text and "SR-2026-ABC123" in text


def test_payments_are_bounded():
    r = refs()
    for i in range(MAX_PAYMENTS + 5):
        r.observe("payment_mcp", "list_payments", {}, [
            {"payment_id": f"pay_{i}", "amount": "1", "status": "success", "due_date": "2026-01-01"}])
    assert len(r.payments) == MAX_PAYMENTS and "pay_0 " not in r.render()


def test_customer_level_comparison_focuses_the_changed_loan():
    r = refs()
    r.observe("loan_mcp", "compare_emi", {}, [
        {"product_id": "ln_P4x8q2", "product_label": "Personal Loan ••4821", "difference": "156.83"},
        {"product_id": "ln_H2m6t1", "product_label": "Home Improvement Loan ••7730", "difference": "0.00"}])
    assert r.loan_in_focus == "ln_P4x8q2"


def test_decision_applies_only_in_the_turn_after_the_proposal():
    r = refs()
    r.turn_seq = 4
    r.observe("service_mcp", "prepare_dispute", {}, {"proposal": {
        "proposal_id": "prp_1", "requires_confirmation": True, "subject_id": "pay_1"}})
    assert r.awaiting_decision() is None  # same turn: the customer has not answered yet
    r.turn_seq = 5
    assert r.awaiting_decision()["proposal_id"] == "prp_1"
    r.turn_seq = 6
    assert r.awaiting_decision() is None  # a later "yes" may be about something else
    assert r.pending is not None  # still pending for the button
    r.clear_proposal()
    assert r.pending is None and "Pending proposal" not in r.render()
