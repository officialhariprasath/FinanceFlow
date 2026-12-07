"""Daily loan must stay ACTIVE when dues are done but late fees remain."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from backend.app.services.payment_service import _maybe_close_daily_loan_after_payment

ZERO = Decimal("0.00")
TODAY = date(2026, 12, 7)


def test_due_only_finished_principal_keeps_loan_open_when_penalty_left(monkeypatch):
    loan = SimpleNamespace(
        remaining_principal=ZERO,
        status="ACTIVE",
        closed_at=None,
    )
    monkeypatch.setattr(
        "backend.app.services.payment_service._daily_loan_penalty_outstanding",
        lambda *_a, **_k: Decimal("1200.00"),
    )
    _maybe_close_daily_loan_after_payment(loan, schedules=[], as_of=TODAY)
    assert loan.status == "ACTIVE"
    assert loan.closed_at is None
    assert loan.remaining_principal == ZERO


def test_principal_and_penalty_cleared_closes_loan(monkeypatch):
    loan = SimpleNamespace(
        remaining_principal=ZERO,
        status="ACTIVE",
        closed_at=None,
    )
    monkeypatch.setattr(
        "backend.app.services.payment_service._daily_loan_penalty_outstanding",
        lambda *_a, **_k: ZERO,
    )
    _maybe_close_daily_loan_after_payment(loan, schedules=[], as_of=TODAY)
    assert loan.status == "CLOSED"
    assert loan.closed_at is not None


def test_principal_still_open_does_not_close(monkeypatch):
    loan = SimpleNamespace(
        remaining_principal=Decimal("100.00"),
        status="ACTIVE",
        closed_at=None,
    )
    called = {"n": 0}

    def _penalty(*_a, **_k):
        called["n"] += 1
        return Decimal("50.00")

    monkeypatch.setattr(
        "backend.app.services.payment_service._daily_loan_penalty_outstanding",
        _penalty,
    )
    _maybe_close_daily_loan_after_payment(loan, schedules=[], as_of=TODAY)
    assert loan.status == "ACTIVE"
    assert called["n"] == 0  # no need to inspect penalty if principal remains


def test_penalty_only_clearing_last_fees_closes_zero_principal_loan(monkeypatch):
    """After DUE_ONLY left loan open at 0 principal, PENALTY_ONLY finish should close."""
    loan = SimpleNamespace(
        remaining_principal=ZERO,
        status="ACTIVE",
        closed_at=None,
    )
    monkeypatch.setattr(
        "backend.app.services.payment_service._daily_loan_penalty_outstanding",
        lambda *_a, **_k: ZERO,
    )
    _maybe_close_daily_loan_after_payment(loan, schedules=[], as_of=TODAY)
    assert loan.status == "CLOSED"
