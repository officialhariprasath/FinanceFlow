"""Edge cases for penalty as a third money component (collect → settle → owner)."""

from decimal import Decimal
from types import SimpleNamespace

from backend.app.services.capital_location_service import unsettled_collection_split
from backend.app.services.payment_allocation_service import allocate_payment_amount
from backend.app.services.settlement_allocation_service import (
    allocate_against_open_rows,
    split_settlement_amount,
)

ZERO = Decimal("0.00")


def _open(pid, amount, principal, profit, penalty=ZERO, agent_id=3):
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


def test_allocate_profit_principal_then_penalty():
    principal, profit, penalty = allocate_payment_amount(
        Decimal("170.00"),
        profit_remaining=Decimal("20.00"),
        principal_remaining=Decimal("100.00"),
        penalty_remaining=Decimal("50.00"),
    )
    assert profit == Decimal("20.00")
    assert principal == Decimal("100.00")
    assert penalty == Decimal("50.00")


def test_allocate_partial_stops_before_penalty():
    principal, profit, penalty = allocate_payment_amount(
        Decimal("90.00"),
        profit_remaining=Decimal("20.00"),
        principal_remaining=Decimal("100.00"),
        penalty_remaining=Decimal("50.00"),
    )
    assert profit == Decimal("20.00")
    assert principal == Decimal("70.00")
    assert penalty == ZERO


def test_allocate_covers_penalty_after_installment():
    principal, profit, penalty = allocate_payment_amount(
        Decimal("140.00"),
        profit_remaining=Decimal("20.00"),
        principal_remaining=Decimal("100.00"),
        penalty_remaining=Decimal("50.00"),
    )
    assert profit == Decimal("20.00")
    assert principal == Decimal("100.00")
    assert penalty == Decimal("20.00")


def test_unsettled_split_keeps_penalty_separate(monkeypatch):
    opens = [
        _open(
            1,
            Decimal("170.00"),
            Decimal("100.00"),
            Decimal("20.00"),
            Decimal("50.00"),
        )
    ]
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.get_open_collection_rows",
        lambda *_a, **_k: opens,
    )
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.sum_allocated_components",
        lambda *_a, **_k: (ZERO, ZERO, ZERO),
    )
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.list_all_agent_wallets",
        lambda *_a, **_k: [
            {"unsettled_balance": Decimal("170.00"), "total_balance": Decimal("170.00")}
        ],
    )
    split = unsettled_collection_split(SimpleNamespace(), finance_owner_id=2)
    assert split["unsettled_total"] == Decimal("170.00")
    assert split["capital_with_agents"] == Decimal("100.00")
    assert split["profit_with_agents"] == Decimal("20.00")
    assert split["penalty_with_agents"] == Decimal("50.00")
    assert (
        split["capital_with_agents"]
        + split["profit_with_agents"]
        + split["penalty_with_agents"]
        == split["unsettled_total"]
    )


def test_unsettled_split_derives_penalty_without_allocation(monkeypatch):
    # Open rows already carry derived penalty components.
    opens = [
        _open(
            1,
            Decimal("170.00"),
            Decimal("100.00"),
            Decimal("20.00"),
            Decimal("50.00"),
        )
    ]
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.get_open_collection_rows",
        lambda *_a, **_k: opens,
    )
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.sum_allocated_components",
        lambda *_a, **_k: (ZERO, ZERO, ZERO),
    )
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.list_all_agent_wallets",
        lambda *_a, **_k: [
            {"unsettled_balance": Decimal("170.00"), "total_balance": Decimal("170.00")}
        ],
    )
    split = unsettled_collection_split(SimpleNamespace(), finance_owner_id=2)
    assert split["penalty_with_agents"] == Decimal("50.00")


def test_settlement_split_three_way_full_payment(monkeypatch):
    opens = [
        _open(
            1,
            Decimal("170.00"),
            Decimal("100.00"),
            Decimal("20.00"),
            Decimal("50.00"),
        )
    ]
    monkeypatch.setattr(
        "backend.app.services.settlement_allocation_service.get_open_collection_rows",
        lambda *_a, **_k: opens,
    )
    split = split_settlement_amount(SimpleNamespace(), 2, Decimal("170.00"))
    assert split["principal_amount"] == Decimal("100.00")
    assert split["profit_amount"] == Decimal("20.00")
    assert split["penalty_amount"] == Decimal("50.00")
    assert (
        split["principal_amount"] + split["profit_amount"] + split["penalty_amount"]
        == Decimal("170.00")
    )


