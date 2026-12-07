"""Permanent settlement↔payment allocations (wallet-collection order).

Replaces global payment_date FIFO rebuild so backdated collections cannot
reshuffle already-cleared settlement cover.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from backend.app.models.agent_ledger_entry import AgentLedgerEntry
from backend.app.models.agent_settlement import AgentSettlement
from backend.app.models.enums import AgentLedgerEntryType, SettlementStatus
from backend.app.models.payment import Payment
from backend.app.models.settlement_payment_allocation import SettlementPaymentAllocation
from backend.app.services.capital_service import TWOPLACES, ZERO

COMPLETED = {
    SettlementStatus.COMPLETED.value,
    SettlementStatus.APPROVED.value,
}


def payment_components(payment: Payment) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Return (amount, principal, profit, penalty) for an agent collection."""
    amount = Decimal(payment.amount_paid or ZERO).quantize(TWOPLACES)
    principal = Decimal(payment.principal_paid or ZERO).quantize(TWOPLACES)
    profit = Decimal(payment.interest_paid or ZERO).quantize(TWOPLACES)
    allocation = getattr(payment, "allocation", None)
    if allocation is not None and getattr(allocation, "late_fee_amount", None) is not None:
        penalty = Decimal(allocation.late_fee_amount or ZERO).quantize(TWOPLACES)
    else:
        penalty = max(amount - principal - profit, ZERO).quantize(TWOPLACES)
    components = (principal + profit + penalty).quantize(TWOPLACES)
    if amount > ZERO and components != amount:
        penalty = max(amount - principal - profit, ZERO).quantize(TWOPLACES)
    return amount, principal, profit, penalty


def allocated_amount_by_payment(
    db: Session,
    finance_owner_id: int,
    *,
    payment_ids: list[int] | None = None,
) -> dict[int, Decimal]:
    q = db.query(
        SettlementPaymentAllocation.payment_id,
        func.coalesce(func.sum(SettlementPaymentAllocation.amount), 0),
    ).filter(SettlementPaymentAllocation.finance_owner_id == finance_owner_id)
    if payment_ids is not None:
        if not payment_ids:
            return {}
        q = q.filter(SettlementPaymentAllocation.payment_id.in_(payment_ids))
    q = q.group_by(SettlementPaymentAllocation.payment_id)
    return {
        int(pid): Decimal(str(total or 0)).quantize(TWOPLACES) for pid, total in q.all()
    }


def payment_has_allocations(db: Session, payment_id: int) -> bool:
    row = (
        db.query(SettlementPaymentAllocation.id)
        .filter(SettlementPaymentAllocation.payment_id == payment_id)
        .first()
    )
    return row is not None


def _collection_order_keys(
    db: Session,
    finance_owner_id: int,
    payment_ids: list[int],
) -> dict[int, tuple]:
    """Earliest COLLECTION ledger (created_at, id) per payment — wallet arrival order."""
    if not payment_ids:
        return {}
    rows = (
        db.query(
            AgentLedgerEntry.payment_id,
            func.min(AgentLedgerEntry.created_at),
            func.min(AgentLedgerEntry.id),
        )
        .filter(
            AgentLedgerEntry.finance_owner_id == finance_owner_id,
            AgentLedgerEntry.entry_type == AgentLedgerEntryType.COLLECTION.value,
            AgentLedgerEntry.payment_id.in_(payment_ids),
        )
        .group_by(AgentLedgerEntry.payment_id)
        .all()
    )
    return {
        int(pid): (created_at or datetime.min, int(entry_id or 0))
        for pid, created_at, entry_id in rows
    }


def get_open_collection_rows(
    db: Session,
    finance_owner_id: int,
    *,
    agent_id: int | None = None,
) -> list[dict[str, Any]]:
    """Open (unallocated) agent collections in wallet-collection order."""
    q = (
        db.query(Payment)
        .options(joinedload(Payment.allocation))
        .filter(
            Payment.finance_owner_id == finance_owner_id,
            Payment.collected_by_agent_id.isnot(None),
        )
    )
    if agent_id is not None:
        q = q.filter(Payment.collected_by_agent_id == agent_id)
    payments = q.all()
    if not payments:
        return []

    payment_ids = [int(p.id) for p in payments]
    allocated = allocated_amount_by_payment(db, finance_owner_id, payment_ids=payment_ids)
    order_keys = _collection_order_keys(db, finance_owner_id, payment_ids)

    opens: list[dict[str, Any]] = []
    for payment in payments:
        amount, principal, profit, penalty = payment_components(payment)
        if amount <= ZERO:
            continue
        already = allocated.get(int(payment.id), ZERO)
        open_amt = (amount - already).quantize(TWOPLACES)
        if open_amt <= ZERO:
            continue
        if already <= ZERO:
            open_principal, open_profit, open_penalty = principal, profit, penalty
        else:
            # Remaining components proportional to open cash on this payment.
            ratio = open_amt / amount
            open_principal = (principal * ratio).quantize(TWOPLACES)
            open_profit = (profit * ratio).quantize(TWOPLACES)
            open_penalty = (open_amt - open_principal - open_profit).quantize(TWOPLACES)

        created_at, entry_id = order_keys.get(
            int(payment.id),
            (getattr(payment, "created_at", None) or datetime.min, int(payment.id)),
        )
        opens.append(
            {
                "payment": payment,
                "payment_id": int(payment.id),
                "agent_id": int(payment.collected_by_agent_id),
                "open_amount": open_amt,
                "open_principal": open_principal,
                "open_profit": open_profit,
                "open_penalty": open_penalty,
                "sort_key": (created_at, entry_id, int(payment.id)),
            }
        )

    opens.sort(key=lambda row: row["sort_key"])
    return opens


