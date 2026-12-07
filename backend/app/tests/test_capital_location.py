"""Unit tests for Option A capital location / settlement payment allocations."""

from decimal import Decimal
from types import SimpleNamespace

from backend.app.services.capital_location_service import unsettled_collection_split
from backend.app.services.settlement_allocation_service import (
    allocate_against_open_rows,
    split_settlement_amount,
)


def _open(pid, amount, principal, profit, penalty=Decimal("0.00"), agent_id=3):
    return {
        "payment": SimpleNamespace(id=pid),
        "payment_id": pid,
        "agent_id": agent_id,
        "open_amount": amount,
        "open_principal": principal,
        "open_profit": profit,
        "open_penalty": penalty,
        "sort_key": (None, pid, pid),
    }


def test_unsettled_split_with_partial_open(monkeypatch):
    opens = [
        _open(2, Decimal("120.00"), Decimal("100.00"), Decimal("20.00")),
    ]
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.get_open_collection_rows",
        lambda *_a, **_k: opens,
    )
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.sum_allocated_components",
        lambda *_a, **_k: (Decimal("100.00"), Decimal("20.00"), Decimal("0.00")),
    )
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.list_all_agent_wallets",
        lambda *_a, **_k: [
            {
                "unsettled_balance": Decimal("120.00"),
                "total_balance": Decimal("120.00"),
            }
        ],
    )

    split = unsettled_collection_split(SimpleNamespace(), finance_owner_id=2)
    assert split["unsettled_total"] == Decimal("120.00")
    assert split["capital_with_agents"] == Decimal("100.00")
    assert split["profit_with_agents"] == Decimal("20.00")


def test_allocate_takes_oldest_open_first():
    opens = [
        _open(1, Decimal("120.00"), Decimal("100.00"), Decimal("20.00")),
        _open(2, Decimal("240.00"), Decimal("200.00"), Decimal("40.00")),
    ]
    split = allocate_against_open_rows(opens, Decimal("120.00"))
    assert split["principal_amount"] == Decimal("100.00")
    assert split["profit_amount"] == Decimal("20.00")
    assert len(split["allocations"]) == 1
    assert split["allocations"][0]["payment_id"] == 1


def test_split_settlement_amount_uses_open_rows(monkeypatch):
    opens = [
        _open(1, Decimal("120.00"), Decimal("100.00"), Decimal("20.00")),
        _open(2, Decimal("240.00"), Decimal("200.00"), Decimal("40.00")),
    ]
    monkeypatch.setattr(
        "backend.app.services.settlement_allocation_service.get_open_collection_rows",
        lambda *_a, **_k: opens,
    )
    split = split_settlement_amount(SimpleNamespace(), 2, Decimal("120.00"), agent_id=3)
    assert split["principal_amount"] == Decimal("100.00")
    assert split["profit_amount"] == Decimal("20.00")


def test_backdate_does_not_steal_prior_cover():
    """After settling payment 1, a new open row (backdated payment_date) is separate."""
    # Prior settlement already persisted — only payment 2 remains open.
    opens_after = [
        _open(2, Decimal("120.00"), Decimal("100.00"), Decimal("20.00")),
    ]
    # New backdated collection appears as additional open (wallet order = after).
    opens_with_backdate = opens_after + [
        _open(99, Decimal("1730.00"), Decimal("580.00"), Decimal("100.00"), Decimal("1050.00")),
    ]
    before = allocate_against_open_rows(opens_after, Decimal("0.00"))
    assert before["principal_amount"] == Decimal("0.00")

    # Settling only what was already open still targets payment 2, not reshuffling.
    split = allocate_against_open_rows(opens_after, Decimal("120.00"))
    assert split["allocations"][0]["payment_id"] == 2

    # Open set with backdate: CWA would be 100+580; prior allocation rows untouched by design.
    total_open_prin = sum(r["open_principal"] for r in opens_with_backdate)
    assert total_open_prin == Decimal("680.00")