def test_settlement_split_partial_takes_proportional_penalty(monkeypatch):
    opens = [
        _open(
            1,
            Decimal("170.00"),
            Decimal("100.00"),
            Decimal("20.00"),
            Decimal("50.00"),
        )
    ]
    monkeypatch.setattr(
        "backend.app.services.settlement_allocation_service.get_open_collection_rows",
        lambda *_a, **_k: opens,
    )
    split = split_settlement_amount(SimpleNamespace(), 2, Decimal("85.00"))
    assert split["principal_amount"] == Decimal("50.00")
    assert split["profit_amount"] == Decimal("10.00")
    assert split["penalty_amount"] == Decimal("25.00")


def test_settlement_skips_already_closed_opens(monkeypatch):
    # Only payment 2 still open after prior allocation of payment 1.
    opens = [
        _open(
            2,
            Decimal("170.00"),
            Decimal("100.00"),
            Decimal("20.00"),
            Decimal("50.00"),
        )
    ]
    monkeypatch.setattr(
        "backend.app.services.settlement_allocation_service.get_open_collection_rows",
        lambda *_a, **_k: opens,
    )
    split = split_settlement_amount(SimpleNamespace(), 2, Decimal("170.00"))
    assert split["principal_amount"] == Decimal("100.00")
    assert split["profit_amount"] == Decimal("20.00")
    assert split["penalty_amount"] == Decimal("50.00")
    assert split["allocations"][0]["payment_id"] == 2


def test_unsettled_after_partial_settlement_keeps_remaining_penalty(monkeypatch):
    opens = [
        _open(
            1,
            Decimal("85.00"),
            Decimal("50.00"),
            Decimal("10.00"),
            Decimal("25.00"),
        )
    ]
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.get_open_collection_rows",
        lambda *_a, **_k: opens,
    )
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.sum_allocated_components",
        lambda *_a, **_k: (
            Decimal("50.00"),
            Decimal("10.00"),
            Decimal("25.00"),
        ),
    )
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.list_all_agent_wallets",
        lambda *_a, **_k: [
            {"unsettled_balance": Decimal("85.00"), "total_balance": Decimal("85.00")}
        ],
    )
    split = unsettled_collection_split(SimpleNamespace(), finance_owner_id=2)
    assert split["unsettled_total"] == Decimal("85.00")
    assert split["capital_with_agents"] == Decimal("50.00")
    assert split["profit_with_agents"] == Decimal("10.00")
    assert split["penalty_with_agents"] == Decimal("25.00")


def test_zero_penalty_payments_unchanged(monkeypatch):
    opens = [_open(1, Decimal("120.00"), Decimal("100.00"), Decimal("20.00"), ZERO)]
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.get_open_collection_rows",
        lambda *_a, **_k: opens,
    )
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.sum_allocated_components",
        lambda *_a, **_k: (ZERO, ZERO, ZERO),
    )
    monkeypatch.setattr(
        "backend.app.services.capital_location_service.list_all_agent_wallets",
        lambda *_a, **_k: [
            {"unsettled_balance": Decimal("120.00"), "total_balance": Decimal("120.00")}
        ],
    )
    split = unsettled_collection_split(SimpleNamespace(), finance_owner_id=2)
    assert split["penalty_with_agents"] == ZERO

    monkeypatch.setattr(
        "backend.app.services.settlement_allocation_service.get_open_collection_rows",
        lambda *_a, **_k: opens,
    )
    settle = split_settlement_amount(SimpleNamespace(), 2, Decimal("120.00"))
    assert settle["penalty_amount"] == ZERO
    assert settle["principal_amount"] == Decimal("100.00")
    assert settle["profit_amount"] == Decimal("20.00")


def test_partial_then_remainder_allocation():
    opens = [
        _open(
            1,
            Decimal("170.00"),
            Decimal("100.00"),
            Decimal("20.00"),
            Decimal("50.00"),
        )
    ]
    first = allocate_against_open_rows(opens, Decimal("85.00"))
    assert first["principal_amount"] == Decimal("50.00")
    # Simulate remaining open after first persist
    remaining = [
        _open(
            1,
            Decimal("85.00"),
            Decimal("50.00"),
            Decimal("10.00"),
            Decimal("25.00"),
        )
    ]
    second = allocate_against_open_rows(remaining, Decimal("85.00"))
    assert second["principal_amount"] == Decimal("50.00")
    assert second["penalty_amount"] == Decimal("25.00")
