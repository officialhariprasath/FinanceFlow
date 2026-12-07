"""Settlement payment allocation helpers and guards."""

from decimal import Decimal
from types import SimpleNamespace

from backend.app.services.settlement_allocation_service import (
    allocate_against_open_rows,
    preview_settlement_allocation_backfill,
)


def test_allocate_idempotent_math_empty_amount():
    split = allocate_against_open_rows([], Decimal("0.00"))
    assert split["principal_amount"] == Decimal("0.00")
    assert split["allocations"] == []


def test_allocate_fallback_leftover_as_principal():
    opens = [
        {
            "payment_id": 1,
            "agent_id": 3,
            "open_amount": Decimal("50.00"),
            "open_principal": Decimal("40.00"),
            "open_profit": Decimal("10.00"),
            "open_penalty": Decimal("0.00"),
            "payment": None,
            "sort_key": (None, 1, 1),
        }
    ]
    split = allocate_against_open_rows(opens, Decimal("80.00"))
    assert split["settlement_amount"] == Decimal("80.00")
    assert split["principal_amount"] == Decimal("70.00")  # 40 + leftover 30
    assert split["profit_amount"] == Decimal("10.00")


def test_preview_backfill_no_settlements(monkeypatch):
    class _Q:
        def filter(self, *a, **k):
            return self

        def order_by(self, *a, **k):
            return self

        def all(self):
            return []

        def first(self):
            return None

    class _DB:
        def query(self, *a, **k):
            return _Q()

    preview = preview_settlement_allocation_backfill(_DB(), finance_owner_id=2)
    assert preview["repair_needed"] is False
    assert preview["settlement_count"] == 0


def test_payment_has_allocations_true(monkeypatch):
    from backend.app.services import settlement_allocation_service as svc

    class _Q:
        def filter(self, *a, **k):
            return self

        def first(self):
            return SimpleNamespace(id=1)

    class _DB:
        def query(self, *a, **k):
            return _Q()

    assert svc.payment_has_allocations(_DB(), payment_id=99) is True


def test_payment_has_allocations_false():
    from backend.app.services import settlement_allocation_service as svc

    class _Q:
        def filter(self, *a, **k):
            return self

        def first(self):
            return None

    class _DB:
        def query(self, *a, **k):
            return _Q()

    assert svc.payment_has_allocations(_DB(), payment_id=99) is False