def allocate_against_open_rows(
    open_rows: list[dict[str, Any]],
    settlement_amount: Decimal,
) -> dict[str, Any]:
    """Pure allocation math against precomputed open rows (oldest wallet order)."""
    amount = Decimal(settlement_amount).quantize(TWOPLACES)
    if amount <= ZERO:
        return {
            "settlement_amount": ZERO,
            "principal_amount": ZERO,
            "profit_amount": ZERO,
            "penalty_amount": ZERO,
            "allocations": [],
            "unallocated_remainder": ZERO,
        }

    need = amount
    principal_part = ZERO
    profit_part = ZERO
    penalty_part = ZERO
    allocations: list[dict[str, Any]] = []

    for row in open_rows:
        if need <= ZERO:
            break
        uncovered = Decimal(row["open_amount"])
        if uncovered <= ZERO:
            continue
        take = min(need, uncovered)
        ratio = take / uncovered
        take_principal = (Decimal(row["open_principal"]) * ratio).quantize(TWOPLACES)
        take_profit = (Decimal(row["open_profit"]) * ratio).quantize(TWOPLACES)
        take_penalty = (take - take_principal - take_profit).quantize(TWOPLACES)
        allocations.append(
            {
                "payment_id": row["payment_id"],
                "agent_id": row["agent_id"],
                "amount": take,
                "principal_amount": take_principal,
                "profit_amount": take_profit,
                "penalty_amount": take_penalty,
                "payment": row.get("payment"),
            }
        )
        principal_part += take_principal
        profit_part += take_profit
        penalty_part += take_penalty
        need -= take

    if need > ZERO:
        # Fallback: leftover treated as principal (wallet had cash without payment match).
        principal_part += need
        need = ZERO

    principal_part = principal_part.quantize(TWOPLACES)
    profit_part = profit_part.quantize(TWOPLACES)
    penalty_part = (amount - principal_part - profit_part).quantize(TWOPLACES)
    return {
        "settlement_amount": amount,
        "principal_amount": principal_part,
        "profit_amount": profit_part,
        "penalty_amount": penalty_part,
        "allocations": allocations,
        "unallocated_remainder": need.quantize(TWOPLACES),
    }


def split_settlement_amount(
    db: Session,
    finance_owner_id: int,
    settlement_amount: Decimal,
    *,
    agent_id: int | None = None,
) -> dict:
    opens = get_open_collection_rows(db, finance_owner_id, agent_id=agent_id)
    return allocate_against_open_rows(opens, settlement_amount)


def persist_allocations(
    db: Session,
    finance_owner_id: int,
    settlement_id: int,
    allocation_rows: list[dict[str, Any]],
) -> list[SettlementPaymentAllocation]:
    created: list[SettlementPaymentAllocation] = []
    for row in allocation_rows:
        amt = Decimal(row["amount"]).quantize(TWOPLACES)
        if amt <= ZERO:
            continue
        alloc = SettlementPaymentAllocation(
            finance_owner_id=finance_owner_id,
            settlement_id=settlement_id,
            payment_id=int(row["payment_id"]),
            agent_id=int(row["agent_id"]),
            amount=amt,
            principal_amount=Decimal(row["principal_amount"]).quantize(TWOPLACES),
            profit_amount=Decimal(row["profit_amount"]).quantize(TWOPLACES),
            penalty_amount=Decimal(row["penalty_amount"]).quantize(TWOPLACES),
        )
        db.add(alloc)
        created.append(alloc)
    if created:
        db.flush()
    return created


