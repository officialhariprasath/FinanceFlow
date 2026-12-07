"""Option A: cash-location view of capital.

Ledger `available_capital` still includes principal recovered at collection time.
`capital_with_agents` is the principal portion still sitting in agent wallets
(open / unallocated collections). Available to lend is ledger capital minus
that in-transit principal and Owner Account principal reserved.

Open collections are tracked via permanent settlement_payment_allocations
(wallet-collection order on approve), not global payment_date FIFO rebuild.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from backend.app.services.agent_wallet_service import list_all_agent_wallets
from backend.app.services.capital_service import (
    ZERO,
    TWOPLACES,
    get_available_capital,
    get_capital_lent,
    get_or_create_capital_account,
    get_total_capital_added,
)
from backend.app.services.settlement_allocation_service import (
    get_open_collection_rows,
    payment_components as _payment_components,
)


def sum_allocated_components(
    db: Session,
    finance_owner_id: int,
) -> tuple[Decimal, Decimal, Decimal]:
    from sqlalchemy import func

    from backend.app.models.settlement_payment_allocation import (
        SettlementPaymentAllocation,
    )

    settled_rows = (
        db.query(
            func.coalesce(func.sum(SettlementPaymentAllocation.principal_amount), 0),
            func.coalesce(func.sum(SettlementPaymentAllocation.profit_amount), 0),
            func.coalesce(func.sum(SettlementPaymentAllocation.penalty_amount), 0),
        )
        .filter(SettlementPaymentAllocation.finance_owner_id == finance_owner_id)
        .one()
    )
    return (
        Decimal(str(settled_rows[0] or 0)).quantize(TWOPLACES),
        Decimal(str(settled_rows[1] or 0)).quantize(TWOPLACES),
        Decimal(str(settled_rows[2] or 0)).quantize(TWOPLACES),
    )


def unsettled_collection_split(
    db: Session,
    finance_owner_id: int,
) -> dict:
    """Open agent collections = payment amount minus persisted settlement allocations."""
    opens = get_open_collection_rows(db, finance_owner_id)

    unsettled_principal = ZERO
    unsettled_profit = ZERO
    unsettled_penalty = ZERO
    unsettled_total = ZERO
    for row in opens:
        unsettled_principal += Decimal(row["open_principal"])
        unsettled_profit += Decimal(row["open_profit"])
        unsettled_penalty += Decimal(row["open_penalty"])
        unsettled_total += Decimal(row["open_amount"])

    settled_principal, settled_profit, settled_penalty = sum_allocated_components(
        db, finance_owner_id
    )

    wallets = list_all_agent_wallets(db, finance_owner_id)
    wallet_unsettled = sum(
        (
            Decimal(str(w.get("unsettled_balance", w.get("total_balance", 0))))
            for w in wallets
        ),
        ZERO,
    ).quantize(TWOPLACES)

    unsettled_principal = unsettled_principal.quantize(TWOPLACES)
    unsettled_profit = unsettled_profit.quantize(TWOPLACES)
    unsettled_penalty = unsettled_penalty.quantize(TWOPLACES)
    unsettled_total = unsettled_total.quantize(TWOPLACES)

    # Soft scale only for tiny drift vs live wallet (rounding).
    if wallet_unsettled != unsettled_total and unsettled_total > ZERO:
        drift = abs(wallet_unsettled - unsettled_total)
        if drift <= Decimal("0.05"):
            scale = wallet_unsettled / unsettled_total
            unsettled_principal = (unsettled_principal * scale).quantize(TWOPLACES)
            unsettled_profit = (unsettled_profit * scale).quantize(TWOPLACES)
            unsettled_penalty = (
                wallet_unsettled - unsettled_principal - unsettled_profit
            ).quantize(TWOPLACES)
            unsettled_total = wallet_unsettled
    elif unsettled_total == ZERO and wallet_unsettled > ZERO:
        unsettled_total = wallet_unsettled
        unsettled_principal = wallet_unsettled
        unsettled_profit = ZERO
        unsettled_penalty = ZERO

    return {
        "unsettled_total": unsettled_total.quantize(TWOPLACES),
        "capital_with_agents": unsettled_principal.quantize(TWOPLACES),
        "profit_with_agents": unsettled_profit.quantize(TWOPLACES),
        "penalty_with_agents": unsettled_penalty.quantize(TWOPLACES),
        "settled_principal": settled_principal,
        "settled_profit": settled_profit,
        "settled_penalty": settled_penalty,
        "wallet_unsettled": wallet_unsettled,
    }


def split_settlement_amount(
    db: Session,
    finance_owner_id: int,
    settlement_amount: Decimal,
    *,
    agent_id: int | None = None,
) -> dict:
    """Allocate a settlement amount against open collections (wallet order)."""
    from backend.app.services.settlement_allocation_service import (
        split_settlement_amount as _split,
    )

    return _split(
        db, finance_owner_id, settlement_amount, agent_id=agent_id
    )


def get_available_to_lend(db: Session, finance_owner_id: int) -> Decimal:
    from backend.app.services.owner_cash_service import get_owner_account_principal_reserved

    ledger = get_available_capital(db, finance_owner_id)
    split = unsettled_collection_split(db, finance_owner_id)
    owner_reserved = get_owner_account_principal_reserved(db, finance_owner_id)
    return (ledger - split["capital_with_agents"] - owner_reserved).quantize(TWOPLACES)


def get_capital_location_summary(
    db: Session,
    finance_owner_id: int,
    *,
    apply_repairs: bool = True,
) -> dict:
    from backend.app.services.owner_cash_service import get_owner_account_principal_reserved

    if apply_repairs:
        try:
            from backend.app.services.capital_repair_service import (
                ensure_standard_payment_ledger_parity,
            )

            ensure_standard_payment_ledger_parity(db, finance_owner_id)
        except Exception:
            db.rollback()
        try:
            from backend.app.services.settlement_allocation_service import (
                ensure_settlement_allocations,
            )

            ensure_settlement_allocations(db, finance_owner_id)
        except Exception:
            db.rollback()

    account = get_or_create_capital_account(db, finance_owner_id)
    ledger_available = get_available_capital(db, finance_owner_id)
    split = unsettled_collection_split(db, finance_owner_id)
    owner_reserved = get_owner_account_principal_reserved(db, finance_owner_id)
    available_to_lend = (
        ledger_available - split["capital_with_agents"] - owner_reserved
    ).quantize(TWOPLACES)
    capital_lent = get_capital_lent(db, finance_owner_id)
    total_added = get_total_capital_added(db, account.id)

    return {
        "available_capital": available_to_lend,
        "ledger_capital": ledger_available,
        "available_to_lend": available_to_lend,
        "capital_with_agents": split["capital_with_agents"],
        "profit_with_agents": split["profit_with_agents"],
        "penalty_with_agents": split["penalty_with_agents"],
        "unsettled_with_agents": split["unsettled_total"],
        "owner_account_principal": owner_reserved,
        "capital_with_owner": available_to_lend,
        "total_capital_added": total_added,
        "capital_currently_lent": capital_lent,
        "currency": account.currency,
        "over_lent_against_unsettled": available_to_lend < ZERO,
    }