def allocate_and_persist_settlement(
    db: Session,
    finance_owner_id: int,
    settlement: AgentSettlement,
) -> dict:
    """Allocate settlement.total_amount to this agent's open collections and persist."""
    existing = (
        db.query(SettlementPaymentAllocation.id)
        .filter(SettlementPaymentAllocation.settlement_id == settlement.id)
        .first()
    )
    if existing is not None:
        # Already allocated — return stored sums.
        rows = (
            db.query(SettlementPaymentAllocation)
            .filter(SettlementPaymentAllocation.settlement_id == settlement.id)
            .all()
        )
        principal = sum((Decimal(r.principal_amount or 0) for r in rows), ZERO)
        profit = sum((Decimal(r.profit_amount or 0) for r in rows), ZERO)
        penalty = sum((Decimal(r.penalty_amount or 0) for r in rows), ZERO)
        total = sum((Decimal(r.amount or 0) for r in rows), ZERO)
        return {
            "settlement_amount": total.quantize(TWOPLACES),
            "principal_amount": principal.quantize(TWOPLACES),
            "profit_amount": profit.quantize(TWOPLACES),
            "penalty_amount": penalty.quantize(TWOPLACES),
            "allocations": [],
            "already_persisted": True,
        }

    split = split_settlement_amount(
        db,
        finance_owner_id,
        Decimal(settlement.total_amount),
        agent_id=int(settlement.agent_id),
    )
    persist_allocations(
        db, finance_owner_id, int(settlement.id), split["allocations"]
    )
    split["already_persisted"] = False
    return split


def preview_settlement_allocation_backfill(db: Session, finance_owner_id: int) -> dict:
    settlements = (
        db.query(AgentSettlement)
        .filter(
            AgentSettlement.finance_owner_id == finance_owner_id,
            AgentSettlement.status.in_(list(COMPLETED)),
        )
        .order_by(
            AgentSettlement.reviewed_at.asc().nulls_first(),
            AgentSettlement.id.asc(),
        )
        .all()
    )
    pending = []
    for s in settlements:
        has = (
            db.query(SettlementPaymentAllocation.id)
            .filter(SettlementPaymentAllocation.settlement_id == s.id)
            .first()
        )
        if has is None:
            pending.append(
                {
                    "settlement_id": s.id,
                    "agent_id": s.agent_id,
                    "total_amount": float(Decimal(s.total_amount or 0)),
                    "reviewed_at": s.reviewed_at.isoformat() if s.reviewed_at else None,
                }
            )
    return {
        "repair_needed": len(pending) > 0,
        "settlement_count": len(pending),
        "entries": pending[:50],
        "message": (
            f"Will create settlement_payment_allocations for {len(pending)} completed "
            "settlement(s) using wallet-collection order (idempotent)."
            if pending
            else "All completed settlements already have payment allocations."
        ),
    }


def backfill_settlement_allocations(
    db: Session,
    finance_owner_id: int,
    *,
    commit: bool = True,
) -> dict:
    """Idempotent: allocate completed settlements in reviewed order without touching money."""
    preview = preview_settlement_allocation_backfill(db, finance_owner_id)
    if not preview["repair_needed"]:
        return {**preview, "applied": False, "created_rows": 0}

    settlements = (
        db.query(AgentSettlement)
        .filter(
            AgentSettlement.finance_owner_id == finance_owner_id,
            AgentSettlement.status.in_(list(COMPLETED)),
        )
        .order_by(
            AgentSettlement.reviewed_at.asc().nulls_first(),
            AgentSettlement.id.asc(),
        )
        .all()
    )

    created_rows = 0
    processed = []
    for settlement in settlements:
        has = (
            db.query(SettlementPaymentAllocation.id)
            .filter(SettlementPaymentAllocation.settlement_id == settlement.id)
            .first()
        )
        if has is not None:
            continue
        result = allocate_and_persist_settlement(db, finance_owner_id, settlement)
        n = len(result.get("allocations") or [])
        # When already_persisted path unused, count flushed rows via query
        if result.get("already_persisted"):
            continue
        count = (
            db.query(func.count(SettlementPaymentAllocation.id))
            .filter(SettlementPaymentAllocation.settlement_id == settlement.id)
            .scalar()
            or 0
        )
        created_rows += int(count)
        processed.append(
            {
                "settlement_id": settlement.id,
                "principal_amount": float(result["principal_amount"]),
                "profit_amount": float(result["profit_amount"]),
                "penalty_amount": float(result["penalty_amount"]),
                "allocation_rows": int(count),
            }
        )

    if commit:
        db.commit()
    else:
        db.flush()

    return {
        **preview,
        "applied": True,
        "created_rows": created_rows,
        "processed": processed[:50],
        "message": f"Backfilled allocations for {len(processed)} settlement(s).",
    }


def ensure_settlement_allocations(
    db: Session,
    finance_owner_id: int,
) -> None:
    """No-op when already allocated; used from capital summary like other repairs."""
    preview = preview_settlement_allocation_backfill(db, finance_owner_id)
    if preview["repair_needed"]:
        backfill_settlement_allocations(db, finance_owner_id, commit=True)
